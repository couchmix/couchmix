'use strict'

const {BrowserWindow} = require('electron')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const http = require('node:http')
const {EventEmitter, once} = require('node:events')
const startPads = require('./pads.cjs')
const GameSession = require('./session.cjs')
const {loadHardware, attachHardware} = require('./hardware.cjs')
const {handler} = require('./server.cjs')

module.exports = async function testSessions(fail) {
  // A bad roster on either the initial document or a new SDL controller
  // must reach the runtime's failure handler without publishing the pad.
  const page = new EventEmitter()
  page.ipc = new EventEmitter()
  page.isDestroyed = () => false
  page.send = () => assert.fail('Emitted a pad after session refresh failed')
  const invalid = new Error('Invalid roster')
  const broken = {refresh() { throw invalid }}
  const stopBroken = startPads(page, error => page.emit('failure', error), broken)
  const readyFailure = once(page, 'failure')
  page.emit('dom-ready')
  assert.equal((await readyFailure)[0], invalid)
  assert.equal((await once(page, 'failure'))[0], invalid)
  broken.refresh = () => {}
  page.emit('dom-ready')
  stopBroken()

  const root = fs.mkdtempSync(path.join(__dirname, 'session-'))
  const app = path.join(root, 'app')
  const file = path.join(root, 'session.json')
  const hwFile = path.join(root, 'hardware.json')
  const avatars = path.join(root, 'avatars')
  fs.mkdirSync(app)
  fs.mkdirSync(avatars)
  fs.copyFileSync(path.join(__dirname, 'fox.png'), path.join(avatars, 'fox.png'))
  fs.cpSync(path.join(__dirname, 'time-trial-web'), path.join(app, 'race'), {recursive: true})
  fs.writeFileSync(hwFile, JSON.stringify({
    version: 1, gpu_tier: 3, cpu_tier: 2,
    memory: {total_mb: 8192, game_max_mb: 7680, vram_budget_mb: 3840},
    cpu: {arch: 'arm64', cores: 8},
    graphics: {preferred: 'vulkan', apis: {gles: '3.2', vulkan: '1.4'}, max_texture_size: 16384},
    form_factor: 'handheld', mode: 'default',
  }))
  const hwSnapshot = loadHardware(hwFile)
  fs.writeFileSync(path.join(app, 'index.html'), `<script>
    const cm = window.couchmix
    const seen = [cm.generation]
    const first = new Promise(resolve => addEventListener('gamepadconnected', () => resolve(), {once: true}))
    const joined = new Promise(resolve => addEventListener('gamepadconnected', e => {
      seen.push('pad ' + e.gamepad.index)
      if (e.gamepad.index === 2) resolve()
    }))
    const ignored = () => seen.push('listener not removed')
    cm.addEventListener('playerschange', ignored)
    cm.removeEventListener('playerschange', ignored)
    cm.addEventListener('playerschange', (...args) => {
      seen.push([cm.generation, cm.players.length, !!cm.storage.forProfile('p2'), args.length])
    })
  </script>`)
  const server = http.createServer(handler(app, avatars)).listen(0, '127.0.0.1')
  await once(server, 'listening')
  const url = 'http://127.0.0.1:' + server.address().port + '/'
  const p1 = {kind: 'profile', id: 'p1', name: 'Chris', slot: 3, avatar: 'fox', avatar_index: 0}
  const p2 = {...p1, id: 'p2', name: 'Leo', slot: 2}
  const guest = {kind: 'guest', id: null, name: 'Guest', slot: 1, avatar: null, avatar_index: null}
  function publish(players, generation = 1) {
    fs.writeFileSync(file + '.tmp', JSON.stringify({
      version: 1, generation, primary_profile: players[0].id, players,
    }))
    fs.renameSync(file + '.tmp', file)
  }

  async function launch(players, test, {usePads = false, entry = '', withHardware = true} = {}) {
    publish(players)
    const game = new GameSession(file, {avatars, shared: path.join(root, 'shared'), profiles: path.join(root, 'saves')})
    const args = ['--couchmix-session']
    if (withHardware) args.push('--couchmix-hardware')
    const window = new BrowserWindow({
      show: Boolean(entry),
      webPreferences: {
        preload: path.join(__dirname, 'preload.cjs'),
        contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: false,
        additionalArguments: args,
      },
    })
    const page = window.webContents
    page.on('preload-error', (e, file, error) => fail(error))
    game.attach(page, fail)
    if (withHardware) attachHardware(page, hwSnapshot)
    const stop = usePads && startPads(page, fail, game)
    try {
      await page.loadURL(url + entry)
      await test(code => page.executeJavaScript(code), game)
    } finally {
      if (stop) stop()
      await game.close()
      window.destroy()
    }
  }

  await launch([p1, guest], async (run, game) => {
    assert.deepEqual(await run(`[
      cm.version, cm.primaryProfile, cm.players.map(p => p.id), cm.storage.forSlot(1), cm.storage.forProfile('p2'),
      [cm, cm.players, cm.players[0], cm.storage, cm.storage.shared, cm.storage.forSlot(3),
       cm.hardware, cm.hardware.memory, cm.hardware.graphics.apis].every(Object.isFrozen),
      cm.hardware.gpu_tier, cm.hardware.form_factor,
      typeof process, typeof require, typeof ipcRenderer, crossOriginIsolated, cm.avatarUrl('../fox')
    ]`), [1, 'p1', ['p1', null], null, null, true, 3, 'handheld', 'undefined', 'undefined', 'undefined', true, null])
    assert.equal(await run(`(async () => {
      const frame = document.createElement('iframe')
      const loaded = new Promise(resolve => { frame.onload = resolve })
      frame.srcdoc = '<!doctype html>'
      document.body.append(frame)
      await loaded
      return typeof frame.contentWindow.couchmix
    })()`), 'undefined')
    assert.deepEqual(await run(`(async () => {
      const area = cm.storage.shared
      const failures = await Promise.allSettled([
        area.set('../escape', 'v'), area.set('lap', 12), area.set('lap', 'x'.repeat(4 * 1024 * 1024 + 1))
      ])
      return [failures.map(result => result.status), await area.keys()]
    })()`), [['rejected', 'rejected', 'rejected'], []])
    assert.equal(await run(`(async () => {
      const ctx = document.createElement('canvas').getContext('2d')
      for (const src of [cm.players[0].avatarUrl, cm.avatarUrl('fox')]) {
        const img = new Image()
        img.src = src
        await img.decode()
        ctx.drawImage(img, 0, 0)
        ctx.getImageData(0, 0, 1, 1)
      }
      await cm.storage.shared.set('lap', '12')
      return cm.storage.shared.get('lap')
    })()`), '12')
    await run('first')
    // Force the race where SDL delivers the new pad ahead of fs.watch.
    game.watch.close()
    publish([p1, guest, p2], 2)
    assert.deepEqual(await run(`(async () => {
      navigator.getGamepads()[3].vibrationActuator.playEffect('dual-rumble',
        {duration: 250, strongMagnitude: 0.5, weakMagnitude: 1})
      await joined
      await cm.storage.forSlot(2).set('color', 'blue')
      return seen
    })()`), [1, 'pad 3', [2, 3, true, 0], 'pad 2'])
  }, {usePads: true})
  await launch([{...p2, slot: 0}], async run => {
    assert.deepEqual(await run(`Promise.all([
      cm.storage.shared.get('lap'), cm.storage.forSlot(0).get('color'), cm.storage.forProfile('p1')
    ])`), ['12', 'blue', null])
  })
  await launch([guest], async run => {
    assert.deepEqual(await run(`Promise.all([
      cm.primaryProfile, cm.storage.forSlot(1), cm.storage.forProfile(null), cm.storage.shared.get('lap')
    ])`), [null, null, null, '12'])
  })
  const race = {entry: 'race/'}
  const ready = `async count => {
    while (document.querySelectorAll('.lane').length !== count) {
      await new Promise(resolve => requestAnimationFrame(resolve))
    }
  }`
  await launch([{...p2, slot: 0}], async run => {
    assert.deepEqual(await run(`(async () => {
      await (${ready})(1)
      const keys = code => dispatchEvent(new KeyboardEvent('keydown', {code}))
      keys('ArrowRight')
      for (let i = 0; i < 24; i++) {
        keys('Space')
        await new Promise(resolve => requestAnimationFrame(resolve))
      }
      const [record] = JSON.parse(await cm.storage.shared.get('records'))
      return [record.id, record.ms > 0, await cm.storage.forSlot(0).get('paint')]
    })()`), ['p2', true, '1'])
  }, race)
  await launch([p1], async run => {
    assert.equal(await run(`(async () => {
      await (${ready})(1)
      return document.querySelector('li .name').textContent
    })()`), 'Leo')
    publish([p1, p2], 2)
    assert.deepEqual(await run(`(async () => {
      await (${ready})(2)
      return [...document.querySelectorAll('.driver .name')].map(el => el.textContent)
    })()`), ['Chris', 'Leo'])
  }, race)
  // Single-profile web game (no --couchmix-session) still gets frozen window.couchmix.hardware
  // without top-level `version` (so legacy `window.couchmix?.version === 1` guards stay false).
  fs.writeFileSync(path.join(app, 'solo.html'), '<!doctype html><title>solo</title>')
  const soloWin = new BrowserWindow({
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: false,
      additionalArguments: ['--couchmix-hardware'],
    },
  })
  const soloPage = soloWin.webContents
  soloPage.on('preload-error', (e, f, error) => fail(error))
  attachHardware(soloPage, hwSnapshot)
  try {
    await soloPage.loadURL(url + 'solo.html')
    assert.deepEqual(await soloPage.executeJavaScript(`(() => {
      'use strict'
      const cm = window.couchmix
      let threw = false
      try { cm.hardware.gpu_tier = 9 } catch (e) { threw = e instanceof TypeError }
      return [typeof cm.version, cm.hardware.version, typeof cm.players, cm.hardware.gpu_tier, cm.hardware.cpu_tier,
        Object.isFrozen(cm), Object.isFrozen(cm.hardware), Object.isFrozen(cm.hardware.memory), threw]
    })()`), ['undefined', 1, 'undefined', 3, 2, true, true, true, true])
  } finally {
    soloWin.destroy()
  }
  server.close()
  console.log('PASS synchronous session, hardware bridge, avatar canvas, playerschange before SDL join, solo and guest saves, Time Trial Web')
}
