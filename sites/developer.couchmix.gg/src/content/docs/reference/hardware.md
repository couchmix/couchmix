---
title: Hardware and graphics
description: Choose a Linux build for the console’s processor or a web build for both CPUs. Declare minimum memory and graphics APIs and test on the slowest device you support.
---

For native games, choose the build for the console’s processor, even when
your development computer has a different CPU. The kit picks the target
for you during [`couchmix dev`](/docs/develop/playtest/).
One [web build](/docs/build/web/) works on both processors.

## Build targets

| Console | GPU | Target |
| --- | --- | --- |
| [Raspberry Pi 5](https://couchmix.gg/devices/raspberry-pi-5/) | VideoCore VII | `arm64` |
| [Radxa ROCK 5C](https://couchmix.gg/devices/rock-5c/) | Mali-G610 MC4 | `arm64` |
| [Orange Pi 5B](https://couchmix.gg/devices/orange-pi-5b/) | Mali-G610 MC4 | `arm64` |
| [AYN Odin 2 Portal](https://couchmix.gg/devices/ayn-odin-2-portal/) | Adreno 740 | `arm64` |
| [x86-64 PC](https://couchmix.gg/devices/x86-64/) | Varies by model | `amd64` |

The Pi 5 needs [16 KiB alignment](/docs/reference/runtime/#native-binaries)
for ARM64 executables and libraries. The ROCK 5C Lite lacks the GPU in the
standard ROCK 5C.

## Declare requirements

Set `hardware` inside the game’s [manifest entry](/docs/reference/manifest/).
This game needs 768 MiB of memory and can draw with either OpenGL ES 3.1
or Vulkan 1.2.

```json title="couchmix.json"
{
  "games": {
    "star-hop": {
      "exec": ["bin/star-hop"],
      "hardware": {
        "memory_mb": 768,
        "graphics": {
          "gles": "3.1",
          "vulkan": "1.2"
        },
        "gpu_tier": {
          "min": 1,
          "best": 3
        },
        "cpu_tier": {
          "min": 2
        }
      }
    }
  }
}
```

Each field is optional.

- **`memory_mb`** is the minimum memory available to the game, in MiB.
  Use a whole number from 1 to 1,048,576. Couchmix blocks installation and
  launch if the game’s memory budget is smaller.
- **`graphics`** lists the APIs your game can use. The console needs
  to meet just one of the listed minimum versions. Use `gl` for desktop
  OpenGL, `gles` for OpenGL ES or `vulkan` for Vulkan. Write each version
  as a quoted string such as `"3.1"`. Omit the field if you have no minimum.
  Missing required APIs block installation and launch.
- **`gpu_tier`** describes the graphics tier needed (`min`) and recommended
  (`best`), as whole numbers from 1 upward (`best >= min` when both are set).
  Tiers are soft guidance: a weaker GPU shows a calm warning before install
  and play, and never blocks launch.
- **`cpu_tier`** uses the same `{ "min", "best" }` shape for processor-heavy
  games (emulators, simulations, heavy JS). Most games can omit `cpu_tier`.
  GPU and CPU tier numbers are independent ladders and not comparable across
  axes. Omitting `hardware` shows `Requirements: Not specified` on the game
  page.

Only list renderers the game can actually select. For example, if your
engine always starts in Vulkan, listing GLES as a fallback could let it
start on a console where it can’t draw a frame.

Web games require hardware WebGL2. The [web runtime](/docs/reference/runtime/#web-runtime)
checks for it when the game opens. Leave out `hardware.graphics` unless
you also require a specific native graphics API.

## Choose quality at launch

Couchmix mounts a read-only JSON snapshot of the console’s capabilities at
`/run/couchmix/hardware.json` (and sets `COUCHMIX_HARDWARE_FILE` to that path)
for every native game. Starting with **web runtime v2**, the same frozen object
is exposed on `window.couchmix.hardware` for both single-profile and
multi-profile web games (older web runtimes and desktop browsers leave
`window.couchmix?.hardware` undefined).

```json title="/run/couchmix/hardware.json"
{
  "version": 1,
  "gpu_tier": 3,
  "cpu_tier": 2,
  "memory": {
    "total_mb": 8192,
    "game_max_mb": 7680,
    "vram_budget_mb": 3840
  },
  "cpu": {
    "arch": "arm64",
    "cores": 8
  },
  "graphics": {
    "preferred": "vulkan",
    "apis": {
      "gles": "3.2",
      "vulkan": "1.4"
    },
    "max_texture_size": 16384
  },
  "form_factor": "handheld",
  "mode": "default"
}
```

- **`gpu_tier` / `cpu_tier`** — Positive integers (`1` upward) on independent
  ladders for choosing initial graphics and simulation presets. Both fall back
  to `1` if the console has not been benchmarked yet.
- **`memory`** — Total console RAM (`total_mb`, or `null` if unavailable),
  game cgroup allowance (`game_max_mb`), and clamped Vulkan heap budget
  (`vram_budget_mb`, or `null` when disabled), all in MiB.
- **`cpu` / `graphics`** — Architecture, logical core count, preferred native
  renderer (`gles` or `vulkan`), detected native graphics API versions (`apis`,
  or `{}` if the startup probe failed), and `max_texture_size` (`null` if
  unavailable — guard against `null` before passing to `Math.min`). For web
  games, `graphics.preferred` and `graphics.apis` describe the console’s native
  graphics stack; web games still render through WebGL2.
- **`form_factor`** — `"handheld"` when launching onto an internal handheld
  panel, or `"tv"` on TV consoles and docked handhelds. Use it for UI font
  scale and HUD margins.
- **`mode`** — `"default"` or `"performance"`. When `"performance"` is set, the
  platform has already applied any resolution cap; reduce non-resolution costs
  (shadows, LOD, post-FX, particles) instead of double-downscaling resolution
  on top of the window size Wayland gives you.

Web games can read the same fields directly from `window.couchmix?.hardware`:

```js
const hw = window.couchmix?.hardware
const shadows = hw && hw.gpu_tier >= 3 && hw.mode !== "performance"
```

Flat environment variables are also exported for shell wrappers and minimal
native games:

| Variable | Value |
| --- | --- |
| `COUCHMIX_HARDWARE_FILE` | Path to the read-only hardware JSON snapshot (`/run/couchmix/hardware.json`) |
| `COUCHMIX_GPU_TIER` | Detected GPU tier integer (`1` upward) |
| `COUCHMIX_CPU_TIER` | Detected CPU tier integer (`1` upward) |
| `COUCHMIX_HARDWARE_MODE` | `"default"` or `"performance"` |
| `COUCHMIX_PREFERRED_GRAPHICS` | Preferred renderer, `gles` or `vulkan` |
| `COUCHMIX_MEMORY_MAX` | Total game memory limit in bytes |
| `COUCHMIX_VRAM_BUDGET` | Vulkan heap budget in bytes, when enabled |

Use `hardware.json` (or `window.couchmix.hardware`) for startup choices that
are expensive to swap mid-frame — initial visual presets, simulation density,
texture mip caps, and handheld vs. TV UI scale — and combine them with
closed-loop frame timing (dynamic resolution or adaptive LOD) to handle scene
spikes and sustained thermal throttling at runtime.

The console normally keeps 512 MiB of system memory for itself. GPU buffers
count toward the game’s limit. The default Vulkan budget is half the game
limit and comes out of that same allowance. Read `memory.game_max_mb` or
`COUCHMIX_MEMORY_MAX` for the actual budget, since two devices with the same
GPU can have different amounts of memory.

## Measure on the device

Run the busiest level on the slowest device you plan to support. Keep
`couchmix stats` open in another terminal or take a single reading with
`couchmix stats --once --json`. Check memory while switching levels,
when textures from both may be loaded at once.

For 60 frames per second, each frame has about 16.7 ms. If frame times
spike on a 4K TV, try the [default display scale](/docs/reference/controllers/#display-and-sound)
first. The headless simulator uses software rendering, so measure graphics
performance on real hardware.
