'use strict'

const { contextBridge, ipcRenderer } = require('electron')

// Electron serializes this function into the page's world. Only numeric rumble
// requests cross back. No event, ipcRenderer or Node object reaches the game.
function install(rumble) {
  window.addEventListener('error', e => console.error(e.error?.stack || e.message))
  window.addEventListener('unhandledrejection', e => console.error(e.reason?.stack || e.reason))

  const pads = Array(4).fill(null)
  Object.defineProperty(Navigator.prototype, 'getGamepads', {
    configurable: true, writable: true, value: () => pads.slice(),
  })

  // Chromium does not allow pages to construct a Gamepad. Give the event the
  // usual GamepadEvent interface and suppress any competing native events.
  for (const type of ['gamepadconnected', 'gamepaddisconnected']) {
    window.addEventListener(type, event => {
      if (event.isTrusted) event.stopImmediatePropagation()
    }, true)
  }
  function notify(type, gamepad) {
    const event = new Event(type)
    Object.setPrototypeOf(event, GamepadEvent.prototype)
    Object.defineProperty(event, 'gamepad', { value: gamepad })
    window.dispatchEvent(event)
  }

  function actuator(index, instance) {
    let timer, playing
    function preempt(stop) {
      if (!playing) return
      clearTimeout(timer)
      playing('preempted')
      playing = null
      if (stop) rumble(index, instance, 0, 0, 0)
    }
    return {
      type: 'dual-rumble',
      effects: ['dual-rumble'],
      async reset() {
        preempt(true)
        return 'complete'
      },
      async playEffect(type, { strongMagnitude = 0, weakMagnitude = 0, duration = 0, startDelay = 0 } = {}) {
        if (type !== 'dual-rumble') throw new DOMException('Unsupported effect', 'NotSupportedError')
        if (![strongMagnitude, weakMagnitude].every(v => Number.isFinite(v) && v >= 0 && v <= 1) ||
            ![duration, startDelay].every(v => Number.isFinite(v) && v >= 0 && v <= 5000)) {
          throw new TypeError('Invalid rumble parameters')
        }
        if (pads[index]?.vibrationActuator !== this) return 'preempted'
        // SDL replaces the running effect. Silence it first only if there's
        // a delay before the new one, to avoid a gap on every refresh.
        preempt(startDelay > 0)
        // The console treats nonzero motors with a zero duration as an
        // indefinite effect. A web effect rounding to zero is a stop.
        const ms = Math.round(duration)
        return new Promise(resolve => {
          playing = resolve
          function start() {
            rumble(index, instance, ms ? strongMagnitude : 0, ms ? weakMagnitude : 0, ms)
            timer = setTimeout(() => {
              playing = null
              resolve('complete')
            }, ms)
          }
          if (startDelay) timer = setTimeout(start, startDelay)
          else start()
        })
      },
    }
  }

  return ([index, instance, canRumble, mask, lx, ly, rx, ry, lt, rt]) => {
    let pad = pads[index]
    if (instance === undefined) {
      if (pad) {
        pad.vibrationActuator?.reset()
        pad.connected = false
        pads[index] = null
        notify('gamepaddisconnected', pad)
      }
      return
    }
    if (!pad) {
      pad = {
        __proto__: Gamepad.prototype,
        index, id: `Couchmix P${index + 1}`, timestamp: 0, axes: [], connected: true, mapping: 'standard',
        vibrationActuator: canRumble ? actuator(index, instance) : null,
        buttons: Array.from({ length: 17 }, () => ({})),
      }
    }
    pad.timestamp = performance.now()
    pad.axes = [lx, ly, rx, ry].map(v => v / (v < 0 ? 32768 : 32767))
    pad.buttons.forEach((button, i) => {
      const value = i === 6 ? lt / 32767 : i === 7 ? rt / 32767 : (mask >> i) & 1
      button.value = value
      button.pressed = value >= 0.5
      button.touched = value > 0
    })
    if (!pads[index]) {
      pads[index] = pad
      notify('gamepadconnected', pad)
    }
  }
}

