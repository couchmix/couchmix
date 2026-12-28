# Couchmix web runtime

## Hardware spike · 2026-12-11

The designated test board was the Orange Pi 5B (RK3588S, 4 KiB pages,
Couchmix 50d55b65, Mesa 26.1.6). It had no HDMI display attached. A separate
labwc headless output at 1920×1080, 60 Hz used the board's Panthor render
node. The game used the installed Wayland proxy, security context, seccomp
filter, bubblewrap namespaces, systemd scope and PipeWire game bus. The
runtime came from the writable partition and was mounted read-only. No
packages were installed on the board.

* The probe reported ANGLE on Mesa Mali-G610 MC4 (Panfrost), OpenGL ES 3.1.
  Steady samples were 58–59 fps on the headless output. The first submitted
  frame took 970 ms with empty game caches and profile, measured from scope
  launch. OS page caches were warm. At seven seconds the scope had 10
  processes and 291,266 KiB total PSS. The GPU client reported 83 MiB
  drm-total-memory and 10 MiB panthor-resident-memory. These overlap process
  accounting. Shared memory used 7,352,320 bytes of the 256 MiB mount.
* SIGTERM and compositor close both exited 0 in under 200 ms. Each following
  launch recovered the preceding save token from both IndexedDB and
  localStorage. This also worked with the filtered internet connection
  enabled. A constant port inside each private network namespace keeps the
  storage origin stable across launches.
* The cgroup acknowledged a 1.5 second freeze. The GPU context survived
  and WebAudio continued at 48 kHz. The PipeWire sink monitor recorded the
  440 Hz tone fading from 1,854 RMS to zero and back to 1,854 (16-bit
  samples), with no increase in peak sample-to-sample step during either fade.
* Four virtual evdev pads hot-plugged in P4, P2, P1, P3 order. The page saw
  the correct indices, buttons and disconnect events. All four returned
  matching strong and weak force-feedback commands (42,598 and 29,491)
  through SDL2. An intentional exception reached the game log.
* Removing GPU access, killing the renderer, killing the GPU process and
  requesting a missing entry each exited 1. An HTTP 404 needs a separate
  status check because Chromium can finish loading its error document.
* Both target loaders resolved the bundled libraries against extracted
  Couchmix filesystems. ARM64 ELF segments passed the 16 KiB alignment check.
  The replacement FFmpeg libraries had no H.264 or AAC decoders on either
  architecture. An amd64 Xvfb smoke test without a GPU correctly refused
  software rendering.

This run did not exercise a TV, physical motors, a Pi 5 with a 16 KiB
kernel, a ROCK 5C, an Odin 2 Portal or an accelerated x86 PC. A virtual
output measures frame callbacks, not presentation at the HDMI connector.

## Odin 3 graphics

On the AYN Odin 3 (CQ8725S, Adreno 830, Mesa 26.1.6), Nonsense showed
scrambled frames during the animated title and loading screens, and all
four failed launches logged Freedreno GLES CCU faults and GPU resets in
Electron 44.5.1 even with `FD_MESA_DEBUG=sysmem` and software
rasterization. Falling back to CPU compositing avoided the faults at
1080p but added WebGL readback overhead and crashed at 4K (`3840×2160`).

Instead, the Odin 3 board environment (`50-couchmix-odin3-mesa.conf`)
sets `COUCHMIX_WEB_ANGLE=vulkan`. `jail.py` allowlists that variable for
web games and read-only bind-mounts the console's system `libvulkan.so.1`
at `/runtime/libvulkan.so.1` (where Electron's bundled ANGLE calls
`dlopen()`), and `couchmix-web` switches Electron to
`--use-gl=angle --use-angle=vulkan`. This routes ANGLE, GPU compositing,
rasterization, 2D canvas, and WebGL2 through Mesa Turnip Vulkan 1.4 with
zero readback.

With Turnip Vulkan on a private Wayland output (scripted solo input in
Nonsense level 1-1, no physical panel measurements), shader preparation
exited 0 (`2/2`), a 6× title-reload + 20 s gameplay stress run at
`1920×1080@120Hz` averaged 59.8 fps (`p50 16.68 ms`, `p95 22.25 ms`,
`p99 26.69 ms`, `0` gaps > 32 ms), and a native `3840×2160@60Hz` run
held 60 fps during its 6 s gameplay sample (`max 17 ms`; full-run
`p50 16.10 ms`, `p95 16.41 ms`, `p99 29.75 ms`), all with zero kernel
GPU faults and clean title/loading/gameplay frames.

