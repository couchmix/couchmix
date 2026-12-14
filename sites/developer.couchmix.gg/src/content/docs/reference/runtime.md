---
title: Runtime and libraries
description: Couchmix runs native Linux games on Wayland and serves web games through a local browser runtime. Check shared libraries, binary alignment and browser features.
---

Couchmix runs native Linux games and [web games](#web-runtime).
For a native game, the console opens the program named in
[`exec`](/docs/reference/manifest/#native-launch-command) with the game
folder mounted read-only at `/app`. This is also the working directory, so
opening `assets/map.png` reads `/app/assets/map.png`.

## Native binaries

Build a separate executable for each CPU you support. Both targets accept
static binaries and dynamically linked binaries that use the system’s glibc
loader.

| Target | Linux loader | Page alignment |
| --- | --- | --- |
| `arm64` | `/lib/ld-linux-aarch64.so.1` | 16 KiB |
| `amd64` | `/lib64/ld-linux-x86-64.so.2` | 4 KiB |

The kit checks ARM64 files for 16 KiB alignment so the same package works on
the Raspberry Pi 5 and boards with smaller pages. If you get a
`PT_LOAD` alignment error, rebuild the file named in the error. For GCC
or Clang, add `-Wl,-z,max-page-size=16384` to the link step for that
executable or shared library.

To start from a script, use an absolute interpreter path on the first line
and Unix line endings. For a game that accepts a `--settings` argument, set
`"exec": ["start.sh"]` and use this script to pass a path in the
[active profile’s save folder](/docs/reference/storage/).

```sh title="start.sh"
#!/bin/sh
exec ./bin/star-hop --settings "$COUCHMIX_SAVE_DIR/settings.json"
```

Mark the script executable with `chmod +x start.sh`. The interpreter must
exist on the console. Using the shell’s `exec` lets the game receive quit
requests directly.

## Shared libraries

The console includes these libraries from Debian trixie. The
[runtime package list](https://github.com/couchmix/couchmix/blob/main/console/setup/steps/packages.sh)
gives their exact package names.

| Area | Available libraries |
| --- | --- |
| SDL2 | Core, image, mixer, TTF and net |
| SDL3 | Core, image and TTF |
| Graphics | EGL, OpenGL ES, OpenGL, GLU, Vulkan, Mesa and GBM |
| Sound | OpenAL, PulseAudio, ALSA and PipeWire |
| Windowing | Wayland EGL, libdecor, xkbcommon, X11, Xext and Xi |

Games display through Wayland. The X11 libraries let programs link, but
there’s no X server in the game environment. For audio, use SDL’s default
output or a PulseAudio client. See [Display and sound](/docs/reference/controllers/#display-and-sound).

Ship other libraries directly in `lib/` at the game root. The console sets
`LD_LIBRARY_PATH` to `/app/lib`. Use the same CPU target for every library
and the executable. Include the filename the executable requests, including
any version number.

```text
star-hop/
  bin/star-hop
  lib/libcrystals.so.2
  assets/map.png
  couchmix.json
```

## Diagnose a failed launch

1. Run `couchmix check --arch arm64` or `couchmix check --arch amd64` for
   the [target console](/docs/reference/hardware/). Check the program path,
   target and alignment if the build fails.
2. Run `couchmix run` on a paired console, then read
   `couchmix logs --no-follow`. A successful local check can still miss a
   library that the game loads when it starts.
3. On Linux, run `readelf -d bin/star-hop` and look at the `NEEDED` lines.
   If the log names a missing library, check that your package includes
   that exact filename. A bundled library may have dependencies of its own.

For a working build, see the [SDL3 starter](/docs/build/sdl3/). The
[debugging guide](/docs/develop/debug/) covers logs and memory use
during play.

## Web runtime

The console opens the HTML page named in [`entry`](/docs/reference/manifest/#web-packages)
in a single fullscreen window. Package your [web game](/docs/build/web/)
as static files. Couchmix provides the browser and serves your files over
a private HTTP connection on the console. Use relative URLs for assets.

### First launch

Web games share one copy of Electron. Allow about 105 MiB for the download
and 295 MiB for the installed runtime, in addition to your game and the
console’s 256 MiB free-space reserve.

With game development access, the console downloads its own runtime on
first launch if needed. With full access, the kit checks the console’s
required version and architecture before
sending the runtime over SSH. For [offline play](/docs/build/web/#first-launch-and-offline-play),
it can reuse a download after checking the file size and SHA-256.

- macOS and Linux use `~/.cache/couchmix/runtimes/web/` by default. If
  you set `XDG_CACHE_HOME`, the kit uses that directory instead of `~/.cache`.
- Windows uses `%LOCALAPPDATA%\couchmix\runtimes\web`.

### Browser features

- Draw with Canvas or WebGL2 and play sound with Web Audio. The runtime
  requires hardware WebGL2, even for a 2D game. WebGPU is unavailable.
- Use Ogg Opus, Vorbis, PCM WAV, FLAC or MP3 for audio and WebM with VP9 or
  AV1 for video. The runtime cannot decode H.264 or AAC, even when
  `canPlayType()` reports support.
- Read [controllers with the Gamepad API](/docs/reference/controllers/#web-controllers)
  and [save progress in the browser](/docs/reference/storage/#web-saves).
- Keep navigation inside the game. Popups, file pickers, browser downloads
  and Node.js globals are unavailable.

Run `couchmix logs` to read `console.log()` output, uncaught exceptions
and unhandled promise rejections while the game runs.