const update = contextBridge.executeInMainWorld({
  func: install,
  args: [(slot, id, strong, weak, ms) => ipcRenderer.send('rumble', slot, id, strong, weak, ms)],
})
ipcRenderer.on('pad', (_event, state) => update(state))

// Keep the getters in the page world. Copying a live object across the
// context bridge would freeze its initial generation for the entire run.
function installCouchmix(sessionInit, hardware, request) {
  const freeze = value => {
    for (const item of Object.values(value)) {
      if (item && (typeof item === 'object' || typeof item === 'function')) freeze(item)
    }
    return Object.freeze(value)
  }
  const frozenHardware = hardware ? freeze(hardware) : null
  if (!sessionInit) {
    // Omit top-level `version` when session APIs are absent (single-profile
    // games and --prepare runs) so existing `window.couchmix?.version === 1`
    // session guards stay false. `hardware.version` versions the hardware block.
    Object.defineProperty(window, 'couchmix', {
      value: freeze({
        hardware: frozenHardware,
      }),
    })
    return null
  }
  const {session, slugs} = sessionInit
  const listeners = new Set()
  let current = freeze(session)
  const areas = new Map()
  function area(id) {
    if (!areas.has(id)) areas.set(id, freeze({
      get: async key => request(id, 'get', key),
      set: async (key, value) => request(id, 'set', key, value),
      delete: async key => request(id, 'delete', key),
      keys: async () => request(id, 'keys'),
      clear: async () => request(id, 'clear'),
    }))
    return areas.get(id)
  }
  function forProfile(id) {
    return typeof id === 'string' && current.players.some(p => p.id === id) ? area(id) : null
  }
  const api = {
    version: current.version,
    primaryProfile: current.primaryProfile,
    get generation() { return current.generation },
    get players() { return current.players },
    avatarUrl: slug => slugs.includes(slug) ? '/__couchmix/avatars/' + slug + '.png' : null,
    addEventListener: (type, listener) => {
      if (type === 'playerschange' && typeof listener === 'function') listeners.add(listener)
    },
    removeEventListener: (type, listener) => {
      if (type === 'playerschange') listeners.delete(listener)
    },
    storage: {
      shared: area(null),
      forProfile,
      forSlot: slot => forProfile(current.players.find(p => p.slot === slot)?.id),
    },
  }
  if (frozenHardware) api.hardware = frozenHardware
  Object.defineProperty(window, 'couchmix', {value: freeze(api)})
  return next => {
    if (next.generation <= current.generation) return
    current = freeze(next)
    for (const listener of Array.from(listeners)) {
      try { listener() } catch (error) { reportError(error) }
    }
  }
}

if (process.isMainFrame) {
  const initialSession = process.argv.includes('--couchmix-session')
    ? ipcRenderer.sendSync('couchmix:session') : null
  const initialHardware = process.argv.includes('--couchmix-hardware')
    ? ipcRenderer.sendSync('couchmix:hardware') : null
  if (initialSession || initialHardware) {
    const changed = contextBridge.executeInMainWorld({
      func: installCouchmix,
      args: [
        initialSession,
        initialHardware,
        initialSession ? (...args) => ipcRenderer.invoke('couchmix:storage', ...args) : null,
      ],
    })
    if (changed) ipcRenderer.on('couchmix:players', (_event, snapshot) => changed(snapshot))
  }
}

function installPrepare(sendProgress, sendDone, sendFail) {
  Object.defineProperty(window, 'couchmixPrepare', {
    value: Object.freeze({
      progress(done, total) {
        sendProgress(done, total)
      },
      done() {
        sendDone()
      },
      fail(reason) {
        sendFail(reason === undefined ? '' : String(reason))
      },
    }),
  })
}

if (process.isMainFrame && process.argv.includes('--couchmix-prepare')) {
  contextBridge.executeInMainWorld({
    func: installPrepare,
    args: [
      (done, total) => ipcRenderer.send('couchmix:prepare-progress', done, total),
      () => ipcRenderer.send('couchmix:prepare-done'),
      reason => ipcRenderer.send('couchmix:prepare-fail', reason),
    ],
  })
}