When retesting a Freedreno GLES or Electron update, remove
`COUCHMIX_WEB_ANGLE=vulkan` in `50-couchmix-odin3-mesa.conf`, check the
title animation, character selection, level transition and gameplay on
an idle handheld, verify the hardware WebGL2 renderer, and check the
kernel log for GPU faults even after a clean game exit. A separate
Wayland display shares the GPU, so a lockup can still stall the handheld.

## Reproducing the probe

Use the exact switches in `couchmix-web`. The complete library inputs and
their SHA-256 digests are in `build-inputs.sha256`. The builder copies the
real shared objects by SONAME, including the NSS modules and their check
files. Mesa, glibc, SDL, Wayland and audio come from the console.

Build in a new directory, supplying an extracted target image for loader
checks. Cross-checking needs the target qemu-user executable on PATH.

```sh
python3 console/web-runtime/build.py arm64 /tmp/runtime --sdk podman --rootfs /path/to/rootfs
node --test console/web-runtime/tests/*.test.cjs
```

Claim the device with `console/setup/claim.sh`. Copy the staged runtime,
`probe/` and `tests/board.py` into a private scratch directory there.
From that directory run the following with the name on the claim and the
appropriate Wayland display.

```sh
WAYLAND_DISPLAY=wayland-0 python3 board.py --who "$WHO" --runtime runtime --probe probe
WAYLAND_DISPLAY=wayland-0 python3 board.py --who "$WHO" team solo guest guest
```

The second sequence needs a console with multi-profile support.
It creates two synthetic players, checks that P2 sees their
personal save when playing solo, then launches twice with only a Guest.
Both Guest runs must see the latest shared record and start with fresh
IndexedDB and localStorage. Run the packaged Xvfb tests below as well.
They exercise hotplug ordering, a canvas draw and the isolated preload.

The page emits JSON after `WEB_PROBE`. Press A for 350 ms of rumble, B to
save again, or X to log a deliberate exception. Compare each written token
with both previous values on the next run. Release the claim when done.

## Building a release

The Couchmix web runtime workflow builds each architecture on a native
runner. It uses the console's Debian base for dynamic loader checks.
The builder verifies Electron, FFmpeg and each Debian input against
`build-inputs.sha256`, checks ELF alignment, and writes a sorted archive
with fixed timestamps and modes. On a native build it also queries
FFmpeg's decoder registry. Browser codec detection can still claim H.264
or AAC is available after replacing the library.

1. Dispatch the workflow on main with the publish field empty. Download
   the two artifacts for hardware testing. Extract each archive into its
   own empty directory with `tar --zstd -xf` and run the probe above.
2. Run `python3 console/web-runtime/release.py --run RUN_ID` with an
   authenticated GitHub CLI. Review the reported version, sizes and hashes.
   Put them and the release tag (`web-runtime-vN`) in
   `console/runner/web_runtime_pins.py` and land the change. The installer
   requires `resources/app/session.cjs`, `resources/app/storage.cjs`,
   `resources/app/prepare.cjs`, and `resources/app/hardware.cjs`. Multi-profile
   web games refuse to start on an outdated runtime without the session bridge
   so players cannot lose records to a desktop fallback.
3. Dispatch the workflow on main again with the original run ID in
   `publish_run`. This verifies the candidate against the OS pins and
   checks both uploaded files before publishing. Keep previous tags and
   assets available for consoles running older OS versions.

For a local candidate use the builder command above with `--dist out`.
It requires Python 3.11+, curl, unzip, dpkg-deb, binutils and zstd.
Omit `--sdk podman` when using the target's installed GCC and SDL2
development package. Use the native runner artifacts for release pins.
Debian's cross compiler can embed an extra package note in the pad
helper, which changes the archive hash.
Verify the packaged bridge on a native test machine
with `xvfb-run -a console/web-runtime/tests/pads.sh /tmp/runtime/electron`.
