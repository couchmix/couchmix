'use strict'

const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const vm = require('node:vm')
const {EventEmitter} = require('node:events')
const {snapshot, loadHardware, attachHardware} = require('../hardware.cjs')

const SAMPLE = {
  version: 1,
  gpu_tier: 3,
  cpu_tier: 2,
  memory: {total_mb: 8192, game_max_mb: 7680, vram_budget_mb: 3840},
  cpu: {arch: 'arm64', cores: 8},
  graphics: {preferred: 'vulkan', apis: {gles: '3.2', vulkan: '1.4'}, max_texture_size: 16384},
  form_factor: 'handheld',
  mode: 'default',
}

test('hardware snapshot validates, strips extra fields, and deeply freezes', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'cm-web-hw-'))
  t.after(() => fs.rmSync(root, {recursive: true}))
  const file = path.join(root, 'hardware.json')
  fs.writeFileSync(file, JSON.stringify({
    ...SAMPLE,
    bench_score: 1716.8,
    fingerprint: 'private',
    memory: {...SAMPLE.memory, unified: true},
    graphics: {...SAMPLE.graphics, renderer: 'Mali-G720'},
  }))
  const hw = loadHardware(file)
  assert.deepEqual(hw, SAMPLE)
  assert.equal('unified' in hw.memory, false)
  assert.equal('bench_score' in hw, false)
  assert.equal('renderer' in hw.graphics, false)
  for (const obj of [hw, hw.memory, hw.cpu, hw.graphics, hw.graphics.apis]) {
    assert.ok(Object.isFrozen(obj))
  }
  assert.throws(() => { hw.gpu_tier = 9 }, TypeError)
  assert.throws(() => { hw.memory.total_mb = 1 }, TypeError)
  assert.throws(() => { hw.graphics.apis.vulkan = '9.9' }, TypeError)
})

test('invalid or oversized hardware snapshots are rejected', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'cm-web-hw-bad-'))
  t.after(() => fs.rmSync(root, {recursive: true}))
  const big = path.join(root, 'big.json')
  fs.writeFileSync(big, ' '.repeat(65 * 1024))
  assert.throws(() => loadHardware(big))

  for (const bad of [
    null, [], {...SAMPLE, version: 2}, {...SAMPLE, gpu_tier: 0}, {...SAMPLE, cpu_tier: 1.5},
    {...SAMPLE, memory: {...SAMPLE.memory, game_max_mb: -1}},
    {...SAMPLE, memory: {...SAMPLE.memory, total_mb: '8192'}},
    {...SAMPLE, cpu: {arch: '', cores: 4}}, {...SAMPLE, cpu: {arch: 'arm64', cores: 0}},
    {...SAMPLE, graphics: {...SAMPLE.graphics, preferred: 'metal'}},
    {...SAMPLE, graphics: {...SAMPLE.graphics, apis: {Vulkan: '1.3'}}},
    {...SAMPLE, graphics: {...SAMPLE.graphics, apis: {vulkan: '1.3.0'}}},
    {...SAMPLE, graphics: {...SAMPLE.graphics, max_texture_size: 0}},
    {...SAMPLE, form_factor: 'laptop'}, {...SAMPLE, mode: 'turbo'},
  ]) {
    assert.throws(() => snapshot(bad))
  }
})

test('attachHardware serves only the main frame', () => {
  const page = new EventEmitter()
  page.ipc = new EventEmitter()
  page.mainFrame = {}
  const hw = snapshot(SAMPLE)
  attachHardware(page, hw)

  const main = {senderFrame: page.mainFrame}
  const child = {senderFrame: {}}
  const detached = {senderFrame: null}
  page.ipc.emit('couchmix:hardware', child)
  assert.equal(child.returnValue, null)
  page.ipc.emit('couchmix:hardware', detached)
  assert.equal(detached.returnValue, null)
  page.ipc.emit('couchmix:hardware', main)
  assert.equal(main.returnValue, hw)
})

function runPreload({argv = [], isMainFrame = true, sessionInit = null, hardware = null}) {
  const src = fs.readFileSync(path.join(__dirname, '../preload.cjs'), 'utf8')
  const listeners = new Map()
  const pageWindow = {
    addEventListener() {},
    dispatchEvent() {},
  }
  const pageGlobals = {
    window: pageWindow,
    Navigator: {prototype: {}},
    Event: class {},
    GamepadEvent: {prototype: {}},
    Gamepad: {prototype: {}},
    DOMException,
    performance: {now: () => 0},
    reportError: err => { throw err },
    setTimeout,
    clearTimeout,
    console,
  }
  const pageContext = vm.createContext(pageGlobals)

  const electronStub = {
    contextBridge: {
      executeInMainWorld({func, args}) {
        // Clone data arguments across worlds the same way Electron does.
        const cloned = args.map(a => (typeof a === 'function' ? a : structuredClone(a)))
        const fn = vm.runInContext(`(${func.toString()})`, pageContext)
        return fn(...cloned)
      },
    },
    ipcRenderer: {
      send() {},
      sendSync(channel) {
        if (channel === 'couchmix:session') return sessionInit
        if (channel === 'couchmix:hardware') return hardware
        return null
      },
      invoke: async () => null,
      on(channel, fn) { listeners.set(channel, fn) },
    },
  }

  const sandbox = {
    require: id => {
      if (id === 'electron') return electronStub
      throw new Error(`unexpected require(${id})`)
    },
    process: {isMainFrame, argv: ['electron', ...argv]},
    console,
  }
  vm.runInNewContext(src, sandbox)
  return {pageContext, listeners}
}

