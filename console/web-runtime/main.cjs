const {app, BrowserWindow, Menu, session} = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const {origin, serve, sameOrigin} = require('./server.cjs')
const startPads = require('./pads.cjs')
const GameSession = require('./session.cjs')
const {attachPrepare, parseArgs} = require('./prepare.cjs')
const {loadHardware, attachHardware} = require('./hardware.cjs')

const profile = '/save/webdata'
fs.mkdirSync(profile, {recursive: true})
app.setPath('userData', profile)
app.setPath('sessionData', profile)
app.setPath('crashDumps', '/tmp')
app.setName(process.argv.slice(1, -1).includes('--prepare') ? 'couchmix-prepare' : 'couchmix-game')
process.noAsar = true

let closing = false
let window, server, stopPads, game, hardware
let drained = false
function shutdown(event, failed = false) {
  if (drained) return
  // Keep the main process alive until writes already accepted over IPC are
  // finished. app.quit() re-enters before-quit and close after the drain.
  if (game) event?.preventDefault()
  if (closing) return
  closing = true
  stopPads?.()
  server?.close()
  if (app.isReady()) session.defaultSession.flushStorageData()
  if (game) {
    game.close().then(() => {
      drained = true
      if (failed) app.exit(1)
      else app.quit()
    })
  } else if (failed) app.exit(1)
}
function fail(error) {
  if (closing) return
  console.error('[couchmix-web]', error)
  shutdown(null, true)
}

process.on('uncaughtException', fail)
process.on('unhandledRejection', fail)
process.on('SIGTERM', () => app.quit())
app.on('before-quit', shutdown)
app.on('window-all-closed', () => app.quit())
app.on('child-process-gone', (_, details) => {
  if (details.reason !== 'clean-exit') fail(details)
})
app.on('render-process-gone', (_, contents, details) => fail(details))

async function start() {
  const {prepare, entry} = parseArgs(process.argv)
  if (!prepare && process.env.COUCHMIX_SESSION_FILE) {
    game = new GameSession(process.env.COUCHMIX_SESSION_FILE)
  }
  if (process.env.COUCHMIX_HARDWARE_FILE) {
    try {
      hardware = loadHardware(process.env.COUCHMIX_HARDWARE_FILE)
    } catch (error) {
      // Fail soft so future OS snapshot additions never break a pinned runtime.
      console.warn('[couchmix-web] Ignoring incompatible hardware snapshot:', error?.message || error)
    }
  }
  server = await serve('/app', game?.avatars)
  const ses = session.defaultSession
  ses.setCodeCachePath(path.join(process.env.XDG_CACHE_HOME, 'code'))
  ses.setPermissionRequestHandler((contents, permission, callback) => callback(false))
  ses.setPermissionCheckHandler(() => false)
  ses.on('will-download', event => event.preventDefault())
  Menu.setApplicationMenu(null)
  const extraArgs = []
  if (prepare) extraArgs.push('--couchmix-prepare')
  else if (game) extraArgs.push('--couchmix-session')
  if (hardware) extraArgs.push('--couchmix-hardware')
  window = new BrowserWindow({
    frame: false, fullscreen: true, backgroundColor: '#000000',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      additionalArguments: extraArgs,
      contextIsolation: true, nodeIntegration: false, sandbox: true,
      devTools: false, disableDialogs: true, spellcheck: false,
    },
  })
  const page = window.webContents
  if (prepare) page.setAudioMuted(true)
  window.on('close', shutdown)
  page.setWindowOpenHandler(() => ({action: 'deny'}))
  page.on('will-navigate', event => {
    if (!sameOrigin(event.url)) event.preventDefault()
  })
  page.on('will-redirect', event => {
    if (event.isMainFrame && !sameOrigin(event.url)) event.preventDefault()
  })
  page.on('context-menu', event => event.preventDefault())
  page.on('will-prevent-unload', event => event.preventDefault())
  page.on('preload-error', (_, filename, error) => fail(error))
  // An HTTP error document can finish loading successfully.
  page.on('did-navigate', (_, url, status) => {
    if (status >= 400) fail(`Could not load ${url}: HTTP ${status}`)
  })
  page.on('did-fail-load', (_, code, text, url, main) => {
    if (main && code !== -3) fail(`Could not load ${url}: ${text} (${code})`)
  })
  page.on('console-message', ({level, message, sourceId, lineNumber}) => {
    console.log(`[${level}] ${sourceId}:${lineNumber} ${message}`)
  })
  page.on('dom-ready', () => {
    page.insertCSS('* { cursor: none !important } ::-webkit-scrollbar { display: none }')
  })
  // Chromium's file chooser is independent of JavaScript dialogs.
  page.debugger.attach()
  const intercept = page.debugger.sendCommand('Page.setInterceptFileChooserDialog', {enabled: true, cancel: true})
  let graphicsCheck
  const ensureGraphics = () => {
    if (!graphicsCheck) graphicsCheck = checkGraphics(page)
    return graphicsCheck
  }
  if (hardware) attachHardware(page, hardware)
  if (prepare) {
    attachPrepare(page, {
      onDone: () => ensureGraphics().then(() => { if (!closing) app.quit() }, fail),
      onFail: reason => fail(reason),
    })
  } else {
    game?.attach(page, fail)
    stopPads = startPads(page, fail, game)
  }
  const url = origin + '/' + entry.slice(5).split('/').map(encodeURIComponent).join('/')
  // An entry page may immediately replace itself. Probe the document that
  // actually loads, even if the original loadURL promise was superseded.
  page.once('did-finish-load', () => {
    if (!closing) ensureGraphics().catch(fail)
  })
  const load = page.loadURL(url).catch(error => {
    if (error.code !== 'ERR_ABORTED' && error.errno !== -3) throw error
  })
  await Promise.all([intercept, load])
}

async function checkGraphics(page) {
  // Probe in an isolated world. Electron's GPU status reports "webgl"
  // even on drivers where a WebGL2 context cannot be created.
  const renderer = await page.executeJavaScriptInIsolatedWorld(101, [{code: `(() => {
    const gl = document.createElement('canvas').getContext('webgl2')
    const debug = gl?.getExtension('WEBGL_debug_renderer_info')
    const name = debug && gl.getParameter(debug.UNMASKED_RENDERER_WEBGL)
    gl?.getExtension('WEBGL_lose_context')?.loseContext()
    return name
  })()`}])
  console.log('[couchmix-web] WebGL2', renderer)
  if (!renderer || /swiftshader|llvmpipe|softpipe|software rasterizer/i.test(renderer)) {
    fail('Hardware WebGL2 is unavailable')
  }
}

app.whenReady().then(start).catch(fail)
