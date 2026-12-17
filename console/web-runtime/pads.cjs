'use strict'

const { spawn } = require('node:child_process')
const path = require('node:path')
const { createInterface } = require('node:readline')

// Keep a snapshot for documents loading while controllers are already connected.
// Never wait on the helper from either the renderer or the main event loop.
module.exports = function startPads(contents, fail, session) {
  const helper = spawn(path.join(__dirname, 'pads'), [], { stdio: ['pipe', 'pipe', 'inherit'] })
  const slots = Array(4).fill(null)
  let stopped = false
  let ready = false
  const report = error => { if (!stopped) fail(error) }
  function refresh() {
    try {
      session?.refresh()
      return true
    } catch (error) {
      report(error)
      return false
    }
  }
  helper.on('error', report)
  helper.stdin.on('error', report)
  helper.on('exit', (code, signal) => report(new Error(`pad helper exited (${signal || code})`)))
  const lines = createInterface({ input: helper.stdout })
  lines.on('line', line => {
    if (stopped) return
    const state = JSON.parse(line)
    const slot = state[0]
    // A thaw can deliver the SDL event before the filesystem notification.
    // Queue the new roster on the same IPC channel before releasing the pad.
    if (state.length > 1 && !slots[slot] && !refresh()) return
    slots[slot] = state.length > 1 ? state : null
    if (ready && !contents.isDestroyed()) contents.send('pad', state)
  })
  contents.on('dom-ready', () => {
    if (stopped || !refresh()) return
    ready = true
    for (const state of slots) if (state) contents.send('pad', state)
  })

  // webContents-scoped IPC. A page may only request bounded effects for the
  // current instance of a connected controller, never issue pipe commands.
  contents.ipc.on('rumble', (event, slot, id, strong, weak, duration) => {
    if (stopped || event.senderFrame !== contents.mainFrame ||
        !Number.isInteger(slot) || !slots[slot] || slots[slot][1] !== id ||
        !slots[slot][2] || ![strong, weak].every(v => Number.isFinite(v) && v >= 0 && v <= 1) ||
        !Number.isInteger(duration) || duration < 0 || duration > 5000 || helper.stdin.writableNeedDrain) return
    const low = Math.round(strong * 65535)
    const high = Math.round(weak * 65535)
    helper.stdin.write(`${slot} ${id} ${low} ${high} ${duration}\n`)
  })

  return () => {
    stopped = true
    helper.stdin.end()
  }
}
