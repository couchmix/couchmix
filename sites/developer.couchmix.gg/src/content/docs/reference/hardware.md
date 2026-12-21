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

Native games can read these environment variables at startup.

| Variable | Value |
| --- | --- |
| `COUCHMIX_GPU_TIER` | Detected GPU tier integer (`1` upward) |
| `COUCHMIX_CPU_TIER` | Detected CPU tier integer (`1` upward) |
| `COUCHMIX_PREFERRED_GRAPHICS` | Preferred renderer, `gles` or `vulkan` |
| `COUCHMIX_MEMORY_MAX` | Total game memory limit in bytes |
| `COUCHMIX_VRAM_BUDGET` | Vulkan heap budget in bytes, when enabled |

Use `COUCHMIX_GPU_TIER` and `COUCHMIX_CPU_TIER` to choose initial settings,
then check that the renderer supports the features you use. For example, start
with smaller textures and fewer shadows on GPU tier 1 devices.

The console normally keeps 512 MiB of system memory for itself. GPU buffers
count toward the game’s limit. The default Vulkan budget is half the game
limit and comes out of that same allowance. Read `COUCHMIX_MEMORY_MAX`
for the actual budget, since two devices with the same GPU can have
different amounts of memory.

## Measure on the device

Run the busiest level on the slowest device you plan to support. Keep
`couchmix stats` open in another terminal or take a single reading with
`couchmix stats --once --json`. Check memory while switching levels,
when textures from both may be loaded at once.

For 60 frames per second, each frame has about 16.7 ms. If frame times
spike on a 4K TV, try the [default display scale](/docs/reference/controllers/#display-and-sound)
first. The headless simulator uses software rendering, so measure graphics
performance on real hardware.