test('preload exposes deeply frozen window.couchmix.hardware for single-profile and multi-profile games', () => {
  const hw = snapshot(SAMPLE)

  // 1. Neither flag: window.couchmix stays undefined (desktop / pads-test behavior).
  const plain = runPreload({argv: []})
  assert.equal(vm.runInContext('typeof window.couchmix', plain.pageContext), 'undefined')

  // 2. Single-profile game with --couchmix-hardware: frozen hardware, no session API or top-level version.
  const single = runPreload({argv: ['--couchmix-hardware'], hardware: hw})
  assert.deepEqual(JSON.parse(vm.runInContext(`JSON.stringify((() => {
    'use strict'
    const cm = window.couchmix
    let threwRoot = false, threwTier = false, threwNested = false
    try { window.couchmix = {} } catch (e) { threwRoot = e instanceof TypeError }
    try { cm.hardware.gpu_tier = 9 } catch (e) { threwTier = e instanceof TypeError }
    try { cm.hardware.graphics.apis.vulkan = '9.9' } catch (e) { threwNested = e instanceof TypeError }
    return {
      version: typeof cm.version,
      hwVersion: cm.hardware.version,
      players: typeof cm.players,
      storage: typeof cm.storage,
      frozen: [cm, cm.hardware, cm.hardware.memory, cm.hardware.cpu, cm.hardware.graphics, cm.hardware.graphics.apis]
        .every(Object.isFrozen),
      threw: [threwRoot, threwTier, threwNested],
      gpu_tier: cm.hardware.gpu_tier,
      form_factor: cm.hardware.form_factor,
      mode: cm.hardware.mode,
    }
  })())`, single.pageContext)), {
    version: 'undefined',
    hwVersion: 1,
    players: 'undefined',
    storage: 'undefined',
    frozen: true,
    threw: [true, true, true],
    gpu_tier: 3,
    form_factor: 'handheld',
    mode: 'default',
  })

  // 2b. Shader preparation (--couchmix-prepare + --couchmix-hardware): exposes both
  // window.couchmixPrepare and frozen window.couchmix.hardware, while keeping
  // legacy `window.couchmix?.version === 1` session guards false.
  const prep = runPreload({argv: ['--couchmix-prepare', '--couchmix-hardware'], hardware: hw})
  assert.deepEqual(JSON.parse(vm.runInContext(`JSON.stringify({
    hasPrepare: typeof window.couchmixPrepare?.done === 'function',
    legacySessionGuard: window.couchmix?.version === 1,
    players: typeof window.couchmix?.players,
    hwTier: window.couchmix?.hardware?.gpu_tier,
    hwFrozen: Object.isFrozen(window.couchmix?.hardware),
  })`, prep.pageContext)), {
    hasPrepare: true,
    legacySessionGuard: false,
    players: 'undefined',
    hwTier: 3,
    hwFrozen: true,
  })

  // 3. Child iframe never receives window.couchmix.
  const iframe = runPreload({argv: ['--couchmix-hardware', '--couchmix-session'], isMainFrame: false, hardware: hw})
  assert.equal(vm.runInContext('typeof window.couchmix', iframe.pageContext), 'undefined')

  // 4. Multi-profile game with both --couchmix-session and --couchmix-hardware.
  const sessionInit = {
    slugs: ['fox'],
    session: {
      version: 1,
      generation: 1,
      primaryProfile: 'p1',
      players: [{slot: 0, kind: 'profile', id: 'p1', name: 'Chris', avatar: 'fox', avatarIndex: 0, avatarUrl: '/__couchmix/avatars/fox.png'}],
    },
  }
  const multi = runPreload({argv: ['--couchmix-session', '--couchmix-hardware'], sessionInit, hardware: hw})
  assert.deepEqual(JSON.parse(vm.runInContext(`JSON.stringify((() => {
    'use strict'
    const cm = window.couchmix
    let threw = false
    try { cm.hardware.mode = 'performance' } catch (e) { threw = e instanceof TypeError }
    return {
      version: cm.version,
      generation: cm.generation,
      playersCount: cm.players.length,
      hasStorage: typeof cm.storage.shared.get === 'function',
      frozen: [cm, cm.hardware, cm.hardware.memory, cm.hardware.graphics.apis].every(Object.isFrozen),
      threw,
      hwTier: cm.hardware.gpu_tier,
    }
  })())`, multi.pageContext)), {
    version: 1,
    generation: 1,
    playersCount: 1,
    hasStorage: true,
    frozen: true,
    threw: true,
    hwTier: 3,
  })
  // playerschange updates players while preserving frozen hardware.
  multi.listeners.get('couchmix:players')(null, {
    ...sessionInit.session,
    generation: 2,
    players: [...sessionInit.session.players, {slot: 1, kind: 'guest', id: null, name: 'Guest', avatar: null, avatarIndex: null, avatarUrl: null}],
  })
  assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify([window.couchmix.generation, window.couchmix.players.length, window.couchmix.hardware.gpu_tier])', multi.pageContext)), [2, 2, 3])
})
