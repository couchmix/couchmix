---
title: Web games
description: One static HTML and JavaScript package runs on ARM consoles and PCs with web support. Use relative asset URLs and the Gamepad API for controller input.
---

One HTML and JavaScript build runs on both ARM consoles and PCs. Couchmix
provides the browser, a local web server and controller support.

:::note[Check your version]
The kit and console software on the `main` branch support web games.
[Version 0.2.0](/docs/start/install/#check-your-kit-version) only supports
native games. Run `couchmix init --help` and look for `web` in the list of
templates.
:::

## Play a static game

Put the HTML, scripts and assets in one folder. For example, a small game
called Paddle might have these files.

```text
paddle/
  index.html
  game.js
  assets/ball.png
```

With a [paired console](/docs/start/pair/), run these commands inside
`paddle/`.

```sh
couchmix init --template web
couchmix check --arch web
couchmix dev
```

The kit opens `index.html` on the TV. Save a change to `game.js` and the
game restarts. Press **q** in the terminal to stop watching. Use
`couchmix push --launch` to keep a copy in the console library.

If the first page is `play.html`, edit
[couchmix.json](/docs/reference/manifest/) before running `check`.

```json
{
  "games": {
    "paddle": {
      "title": "Paddle",
      "players": 2,
      "entry": "play.html"
    }
  }
}
```

Use a relative path to a real `.html` file. The kit rejects a link as the
entry page, native Linux binaries anywhere in the package, and the native
fields `exec` and `env`.

## First launch and offline play

The first web game needs a shared browser runtime. With game development
access, connect the console to the internet so it can install the runtime
if needed. The game itself can stay offline.

With full console access, `couchmix dev`, `run` or `push` can download it and
send it to the console over your local network. Other web games reuse it.

If both devices are offline, the console needs the runtime installed or
your computer needs a cached copy that matches the console's OS. After an
OS update, try a launch while you're still online in case the required
version changed.

## Read a controller

Poll `navigator.getGamepads()` once per frame. Slots 0 to 3 correspond to
players 1 to 4. A disconnected controller leaves an empty slot. This example
prints a message once each time player 1 presses the bottom face button.

```js
let wasDown = false
function readPad() {
  const pad = navigator.getGamepads()[0]
  const down = pad?.buttons[0].pressed ?? false
  if (down && !wasDown) console.log('Player 1 pressed A')
  wasDown = down
  requestAnimationFrame(readPad)
}
readPad()
```

Run [couchmix logs](/docs/develop/debug/) to see the message. Uncaught
errors and unhandled promise rejections also appear in the game log.

## Let each player choose a profile

For split-screen play, add `"players": 2` and `"multi_profile": true`
to the game entry. Reserve the top-level `__couchmix` path for console
assets. The [multi-profile guide](/docs/build/multi-profile/#web-games)
shows how to match controller slots to players, load avatar images,
and keep player settings separate from family scores.

This API needs web runtime v2. A console with session support and the v1
runtime asks for an update before opening an opted-in game. In desktop
browsers, check for `window.couchmix` at startup and let players use
local guest slots when it is absent.

## Save progress and load assets

Use `localStorage` or IndexedDB to save during play. In a multi-profile
game, those APIs use the primary player's save. When everyone starts
as a Guest, they use temporary storage that disappears on exit. Use
`couchmix.storage.forSlot(slot)` for each player's progress. Local Dev
and the version installed from GitHub also have separate saves.

Bundle scripts, fonts, sounds and images with your game and load them with
relative URLs. Internet access is off by default. The browser runs in one
fullscreen window. Popups, file pickers and Node.js APIs are unavailable.

Use Canvas or WebGL2 for graphics and Web Audio for sound. The runtime
requires hardware WebGL2. For video, use WebM with VP9 or AV1. For sound,
use Ogg Opus, Vorbis, PCM WAV, FLAC or MP3. The runtime can't decode H.264
or AAC, even if the browser reports support.

## Package a static folder

From the `paddle/` folder, make one archive for both console types.

```sh
couchmix pack --arch web
tar -tzf build/paddle-web.tar.gz
```

Look for `couchmix.json`, the entry page and every file the page loads.
When you [publish on GitHub](/docs/publish/release/), keep the
`paddle-web.tar.gz` filename. If a release also includes a native build
for the same game and processor, the console prefers that build.

## Package an npm build

If your project uses a bundler, check the files it produces. For a project
with a build script and a `package-lock.json`, start in the folder containing
`package.json`.

```sh
couchmix init --template web
npm ci
npm run build
couchmix pack --arch web --dir dist --no-build
```

Use `npm install` if you don't have a lockfile. If the build writes
`dist/index.html`, keep `entry` set to `index.html`. The kit treats `dist/` as
the root of the package. That also keeps tools and dependencies in
`node_modules/` out of the archive.

With a `build` script in `package.json`, the generated GitHub workflow runs
the npm build and packages `dist/` once. If your build writes to another
folder, change both `--dir` above and the workflow's `dir` input.

To [try the archive on the console](/docs/build/existing/#test-an-exported-folder),
unpack it outside the Git checkout and run `couchmix run` in the new folder.
This works even when Git ignores `dist/`.

## Pre-compile WebGL2 shaders at install time

On web runtime v2, set
[`prepare_shaders`](/docs/reference/manifest/#shader-preparation) in
`couchmix.json` to an HTML page (such as `"prepare.html"` or `"index.html"`)
that compiles and draws your WebGL2 shaders, reports progress, and signals
completion through `window.couchmixPrepare`:

```js
if (window.couchmixPrepare) {
  for (let i = 0; i < materials.length; i++) {
    compileAndDraw(gl, materials[i])
    window.couchmixPrepare.progress(i + 1, materials.length)
  }
  gl.finish()
  requestAnimationFrame(() => window.couchmixPrepare.done())
}
```

Test it on a paired console with `couchmix prepare-shaders`. The compiled
WebGL2 shaders persist in the console’s shared web cache across profiles
without writing into player saves.
