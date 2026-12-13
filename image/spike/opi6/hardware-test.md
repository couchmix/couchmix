# Orange Pi 6 hardware test, 2026-12-12

One standard Orange Pi 6 ran the local 7.0.14 kernel on BIOS OPI6BiosV0.8 with 8 GB RAM, a 128 GB microSD card, Intel AX210, 8BitDo Ultimate 2C Bluetooth (80NC) and a 1080p60 TV. The card received the kernel, boot hooks and configuration in stages. The [development image](README.md#build-a-standalone-development-image) still needs a fresh-card run on the board.

## What worked in the living room

- The controller paired before networking. The user finished Wi-Fi and player setup on the TV, opened Home and approved a developer connection. The SD card grew DATA to 111.1 GiB. The display, Wi-Fi and player came back after a full shutdown and cold start.
- The HDMI output was DP-4 on the fifth Linlon display device. The launcher selected it at login. The user saw the moving SDL3 bar, confirmed that the arrow disappeared and heard both stereo voices clearly after the HDMI buffer fix.
- After the cold start the user put the controller back in pairing mode. BlueZ replaced the bond. We could not establish whether the original bond would have reconnected on its own. With the Pi running, turning the controller off and tapping **Home** once restored Player 1 and D-pad control with no new pairing.
- When the physical controller disconnected after about 15 minutes idle, Couchmix paused the running demo and kept the bond. We verified the new wake instructions on the TV output. Try **Home** first. If its light stays on without a response, hold Home for three seconds to turn it off, then press Home once. Holding the separate Pair button starts a new pairing.

## Input and game checks

The developer tools launched temporary ARM64 diagnostics. The tests used the console's actual supervisor, input service, game sandbox, display and audio path. All diagnostic games were removed afterward.

- In the four-player test the physical 80NC stayed connected as Player 1. Three simulated pads sent 78 press and release cycles each during Wi-Fi traffic. SDL2 recorded all 468 transitions, in order and on the intended players. This measures the input path downstream of Bluetooth. It does not measure radio latency.
- Disconnecting the sole simulated controller six times in a game paused play every time. Each time we reattached it, explicitly resumed and verified the next button press and release in the game. All 12 transitions arrived on Player 1. A separate run exercised two Home and Resume cycles.
- A save counter continued across seven launches. When several pads arrived together after launch, SDL assigned new indices in discovery order. Attach pads before launch for predictable player numbering. See [how gamepad clones are enumerated](../../../console/input/virtualpad.py).
- The four-player run had one interval over 35 ms in 2,125 measured frames, with a maximum of 55.7 ms. The simple SDL3 and OpenGL ES tests each returned to the launcher three times. Mesa used llvmpipe for GLES 3.2. Rendering 96 overlapping translucent triangles at 1920×1080 took the frame rate down to 22.7 fps. It recovered to 60 fps in the final single-triangle stage. These are application timings from a synthetic scene.

## Load and integrity checks

- During 25 minutes of sampling, the HDMI connection and Bluetooth adapter were present in all 1,466 samples. The highest reading among the SoC thermal zones was 52 °C. The AX210 sensor peaked at 63 °C. All five CPU frequency groups reported their configured maximum during the steady part of the final all-core run. The sampled CPU cooling states remained zero.
- Stepped CPU tests used one, four, eight and twelve workers. The two all-core stages in the 25-minute sample lasted 165 and 180 seconds, with 1.5 and 3.75 GiB of resident test data respectively. Alternating byte patterns passed CRC32, SHA-256 and BLAKE2s checks over 908.8 GiB of repeated reads. The checks covered the allocated pages only.
- The AX210 joined a 5 GHz network. Fourteen 32 or 48 MiB transfers over SSH verified 512 MiB total in both directions, including 192 MiB during the input test and 192 MiB during CPU load. Connection setup was included. The Wi-Fi interface reported two transmit drops and zero receive or transmit errors.
- Two temporary-file tests on DATA verified 320 MiB after flushing and discarding cached pages. All 192 random reads and 60 simulated 128 KiB saves passed. The slowest save took 140 ms including file and directory sync. The SCSI error counter was already two when first sampled and stayed there through 2,641 more requests in the second test. The timeout count and both ext4 error counts were zero. The initial two errors remain unexplained.
- Four silent 16-second PipeWire streams requested 128, 256, 512 and 1,024 frames at 48 kHz. The hardware period stayed at 256 frames. Sampling the PCM during the 40-second game and transfer test found no restart or underrun.

## Audio under CPU load

The audible stereo check passed. The later silent tests exposed a separate problem. The ALSA hardware pointer kept moving while PipeWire missed deadlines upstream. At full CPU load a 24-second native PipeWire WAV with a 128-frame request took 28.34 seconds. The same file took 24.10 seconds without the CPU workload. A separate raw pipe test exceeded its 48-second deadline.

To check the path games actually use, we queued 48 kHz stereo silence into SDL2 with a 512-frame buffer and monitored the PulseAudio stream, game bus and HDMI sink in `pw-top`. With the machine idle, SDL drained 14 seconds of audio in 14.03 seconds, but its stream error count still rose by 15. During an additional 75 seconds of all-core work, 11 seconds took 14.34 seconds with a 128-frame graph quantum. Increasing the minimum to 256 or 512 reduced sampled stream errors but still took 12.59 to 14.04 seconds. We restored the original minimum. No one listened to the silent tests.

For the next audio pass, record per-node error counts and wall time as well as the PCM state. The measured PipeWire threads ran under ordinary scheduling with a real-time priority limit of zero. Check scheduling under game load before changing the HDMI buffers again.

## Hardware GPU (Mali-G720 MC10 / Panthor) verification

Two local kernel patches — [sky1-gpu.patch](kernel/sky1-gpu.patch) and [hda-dma-pool.patch](kernel/hda-dma-pool.patch) — resolved the earlier Panthor hang and unlocked full GPU L2 + SLC write-back caching:

- **Coherency and reset fixes:** Overrode Sky1 ACPI `CIXH5000` `_CCA = 1` to non-coherent (`cix-acpi-gpu-scan.c`) so ARM64 performs DMA cache maintenance on GPU page tables and buffers; reported `GPU_COHERENCY_NONE` to Mesa (`selected_coherency`); re-asserted the Sky1 SCMI GPU power domain and IDM grant on runtime resume and GPU reset with a 500 ms autosuspend delay; rate-limited and deduplicated SCMI GPU DVFS requests across all 6 OPPs (72–1000 MHz); moved `cix-ipbloq-hda`'s 7 MiB ACPI RSVL DMA pool into CMA (`cma=256M`); and pinned `labwc` to the connected `linlondp` card (`/dev/dri/card4`) plus `/dev/dri/renderD128` (`panthor`).
- **GPU L2 + SLC write-back cache unlock:** CIX's patch `00693` forced `AS_MEMATTR_AARCH64_INNER_OUTER_NC` on all GPU pages, bypassing Mali-G720's L2 cache (`16.6–19.2 GB/s` on L2-fit buffers). Enabling L2 write-back caching (`INNER_OUTER_WB | SH_MIDGARD_INNER`) for private GPU buffers while keeping imported DMA-BUFs (such as `linlondp` scanout buffers) uncached unlocked full L2/SLC bandwidth with zero display or readback corruption (`panthor.sky1_force_nc=1` remains available as a boot parameter fallback).
- **`couchmix-hw-check` passed native hardware graphics:** `GLES 3.1 Mali-G720 MC10 (Panfrost)`, `GL 3.1 Mali-G720 MC10 (Panfrost)`, `VULKAN 1.4 Mali-G720 MC10` (Mesa `26.1.6-1~bpo13+1`, CSF firmware v3.13.0). `panthor-fdinfo` GPU memory accounting and `devfreq-CIXH5000:00` thermal cooling are active.
- **Compositor and launcher:** `labwc` ran on Panthor GLES2 at ~2.6% CPU; `couchmix-launcher` held 60.0 fps (`p50=16.65 ms`, `dropped=0`, `hitches=0`).
- **1080p graphics and compute benchmarks (triple-buffered FBOs / Vulkan 1.4 @ 1000 MHz):**
  - 96 overlapping translucent triangles (was 22.7 fps on CPU `llvmpipe`): **370.6–389.6 fps** (2.6–2.7 ms/frame, ~17× faster).
  - 512 overlapping translucent triangles: **68.8–73.9 fps** (~35 GPix/s).
  - FP32 ALU shader (4096 FLOPs/px): **100.5 fps (~854 GFLOP/s)**.
  - 60,000 lit 3D triangles + depth: **735.9 fps (44.2 Mtris/s)** with forced NC → **1,751.9 fps (0.57 ms, 105.1 Mtris/s)** with L2+SLC WB (2.4× faster).
  - 1024×1024 multi-pass RTT ping-pong blur: **2,238 passes/s** (NC) → **3,164 passes/s (0.32 ms/pass)** (WB, +41%).
  - GLES 3.1 SSBO R/W bandwidth (1 MiB / 4 MiB / 16 MiB): **13.6 / 12.5 / 12.4 GB/s** (NC) → **90.0 / 85.4 / 45.9 GB/s** (WB, up to 6.8× faster; 65,536-word CPU readback: 0 mismatches).
  - Vulkan 1.4 `panvk` `vkCmdCopyBuffer` (256 KiB / 1 MiB / 4 MiB / 16 MiB): **16.6–17.1 GB/s** (NC) → **52.0 / 104.3 / 72.9 / 39.3 GB/s** (WB, up to 6.3× faster; 0 readback mismatches).
- **Sustained concurrent load & audio:** A 30-second 4-client GPU stress (`labwc` + launcher + GLES 3.1 + Vulkan 1.4) rendered **20,186 GLES frames (670.5 fps, 202/202 pixel checks passed)** and completed **8,454 Vulkan submits (528.4 GiB copied, 0 mismatches)** locked at 1000 MHz, peaking at **36 °C** with zero launcher frame drops and zero Panthor/Linlon kernel errors. A 10-second silent HDMI PipeWire stream under 1000 MHz GPU load completed in **10.08 s with 0 PipeWire errors**.

## Remaining qualification

Next, boot the combined image on spare media without credentials, repeat the controller-first setup, and start a cold boot with the 80NC already awake. Try Home without Pair and check that the bond survives. Test a real library game (GLES3 and Vulkan) and its saves, other radio models, 6 GHz, Ethernet, NVMe, display hotplug and signed updates separately. Keep updates disabled on the development card.
