'use strict'

const fs = require('node:fs')

const MAX_BYTES = 64 * 1024
const apiName = /^[a-z][a-z0-9_]*$/
const apiVersion = /^[0-9]+\.[0-9]+$/

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function deepFreeze(value) {
  for (const item of Object.values(value)) {
    if (item && typeof item === 'object') deepFreeze(item)
  }
  return Object.freeze(value)
}

function snapshot(data) {
  if (!isPlainObject(data)) throw new Error('Invalid hardware snapshot')
  const {version, gpu_tier, cpu_tier, memory, cpu, graphics, form_factor, mode} = data
  if (version !== 1 || !Number.isSafeInteger(gpu_tier) || gpu_tier < 1 ||
      !Number.isSafeInteger(cpu_tier) || cpu_tier < 1) {
    throw new Error('Invalid hardware tiers')
  }
  if (!isPlainObject(memory)) throw new Error('Invalid hardware memory')
  const {total_mb, game_max_mb, vram_budget_mb} = memory
  if ((total_mb !== null && (!Number.isSafeInteger(total_mb) || total_mb < 0)) ||
      !Number.isSafeInteger(game_max_mb) || game_max_mb < 0 ||
      (vram_budget_mb !== null && (!Number.isSafeInteger(vram_budget_mb) || vram_budget_mb < 0))) {
    throw new Error('Invalid hardware memory values')
  }
  if (!isPlainObject(cpu) || typeof cpu.arch !== 'string' || !cpu.arch || cpu.arch.length > 64 ||
      !Number.isSafeInteger(cpu.cores) || cpu.cores < 1) {
    throw new Error('Invalid hardware cpu')
  }
  if (!isPlainObject(graphics) || (graphics.preferred !== 'gles' && graphics.preferred !== 'vulkan') ||
      !isPlainObject(graphics.apis) ||
      (graphics.max_texture_size !== null &&
       (!Number.isSafeInteger(graphics.max_texture_size) || graphics.max_texture_size < 1))) {
    throw new Error('Invalid hardware graphics')
  }
  const apis = {}
  for (const [api, ver] of Object.entries(graphics.apis)) {
    if (!apiName.test(api) || typeof ver !== 'string' || !apiVersion.test(ver)) {
      throw new Error('Invalid hardware graphics APIs')
    }
    Object.defineProperty(apis, api, {value: ver, enumerable: true, configurable: false, writable: false})
  }
  if (form_factor !== 'handheld' && form_factor !== 'tv') {
    throw new Error('Invalid hardware form_factor')
  }
  if (mode !== 'default' && mode !== 'performance') {
    throw new Error('Invalid hardware mode')
  }
  // Never forward raw benchmark numbers, device/renderer strings, memory.unified,
  // or unexpected fields into the renderer.
  return deepFreeze({
    version,
    gpu_tier,
    cpu_tier,
    memory: {total_mb, game_max_mb, vram_budget_mb},
    cpu: {arch: cpu.arch, cores: cpu.cores},
    graphics: {preferred: graphics.preferred, apis, max_texture_size: graphics.max_texture_size},
    form_factor,
    mode,
  })
}

function loadHardware(file) {
  const info = fs.statSync(file)
  if (!info.isFile() || info.size > MAX_BYTES) {
    throw new Error('Invalid hardware snapshot file')
  }
  return snapshot(JSON.parse(fs.readFileSync(file, 'utf8')))
}

function attachHardware(page, hardware) {
  const isMain = ({senderFrame}) => senderFrame != null && senderFrame === page.mainFrame
  page.ipc.on('couchmix:hardware', event => {
    event.returnValue = isMain(event) ? hardware : null
  })
}

module.exports = {snapshot, loadHardware, attachHardware}
