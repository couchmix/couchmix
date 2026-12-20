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
function installSession({session, slugs}, request) {
  const listeners = new Set()
  const freeze = value => {
    for (const item of Object.values(value)) {
      if (item && (typeof item === 'object' || typeof item === 'function')) freeze(item)
    }
    return Object.freeze(value)
  }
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
  Object.defineProperty(window, 'couchmix', {value: freeze({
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
  })})
  return next => {
    if (next.generation <= current.generation) return
    current = freeze(next)
    for (const listener of Array.from(listeners)) {
      try { listener() } catch (error) { reportError(error) }
    }
  }
}

if (process.isMainFrame && process.argv.includes('--couchmix-session')) {
  const initial = ipcRenderer.sendSync('couchmix:session')
  if (initial) {
    const changed = contextBridge.executeInMainWorld({
      func: installSession,
      args: [initial, (...args) => ipcRenderer.invoke('couchmix:storage', ...args)],
    })
    ipcRenderer.on('couchmix:players', (_event, snapshot) => changed(snapshot))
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
