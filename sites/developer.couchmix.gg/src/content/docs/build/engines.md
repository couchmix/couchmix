---
title: Which game engines can I use with Couchmix?
description: Match your engine’s export to a Linux ARM64, Linux x86-64 or web package. Check the renderer and runtime on a console before you release.
---

Couchmix runs native Linux programs and self-contained web games. Start with
the files your engine exports. A project file, a Windows executable or an
Android APK alone won't run on the console.

One web export can cover both processors with the [current kit and console](/docs/start/install/#check-your-kit-version).
For a native game, make a separate Linux package for each processor you support.
The dev kit checks the files, but a successful check can't tell you whether
an engine will open a window or draw the first frame.

## Choose an export

These are packaging options to try when your engine and version offer the
listed export. The table doesn't certify individual engines or promise that
every exporter supports both processors.

| Engine or framework | Export to try | What to check |
| --- | --- | --- |
| [Godot 4](/docs/build/godot/) | Linux ARM64 or x86_64 preset | Match the preset to the CPU and keep the separate `.pck` if present. |
| [Defold](/docs/build/defold/) | Linux bundle | Keep `game.projectc`, the executable and the archive files together. |
| [SDL3](/docs/build/sdl3/) | Linux executable | Start with the kit’s C example and test controller hotplug. |
| Unity, Unreal Engine, GameMaker | [Linux player or standalone build](/docs/build/native/#prebuilt-linux-games) for the target CPU | Verify Wayland support and the renderer in that build. A Linux x86-64 export covers PC consoles only. |
| PICO-8, Ren’Py, LÖVE | A complete Linux game with its runtime, or a static web export if available | Bundle the required runtime or player files. A cartridge, script or `.love` file needs a player. |
| MonoGame | [Self-contained .NET build](/docs/build/dotnet/) | Include the game content and CPU-specific native dependencies. |
| Bevy | [Rust executable](/docs/build/rust/) | Enable a Wayland backend, copy the assets and check the GPU features used by the renderer. |
| Phaser, Three.js, PixiJS | [Static web folder](/docs/build/web/) | Include the bundled JavaScript and assets. Load them with relative URLs. |
| GDevelop, Babylon.js, PlayCanvas | [HTML and JavaScript export](/docs/build/web/#package-a-static-folder) | Test without a development server or remote assets. Use Canvas or WebGL2. |

## Check the target

- **Native Linux.** Use `arm64` for the supported boards and AYN Odin handhelds.
  All ARM64 executables and shared libraries need 16 KiB alignment for the Pi 5.
  Use `amd64` for a 64-bit Intel or AMD PC. The game opens a Wayland window.
  Choose a working OpenGL ES, OpenGL or Vulkan renderer for the
  [target hardware](/docs/reference/hardware/).
- **Web.** Use `web` for one static export on both processors. The
  [web runtime](/docs/reference/runtime/#web-runtime) requires hardware WebGL2
  even for Canvas games. It provides neither WebGPU nor Node.js APIs.

## Test a clean export

For a web game with its first page at `dist/index.html`, select the web
template explicitly. Run these commands in the project folder containing
`dist/`. The first command sets up the project without adding a release workflow.

```sh
couchmix init --template web --no-workflow
couchmix pack --arch web --dir dist --no-build
```

If the project already has a [manifest](/docs/reference/manifest/),
check that `entry` is `index.html`. Paths start inside the packaged folder.

For a [native export](/docs/build/native/#prebuilt-linux-games), use
`couchmix init --template generic --no-workflow` and set `exec` to the
Linux launch command. In the pack command, replace `web` with `arm64` or `amd64`.

[Try the packaged files](/docs/build/existing/#test-an-exported-folder)
on a paired console. Open a level, play with a controller, save and restart.
If the game won't start, [check the error and the log](/docs/develop/troubleshooting/).
