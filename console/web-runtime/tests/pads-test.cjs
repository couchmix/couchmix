'use strict'

const { app, BrowserWindow } = require('electron')
const assert = require('node:assert/strict')
const path = require('node:path')
const startPads = require('./pads.cjs')

function fail(error) {
  console.error(error)
  app.exit(1)
}

setTimeout(() => fail('Timed out running the packaged web runtime tests'), 30000)
app.whenReady().then(async () => {
  const window = new BrowserWindow({
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: false,
    },
  })
  const page = window.webContents
  page.on('preload-error', (e, file, error) => fail(error))
  const stop = startPads(page, fail)
  const html = `<script>
    window.connected = new Promise(resolve => addEventListener('gamepadconnected', resolve))
    window.disconnected = new Promise(resolve => addEventListener('gamepaddisconnected', resolve))
  </script>`
  const url = 'data:text/html,' + encodeURIComponent(html)
  for (let i = 0; i < 2; ++i) {
    // On the second load the helper is idle. Only the cached snapshot can
    // deliver the state to the newly created renderer.
    await page.loadURL(url)
    assert.deepEqual(await page.executeJavaScript(`connected.then(event => {
      const pads = navigator.getGamepads(), p = pads[3]
      return [
        typeof process, typeof require, typeof window.couchmix, event instanceof GamepadEvent, p instanceof Gamepad,
        event.gamepad === p, p.index, p.mapping, p.connected, pads.slice(0,3),
        p.axes.slice(0,2), p.buttons.flatMap((b,i) => b.pressed ? [i] : [])
      ]
    })`), ['undefined', 'undefined', 'undefined', true, true, true, 3, 'standard', true,
      [null, null, null], [-1, 1], [0, 6, 9, 12]])
  }
  // Check exact commands as well as promise results. A zero duration with
  // nonzero motors would leave a real controller vibrating indefinitely.
  const commands = []
  page.ipc.on('rumble', (_event, slot, id, low, high, ms) => commands.push([low, high, ms]))
  assert.deepEqual(await page.executeJavaScript(`(async () => {
    const actuator = navigator.getGamepads()[3].vibrationActuator
    const play = (duration, startDelay = 0) => actuator.playEffect('dual-rumble', {
      strongMagnitude: 0.25, weakMagnitude: 0.75, duration, startDelay
    })
    const zero = await play(0)
    const tiny = await play(0.1)
    const rounded = await play(0.9)
    const beforeDelay = play(2000)
    const waiting = play(500, 20)
    const reset = await actuator.reset()
    await new Promise(resolve => setTimeout(resolve, 50))
    const first = play(4000)
    const stopped = await play(0)
    const second = play(3000)
    // The fixture disconnects only when SDL receives both expected motor values.
    const playing = actuator.playEffect('dual-rumble', {
      duration: 4000, strongMagnitude: 1, weakMagnitude: 0.5
    })
    const {gamepad} = await disconnected
    return [zero, tiny, rounded, await beforeDelay, await waiting, reset, await first, stopped, await second,
      await playing, gamepad.connected, navigator.getGamepads()[3]]
  })()`), ['complete', 'complete', 'complete', 'preempted', 'preempted', 'complete', 'preempted',
    'complete', 'preempted', 'preempted', false, null])
  const silent = [0, 0, 0]
  assert.deepEqual(commands, [
    silent, silent, [0.25, 0.75, 1], [0.25, 0.75, 2000], silent, silent,
    [0.25, 0.75, 4000], silent, [0.25, 0.75, 3000], [1, 0.5, 4000], silent,
  ])
  stop()
  console.log('PASS SDL2 → isolated preload → Gamepad → rumble → SDL2')
  await require('./session-test.cjs')(fail)
  app.quit()
}).catch(fail)
