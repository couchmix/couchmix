# Hardware profiles and game compatibility for Couchmix

Implementation brief · v3

## Outcome

Give Couchmix a principled way to run across heterogeneous ARM64 and x86-64
consoles (including arbitrary BYOH PCs) while serving three kinds of games:
**adaptive games** that scale resolution/LOD/assets, **fixed-minimum games**
with a hard floor, and **unknown-minimum games** whose authors never declared
requirements.

- **Hard facts block; performance never does.** Architecture, graphics APIs,
  and memory budgets block installation and launch when a console physically
  cannot run a game. Performance tiers only warn, so a borderline BYOH box is
  never falsely locked out.
- **Separate `gpu_tier` and `cpu_tier` ladders, anchored to real devices.**
  Replace the old `light`/`standard`/`high` string heuristic (which currently
  collapses a 0.4 TF ROCK 5C, a 0.4 TF Intel UHD laptop, a 1.8 TF Orange Pi 6,
  a 4.2 TF Radeon 780M, and a 20 TF desktop GPU into `"high"`) with two
  independent, open-ended integer ladders: a 4–5 rung GPU ladder and a ~3 rung
  CPU ladder, with no combined score. Warnings name the actual bottleneck
  (*graphics chip* vs. *processor*), and every published rung has a real
  benchmarked anchor.
- **Dedicated first-boot benchmark + Settings re-run.** Every console—both
  official boards and BYOH PCs—runs the same ~8–10 s GLES 3 + CPU benchmark as
  its own clean first-boot setup step (cached by hardware fingerprint, with a
  manual re-run in Settings). Tiers are never unknown/pending, and raw scores
  stay private so the benchmark can evolve without breaking games.
- **Pre-download compatibility everywhere.** GitHub and itch.io catalogs carry
  `hardware` declarations and the console evaluates them *before* download on
  Discover and GamePage, with an explicit **"Hardware requirements not
  specified"** state for undeclared games.
- **Structured runtime contract for adaptive games (native and web).** Mount a
  read-only `/run/couchmix/hardware.json` (`COUCHMIX_HARDWARE_FILE`) into the
  game jail and mirror it onto `window.couchmix.hardware` for web games—giving
  adaptive engines `gpu_tier`, `cpu_tier`, exact memory/VRAM budgets, graphics
  capabilities, `form_factor`, and user `mode` (`default` vs. `performance`).
- **Early frame-histogram collection + platform resolution cap.** Start
  recording commit-interval histograms in `wlproxy.c` early (with no UI) so the
  slow-game detector is calibrated on real multi-board data. Pair that with a
  per-game **Performance mode** toggle (`wp_viewporter` 720p cap in `wlproxy.c`
  with input coordinate rescaling) to help fill-bound games that never read
  `hardware.json`.
- **Honest declarations in `couchmix dev`.** Playtesting on a paired console
  suggests `memory_mb` and `graphics` from observed peaks alongside the paired
  console's tiers, and dev overrides let developers test lower-tier and
  tighter-RAM codepaths directly.

### Explicit non-goals

- **No raw benchmark scores in the game API.** Scores stay private and exist
  only to place a console on the GPU and CPU ladders.
- **No combined "overall class" number.** Combining a ~35× GPU spread and a ~6×
  CPU spread into one integer forces artificial boundaries and hides asymmetric
  BYOH hardware.
- **No GPU-name lookup tables for performance.** Official boards are benchmark
  calibration fixtures, not hardcoded overrides.
- **No EDID physical screen inches (`screen_inches`).** Living-room TVs
  routinely ship placeholder dimensions (`1600×900 mm` or `160×90 mm`, visible
  in [lg-1080p.json](../system/tests/wlr-randr/lg-1080p.json) and
  [samsung-4k30.json](../system/tests/wlr-randr/samsung-4k30.json)). Use
  board/connector state for `form_factor` (`"tv"` vs. `"handheld"`).
- **No `memory.unified` flag or live battery/dock polling in `hardware.json`
  (v1).** `vram_budget_mb` already communicates GPU memory limits, and
  `hardware.json` stays an immutable launch snapshot.
- **No fake GPU slow-down in dev tooling.** Dev overrides test lower tier
  presets and `MemoryMax` budgets without pretending to emulate a slower GPU's
  frame times.

---

## Architecture overview

```mermaid
flowchart LR
    subgraph Setup["First-Boot Setup & Hardware Profile"]
        PROBE["runner/hardware.py (fast sync probe <0.5s)"]
        STEP["First-boot / Settings bench step (~8-10s)"]
        BENCH["runner/hw_bench (GLES 3 + CPU 1T/4T)"]
        CACHE["~/couchmix/meta/hardware-bench.json"]
        STEP --> BENCH --> CACHE
        PROBE --> CACHE
    end

    subgraph Control["Supervisor & Library"]
        SUP["couchmix-supervisor"]
        CAT["GitHub + itch catalogs (with hardware)"]
        STORE["library/store.py (SQLite: games, settings, perf)"]
        EVAL["hardware.evaluate()"]
        PROBE --> SUP
        STEP -- "hardware_changed" --> SUP
        CAT --> EVAL
        SUP --> EVAL
        SUP <--> STORE
    end

    subgraph Surfaces["Player & Game Surfaces"]
        UI["couchmix-launcher (Setup, Discover, GamePage, Settings)"]
        JAIL["runner/jail.py (/run/couchmix/hardware.json + env)"]
        WEB["web-runtime/preload.cjs (window.couchmix.hardware)"]
        WLP["runner/wlproxy.c (commit histograms + wp_viewporter cap)"]
        DEV["couchmix dev (playtest summary + overrides)"]

        EVAL --> UI
        SUP --> JAIL
        JAIL --> WEB
        SUP --> WLP
        WLP -- "interval histogram" --> STORE
        SUP --> DEV
    end
```

---

## 1. Separate GPU and CPU tier ladders

Across the Couchmix fleet in [devices.toml](../sites/couchmix.gg/devices.toml),
GPU throughput spans ~35× (`0.12 TF` → `4.2 TF`, and 100×+ with discrete GPUs)
while CPU throughput spans ~6× (`2.1k` → `12.1k GB6`), and the Pi 5 and ROCK 5C
share the same Cortex-A76 big cores. Keeping two independent integer ladders
avoids artificial CPU splits while serving both GPU-bound 3D games and
CPU-bound emulators, single-threaded web games, and simulations.

**Numbers are not comparable across ladders** (GPU 2 and CPU 2 do not mean
"matched"; docs must state this explicitly). **Memory stays orthogonal** via
exact `memory_mb` / `memory_max_mb`.

### GPU ladder (`gpu_tier`, ~2.5–3× real step per rung)

| `gpu_tier` | Reference anchor(s) | Typical GPU ballpark | Typical workload |
| --- | --- | --- | --- |
| **1** | Raspberry Pi 5 | ~0.12 TF (V3D) · 17 GB/s | 2D, pixel art, retro |
| **2** | Radxa ROCK 5C / Orange Pi 5B | ~0.4–1.0 TF (Mali-G610 / N100) · 34 GB/s | 2D & light/stylized 3D |
| **3** | Orange Pi 6 / AYN Odin 2 Portal | ~1.8–2.1 TF (Mali-G720 / Adreno 740) · 67–102 GB/s | Moderate modern 3D |
| **4** | MINISFORUM UM780L (Radeon 780M) | ~3.4–4.2 TF (RDNA 3 / Adreno 830) · 85–120 GB/s | Heavy indie / 1080p60 3D |
| **5** *(add once anchored)* | BYOH discrete AMD/Intel GPU / Strix Halo | 10+ TF · 250+ GB/s | 1440p/4K, high-refresh, heavy 3D |

### CPU ladder (`cpu_tier`)

| `cpu_tier` | Reference anchor(s) | Typical CPU ballpark |
| --- | --- | --- |
| **1** | Raspberry Pi 5 / Radxa ROCK 5C / Orange Pi 5B | 4× Cortex-A76 (~2–3k GB6) |
| **2** | Orange Pi 6 / AYN Odin 2 Portal | Modern ARM big cores (~5.8–6.5k GB6) |
| **3** | MINISFORUM UM780L (Ryzen 7840HS) and faster desktop/mini-PC CPUs | Zen 4 / Oryon (~10–12k+ GB6) |

### Ladder rules

- **Every published rung needs a real benchmarked anchor.** Do not ship GPU 5
  until calibrated on a real discrete-GPU or Strix Halo console running
  Couchmix; add higher rungs (`5`, `6`, … on GPU; `4`, … on CPU) at the top
  only when real anchors exist.
- **Unify with the website.** Update [devices.toml](../sites/couchmix.gg/devices.toml)
  so shop device comparisons align with these GPU and CPU tiers instead of
  stuffing Orange Pi 6 and UM780L (780M) into one bucket while leaving
  `"Heavy 3D"` empty of Couchmix hardware.

---

## 2. First-boot benchmark, Settings re-run & fingerprinting

### Why a dedicated setup step beats a background boot run

Couchmix already has a stepped first-boot setup flow for TV and Wi-Fi in
[netsetup.py](../launcher/couchmix_launcher/netsetup.py). Making the hardware
benchmark its own short step (~8–10 s with a progress indicator, *"Measuring
your console's performance…"*) eliminates an entire class of complexity:

- **Tiers are always present.** No `null` tiers in `hardware.json`, no
  "pending" branch in `hardware.evaluate()`, no race cancelling a benchmark
  when the player launches a game, and no live mutating of open game pages on
  first boot.
- **Cleaner measurements.** Nothing else is competing for CPU or GPU, and an
  8–10 s window gives rock-solid clock warmup and repeatability.

### Lifecycle & edge cases

1. **Fast startup probe (<0.5 s, synchronous):**
   - [hardware.py](../console/runner/hardware.py) and
     [graphics_probe.py](../console/runner/graphics_probe.py) still run quickly
     before `sd_notify("READY=1")` ([couchmix_supervisor.py:3260](../console/supervisor/couchmix_supervisor.py#L3260))
     to probe `MemTotal`, `memory_max_mb`, EGL/GL/GLES versions,
     `max_texture_size`, Vulkan version + queue-submit check, `software_gpu`,
     and `preferred_graphics`, and to load the cached tiers from
     `~/couchmix/meta/hardware-bench.json` when the fingerprint matches.
2. **First-boot step:**
   - Runs `hw_bench` once during initial setup, writes the cache atomically,
     and updates the supervisor (`hardware_changed`).
3. **Hardware changes & deliberate `bench_version` bumps:**
   - On an already-set-up console whose cache is missing or has a mismatched
     fingerprint (e.g., SD card moved to another board, RAM stick or GPU
     changed, or an OTA intentionally bumped `bench_version`), show the same
     short check screen once before entering Home.
4. **Settings re-run:**
   - Expose **Settings → About → Re-run performance test** (and
     `couchmix-hw-check --rebench` on the CLI) so BYOH users can re-measure
     after changing cooling, BIOS TDP, or RAM configuration.
5. **Headless / simulator (`software_gpu == true`):**
   - Skip the interactive benchmark automatically and default to
     `gpu_tier = 1, cpu_tier = 1` (overridable via `--hardware-profile`) so CI
     and simulator runs never wait 10 s.

### Hardware-only fingerprint

Invalidate the cache **only** when actual hardware or benchmark definitions
change—**not** on kernel or Mesa point updates (which would otherwise force a
10 s screen on every console after every OS update). Note that Mesa's
`GL_RENDERER` on AMD RadeonSI embeds LLVM, DRM, and kernel versions, so never
fingerprint raw `GL_RENDERER` strings:

- `bench_version` (bumped intentionally only when workloads, thresholds, or a
  major driver overhaul genuinely shift device placement)
- `arch` (`arm64` | `amd64`)
- CPU model string + online core count
- `memory_total_mb` (rounded to nearest 64 MiB)
- GPU identity: resolved from the exact `drm_render_node` reported by
  `hw_bench` (`EGL_DRM_RENDER_NODE_FILE_EXT`, e.g. `/dev/dri/renderD130` on
  multi-node RK3588 boards where `renderD128`/`129` are display/NPU): PCI
  `(vendor, device)` IDs on PCI GPUs (already read in
  [system/couchmix_system/hardware.py](../system/couchmix_system/hardware.py)),
  or `device.json` board/family + DRM driver name + sysfs `modalias` on
  platform/SoC GPUs (covers both Device Tree boards like OPi 5B and UEFI/ACPI
  ARM boards like OPi 6 where `/proc/device-tree` does not exist)
- `software_gpu` flag

### Benchmark binary (`console/runner/hw_bench.c`)

Small standalone C helper compiled in [console/runner/Makefile](../console/runner/Makefile)
alongside `couchmix-wlproxy` and `libVkLayer_couchmix_vram.so`, using `dlopen`
for `libEGL.so.1` and `libGLESv2.so.2` (zero extra OS packages):

- **GPU workload — GLES 3.0 everywhere:**
  - Every console runs the **exact same offscreen GLES 3.0 shader and texture
    workload** (no dual GLES-vs-Vulkan equivalence problem; works on every
    supported GPU including boards without Vulkan 1.2).
  - Shader runs 8 in-shader material/lighting layers per pixel on a `512×512`
    ping-pong FBO (with `glInvalidateFramebuffer` on each bind so TBDR GPUs
    skip tile DRAM reloads). Each layer samples two `1024×1024` textures at a
    constant texel-per-pixel stride (`gl_FragCoord.xy`, independent of FBO
    size) plus PBR-ish ALU lighting—amortizing FBO-switch barriers without
    TBDR-vs-IMR blend-cache skew or opaque overdraw culling.
  - Verifies the bound GLES context is a hardware renderer (rejecting
    `llvmpipe`/`softpipe`/`swrast`).
  - Adaptive batching (~100 ms per `glFinish` sync on 500 ms passes, clamped
    to `pass_ms / 3` for short runs—avoids Linux DRM hangcheck/TDR timeouts
    while keeping 40-CU GPUs >90% busy): ~500 ms untimed warmup (compiles
    shaders and ramps `devfreq`/`amdgpu` clocks) + **5 × ~500 ms** timed
    passes, taking the **best** pass.
  - Emits `drm_render_node` via `EGL_DRM_RENDER_NODE_FILE_EXT` (falling back
    to `EGL_DRM_DEVICE_FILE_EXT`) so the hardware fingerprint binds to the exact
    DRM node that ran the GPU benchmark.
- **CPU workload — 1 thread and 4 threads:**
  - Games rarely scale past 4 threads (main loop + render/audio/physics
    workers), and capping at 4T keeps Pi 5 and ROCK 5C together where they
    belong while preventing high-core-count efficiency chips from outscoring
    faster-IPC cores.
  - Same compact game-loop mix (FP32 math, spatial math, branchy integer work)
    run on **1 thread** and on **min(4, cores) threads** via `pthreads`, each
    with ~400 ms warmup + 5 × ~400 ms timed passes (best pass kept).
  - Single-thread acts as a **floor** for `cpu_tier` (`cpu_tier = min(tier_1t,
    tier_4t)`) so an all-E-core CPU cannot sneak into a higher tier while
    choking single-threaded JS/emulators.
- **Stability & throttle guard:**
  - Reject and retry any workload whose pass spread exceeds the stability
    ceiling (`cv_pct > 8%`), whose CPU threads lose >10% of wall time to
    preemption (`CLOCK_THREAD_CPUTIME_ID / wall < 90%`), or where other
    processes burn >0.5 CPU cores system-wide (`/proc/stat` non-idle delta
    minus `CLOCK_PROCESS_CPUTIME_ID`, catching steady SMT/turbo contention).
    Prevents background load from poisoning a permanent cache entry.
  - Sample thermal/undervoltage throttle state before and after the run. If
    throttled during a first-boot or Settings run, notify the player (e.g.,
    check power supply/cooling) and avoid silently pinning a degraded result
    when a clean retry is possible.
- **Thresholds — geometric midpoint:**
  - Run `hw_bench` on all reference anchors and set every boundary at the
    **geometric midpoint** $\sqrt{a_k \cdot a_{k+1}}$ between adjacent anchor
    scores. With ~2.5–3× GPU gaps, the midpoint sits ~40% below each upper
    anchor, keeping reference boards comfortably inside their own tier even
    when warm or across minor driver updates.
  - Check the calibration table and recorded anchor readings into
    [hardware.py](../console/runner/hardware.py); keep raw scores private to
    the cache/diagnostics and never expose them in the game API.

---

## 3. Manifest schema & compatibility evaluation

With no external games relying on `hardware.tier`, take the clean schema break
now rather than supporting dual formats.

### Manifest format (`couchmix.json`)

Update [manifest.py](../console/runner/manifest.py) and
[couchmix.schema.json](../sites/developer.couchmix.gg/public/schemas/couchmix.schema.json):

```json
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

Field rules (every field inside `hardware` is optional; old `hardware.tier` is
rejected by validation):

- **`memory_mb`** *(int, `1..1048576`)* — Hard minimum game memory in MiB.
  Blocks install and launch when `memory_max_mb < memory_mb`.
- **`graphics`** *(non-empty `{api: "M.m"}`)* — Hard minimum graphics API
  alternatives (`gles`, `gl`, `vulkan`; unknown lowercase API names remain
  preserved in the any-of map for forward compatibility).
- **`gpu_tier`** *(object with `min` and/or `best`, integers `1..10`, requiring
  `best >= min` when both are set)* — Soft performance guidance for graphics.
- **`cpu_tier`** *(same shape as `gpu_tier`)* — Soft performance guidance for
  processor-heavy games (emulators, web JS, simulations). Most games will omit
  `cpu_tier` and set only `gpu_tier`.

How the three game archetypes map cleanly:
- **Fixed-minimum game:** Sets `min` only (e.g., `"gpu_tier": {"min": 3}`), or
  `min == best`.
- **Adaptive game:** Sets a range (e.g., `"gpu_tier": {"min": 1, "best": 3}`)
  showing it scales from GPU 1 up through GPU 3.
- **Unknown-minimum game:** Omits `hardware` (or omits both tier fields).

### Evaluation states (`hardware.evaluate(requirements, profile)`)

| `status` | Trigger | Action | Player-facing meaning |
| --- | --- | --- | --- |
| `incompatible` | Console `<512 MiB` total RAM, `memory_max_mb == 0`, missing required `graphics` API, or `memory_mb > memory_max_mb` | **Refuse** install & launch | Exact reason (`Needs Vulkan 1.2…` / `Needs 2,048 MiB…`) |
| `below_min` | Hard checks pass; `profile.gpu_tier < req.gpu_tier.min` and/or `profile.cpu_tier < req.cpu_tier.min` | **Warn** (never block) | Names the bottleneck: `"Needs a faster graphics chip — may run slowly on this console."`, `"Needs a faster processor — may run slowly on this console."`, or both |
| `below_best` | Hard checks pass, meets `min`, but below `gpu_tier.best` or `cpu_tier.best` | **Info note** | `"Runs with reduced settings on this console; best with a faster graphics chip/processor."` |
| `compatible` | Hard checks pass and console meets all declared tier targets (including games that declare only `memory_mb` / `graphics` without performance tiers) | **OK** | Compatible (no warning) |
| `unknown` | `hardware` omitted entirely (or empty `{}`) and hard checks pass | **Info fact** | `"Hardware requirements not specified."` |

- **Probe failure (`profile.graphics is None`):** Preserve today's fail-open
  behavior for graphics checks while still enforcing memory checks.

---

## 4. Pre-download compatibility in catalogs, store & launcher

Close the current disconnect where `hardware_compat` is read by
[library_ui.py:256](../launcher/couchmix_launcher/library_ui.py#L256) and
[GamePage.qml:207](../launcher/qml/GamePage.qml#L207) but never populated.

### Catalogs & SQLite persistence

- **GitHub catalog** ([catalog.py](../console/library/catalog.py),
  [dev/catalog/publish.py](../dev/catalog/publish.py)):
  - Add `"hardware"` to the allowlist in `catalog.metadata()` and validate it
    with `manifest.parse_hardware()` in `_game()` (matching
    [itch_catalog.py:40](../console/library/itch_catalog.py#L40)).
- **Itch catalog** ([itch_catalog.py](../console/library/itch_catalog.py),
  [itch_package.py](../console/library/itch_package.py)):
  - Automatically adopts `gpu_tier` / `cpu_tier` via `manifest.parse_hardware()`.
- **Installed games store** ([store.py](../console/library/store.py),
  [registry.py](../console/library/registry.py)):
  - Add a nullable `hardware TEXT` JSON column to `games` (populated by
    `directory_record()` uniformly for GitHub, dev, and itch installs).
  - Include `hardware` in live `store.preview()` replies for unlisted GitHub
    repos not in the curated catalog.

### Supervisor & Launcher UI

- **Supervisor evaluation:** Attach
  `hardware_compat = hardware.evaluate(rec.get("hardware"), self.hardware_profile)`
  to game records returned by `library`, `game`, `github_search`, and itch
  search/page commands. Re-evaluate when `hardware_changed` fires (e.g., after
  a Settings re-run).
- **Pre-download UX:**
  - `incompatible`: Display the exact memory/graphics reason on `GamePage` and
    disable **Install** (and mark already-installed games `unplayable` with the
    `Can't run` tile badge if hardware changed, e.g., moving an SD card to a
    lower-RAM board).
  - `below_min`: Show the bottleneck-specific warning in `hardwareNote` before
    install and before play while keeping **Install** and **Play** available.
  - `below_best`: Show a calm scaling note in `hardwareNote`.
  - `unknown`: Show `Requirements: Not specified` in the GamePage facts list
    instead of silently implying verified compatibility.
- **Defense in depth:** Keep `hardware.evaluate()` at launch time in
  [couchmix_supervisor.py:1153](../console/supervisor/couchmix_supervisor.py#L1153)
  so a modified or dev-pushed `couchmix.json` still refuses impossible hardware.

---

## 5. Runtime contract for adaptive games (native & web)

Follow the same pattern established for `multi_profile`
([jail.py:372](../console/runner/jail.py#L372),
[preload.cjs:113](../console/web-runtime/preload.cjs#L113)).

### File & Web API

- **Native games:** Stage an immutable JSON file before launch and bind it
  read-only at `/run/couchmix/hardware.json`, exposing
  `COUCHMIX_HARDWARE_FILE=/run/couchmix/hardware.json`.
- **Web games:** Read the same snapshot in
  [console/web-runtime/main.cjs](../console/web-runtime/main.cjs) and expose it
  as a deeply frozen `window.couchmix.hardware` object in
  [preload.cjs](../console/web-runtime/preload.cjs) for **all** web games (not
  only `multi_profile` games; when `multi_profile` is false, `window.couchmix`
  still exists with `version` and `hardware`).

### Snapshot schema (`/run/couchmix/hardware.json`)

```json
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

Field contracts:

- `gpu_tier`, `cpu_tier`: Non-null positive integers on their respective
  independent ladders.
- `form_factor`: `"handheld"` when launching onto an internal handheld panel
  (`DSI-`/`eDP-`/`LVDS-` with `profile["form_factor"] == "handheld"`), `"tv"`
  otherwise (including a docked handheld outputting to HDMI/DP).
- `mode`: `"default"` or `"performance"`.
  - **Explicit contract for `"performance"`:** When `mode == "performance"`, the
    platform has *already* applied its resolution cap (when active). Adaptive
    games should reduce **non-resolution** GPU/CPU costs (shadows, LOD,
    post-FX, particles) and should **not** double-downscale resolution on top
    of the capped window size Wayland already handed them.

### Environment variables

Keep flat env vars for shell wrappers (`start.sh`) and minimal native games:

| Variable | Value |
| --- | --- |
| `COUCHMIX_HARDWARE_FILE` | `/run/couchmix/hardware.json` |
| `COUCHMIX_GPU_TIER` | GPU integer tier (e.g., `"3"`) |
| `COUCHMIX_CPU_TIER` | CPU integer tier (e.g., `"2"`) |
| `COUCHMIX_HARDWARE_MODE` | `"default"` or `"performance"` |
| `COUCHMIX_PREFERRED_GRAPHICS` | `"gles"` or `"vulkan"` |
| `COUCHMIX_MEMORY_MAX` | Game cgroup memory limit in bytes |
| `COUCHMIX_VRAM_BUDGET` | Clamped Vulkan heap budget in bytes, when enabled |

*(Remove `COUCHMIX_HARDWARE_TIER` as part of the clean v1 break.)*

### Guidance for adaptive games

Document clearly in [hardware.md](../sites/developer.couchmix.gg/src/content/docs/reference/hardware.md):
- Use `hardware.json` for **startup choices** that are expensive to swap
  mid-frame: initial visual preset (`gpu_tier`), simulation/AI density
  (`cpu_tier`), texture mip caps (`memory.vram_budget_mb`), UI font scale
  (`form_factor`), and dialing back non-resolution costs when
  `mode == "performance"`.
- Use **closed-loop frame timing** (dynamic resolution scaling, adaptive LOD)
  to handle scene spikes and sustained thermal throttling at runtime.

---

## 6. Frame-histogram collection & platform resolution cap

These two mechanisms in [wlproxy.c](../console/runner/wlproxy.c) serve every
game—especially fill-bound and unknown-minimum itch/GitHub builds that never
read `hardware.json`.

### Step A (ship early, no UI): Frame-interval histogram recorder

Instead of guessing slow-game thresholds on paper, ship a small, headless
recorder in [wlproxy.c:596](../console/runner/wlproxy.c#L596) early (alongside
Phase 2) and collect real traces across Pi 5, ROCK 5C, Orange Pi 6, Odin 2
Portal, and UM780L first:

- On each mapped toplevel `wl_surface.commit` where a new buffer was attached
  (`o->attached && o->toplevel`, excluding `frozen` pause periods), compute
  `dt_ms` since the previous attached commit.
- **Dev calibration first (preserve ordering):** A plain interval histogram
  cannot distinguish half-60 / half-30 gameplay (e.g., 30 fps cutscene + 60 fps
  gameplay) from frame-by-frame 16/33 ms judder. During board calibration, log
  compact raw commit-interval sequences into `results/runs/` on test consoles
  so ordering is preserved.
- **Production summary (O(1) space, ordering-aware):** Bucket `dt_ms` into a
  compact fixed histogram (`<9 ms`, `9–13`, `13–18`, `18–22`, `22–28`, `28–36`,
  `36–50`, `50–80`, `80–200`, `>200 ms` idle/loading) **plus** a compact
  consecutive-delta (`|dt[i] - dt[i-1]|`) jitter histogram, alongside total
  active frames, total active seconds, and the output's refresh rate (`hz`).
- Emit the compact summary JSON on game exit via `wlproxy`'s notify channel
  and persist it per `(game_id, release_id, performance_mode)` in a
  `game_performance` table in [store.py](../console/library/store.py) (and run
  diagnostics).
- Once real multi-board traces are collected across 30 fps games, 60 fps games,
  120 Hz handheld sessions, dirty-repaint games, and genuinely struggling 3D
  games, calibrate the slow-session classifier from real data—not guessed
  numbers. That same data also validates the GPU/CPU tier boundaries.

### Step B (spike first): `wp_viewporter` 720p resolution cap & Performance mode

Why `--hide-scale` alone cannot do 1080p → 720p: today's 4K → 1080p trick
([wlproxy.c:411-447](../console/runner/wlproxy.c#L411-L447),
[display.py:21-31](../system/couchmix_system/display.py#L21-L31)) works only
because `labwc` already puts a 4K output at integer `--scale 2`. Capping a
**1080p** TV or handheld panel to **720p** (2.25× fewer pixels) without
blurring overlays via fractional output scale or causing HDMI modeset flashes
requires per-surface scaling:

- **Per-game setting:** Store `performance_mode` in `game_settings`
  ([store.py](../console/library/store.py), alongside `internet`), exposed as
  **Performance mode: Off / On** on `GamePage.qml` and via supervisor command
  `set_performance_mode`.
- **`wlproxy --cap-height 720` mechanism:**
  1. Intercept `wl_output.mode` and `xdg_toplevel.configure` to present a
     capped logical size (e.g., `1280×720` on 16:9, preserving aspect ratio on
     non-16:9 screens) when the display is >720p.
  2. Bind `wp_viewporter` upstream and attach a `wp_viewport` to the game's
     toplevel `wl_surface` with `set_destination(real_logical_w,
     real_logical_h)` so `labwc` upscales only the game surface while Home
     menus, toasts, and controller HUDs stay native-sharp with zero modeset.
  3. **Client `wp_viewporter` coexistence:** Because Wayland forbids two
     `wp_viewport` objects on one surface (relevant for Electron/Chromium and
     SDL3), `wlproxy` must hide `wp_viewporter` from the client registry (or
     proxy client viewport calls onto its own viewport) when `--cap-height` is
     active.
  4. **Input coordinate rescaling (`wl_pointer` and `wl_touch`):** When
     `wp_viewport.set_destination(real_w, real_h)` is active, Wayland delivers
     pointer and touch events in *destination* space (`1920×1080`), while the
     game believes its surface is `1280×720`. `wlproxy` must track `wl_touch`
     (in addition to `wl_pointer`) and rescale surface-local `wl_fixed_t`
     coordinates by `cap_w / real_w` and `cap_h / real_h`—essential for Odin 2
     Portal's touchscreen and web pointer input.
  5. **Graceful fallback:** If a client ignores `configure` and submits a full
     1080p buffer anyway, keep `set_destination` matching the output so nothing
     clips or distorts.
- **Spike exit gate:** Verify `--cap-height 720` (rendering, overlay sharpness,
  and touch/pointer hit-testing) against SDL2 (`probe`), SDL3 (`time-trial`),
  Godot 4 (Vulkan + GLES), and Electron (`time-trial-web`) before wiring the
  launcher toggle and calibrated slow-session nudge (*"This game ran slowly
  last time. Try Performance mode."*).

---

## 7. Developer kit tooling

Make accurate `hardware` declarations easy without creating false warnings:

- **Post-playtest summary (`couchmix dev` / `couchmix run`):**
  - When a `dev:` playtest exits cleanly after ≥10 s, print observed peak
    memory (cgroup + DRM fdinfo, rounded up with headroom to the next 64 MiB),
    active graphics API, and the paired console's `gpu_tier` / `cpu_tier`.
  - Suggest `memory_mb` and `graphics` directly, and remind the developer to
    set `gpu_tier.min` / `cpu_tier.min` to the **slowest** console they have
    actually tested (or omit tiers if untested on weaker hardware) so a 2D game
    built on a UM780L doesn't accidentally warn Pi 5 players.
- **Dev override flags:**
  - Add `--gpu-tier <N>`, `--cpu-tier <N>`, and `--memory-max <size>` to
    `couchmix run` / `couchmix dev` (plumbed to `dev:` launches only).
  - Overrides `MemoryMax`, `COUCHMIX_VRAM_BUDGET`, and advertised tiers in
    `hardware.json` + env vars so devs can test lower-tier presets and tighter
    RAM budgets on a fast box (while noting that GPU frame times still reflect
    the physical console).
- **`couchmix check`:** Validate `gpu_tier` / `cpu_tier` and reject deprecated
  `hardware.tier` with a clear migration message.

---

## 8. Implementation phases & acceptance criteria

Measure the real boards first (Phase 0) so the ladder anchors and rung counts
rest on measured data rather than paper TFLOPS. Then land the schema break
*before* wiring catalogs and UI so nothing gets built twice, and ship the
headless frame recorder early to gather real pacing data.

### Phase 0 — `hw_bench` spike & real-board calibration *(4 consoles calibrated; Pi 5 Tier 1→2 threshold provisional)*

- Implemented standalone [hw_bench.c](../console/runner/hw_bench.c) (GLES 3.0
  GPU pass + SMT-aware pinned CPU 1T/4T passes, adaptive ~100 ms batching,
  warmup + best-of-5 timed passes, hardware-renderer verification,
  `drm_render_node` reporting, stability + system-load gating, JSON output)
  and wired it into [console/runner/Makefile](../console/runner/Makefile) and
  [test_hw_bench.py](../console/runner/tests/test_hw_bench.py).
- Calibrated on four live Couchmix consoles (**Mesa `26.1.6-1~bpo13+1`**,
  `--strict`, two back-to-back runs each, ~8.2–8.7 s, all `stable: true` on
  attempt 1; re-run anchors whenever an OS image bumps Mesa across a major
  compiler/driver change):

| Board | `drm_render_node` | GPU 512 (`best_mpix_s`, CV) | CPU 1T (`best`, CV, pinned) | CPU 4T (`best`, CV, pinned) | Anchor rung |
| --- | --- | --- | --- | --- | --- |
| **Orange Pi 5B** (`rk3588`) | `/dev/dri/renderD130` | **682.5** (0.36–0.43%) | **1,836** (0.03–0.04%, `[4..7]`) | **7,334** (0.03%, `[4..7]`) | GPU 2 · CPU 1 |
| **AYN Odin 2 Portal** (`sm8550`, Adreno 740 / FD740) | `/dev/dri/renderD128` | **1,374** (0.44–0.92%; `1024`: 1,407) | **4,736** (1.5–2.2%, `[7]`) | **13,843** (0.03–0.15%, `[7,3,4,5]`) | GPU 3 · CPU 2 |
| **Orange Pi 6** (`sky1`) | `/dev/dri/renderD128` | **1,717** (2.1–2.5%) | **3,257** (0.07–0.08%, `[0,1]`) | **12,782** (0.12–0.16%, `[0,1,10,11]`) | GPU 3 · CPU 2 |
| **UM780L Slim** (`x86_64`, 780M) | `/dev/dri/renderD128` | **8,312** (0.06–0.70%) | **5,057** (0.90–0.98%) | **19,925** (1.4–2.0%, `[0..3]`) | GPU 4 · CPU 3 |
| *Host Strix Halo (8060S, Mesa 25.0 + ACO, ~66 W PPT)* | `/dev/dri/renderD128` | *15,745 (0.21%)* | *6,442 (0.04%)* | *25,765 (1.8%)* | *ref only* |

- **Provisional** geometric-midpoint thresholds (Mesa `26.1.6-1~bpo13+1`;
  finalize after Pi 5 calibration and one real 3D game check across OPi 5B /
  OPi 6 / UM780L):
  - **GPU:** `1 → 2`: **400 Mpix/s** *(provisional placeholder pending real Pi
    5 run)*; `2 → 3`: **1,082 Mpix/s** (2.52× gap); `3 → 4`: **3,778 Mpix/s**
    (4.84× gap); `4 → 5` deferred until a real discrete-GPU / full-TDP Strix
    Halo Couchmix console is anchored.
  - **CPU (1T floor + 4T):** `1 → 2`: **2,445 / 9,682** (~1.75× gap);
    `2 → 3`: **4,059 / 15,959** (~1.55× gap).

**Acceptance tests:**
- Runs cleanly on every target board (no DRM hangcheck timeouts, rejects
  software renderers unless `--allow-software` is explicitly passed) and
  finishes in ~8–10 s.
- Repeat runs on the same idle board agree within ±5%.
- Measured ratios cleanly separate the chosen anchors so every reference board
  sits comfortably away from the geometric-midpoint thresholds.

### Phase 1 — Schema break (`tier` → `gpu_tier` / `cpu_tier`), caching & first-boot step *(implemented)*

- Replace `tier` with `gpu_tier` / `cpu_tier` across
  [manifest.py](../console/runner/manifest.py),
  [hardware.py](../console/runner/hardware.py),
  [couchmix.schema.json](../sites/developer.couchmix.gg/public/schemas/couchmix.schema.json),
  [couchmix_supervisor.py](../console/supervisor/couchmix_supervisor.py), and
  tests.
- Wire `hw_bench` into `hardware.py` with the calibrated geometric-midpoint
  thresholds, hardware-only fingerprint cache
  (`~/couchmix/meta/hardware-bench.json`, PCI IDs / board+DRM driver—no raw
  `GL_RENDERER`), throttle guard, and `couchmix-hw-check --rebench`.
- Add the dedicated first-boot benchmark step in
  [netsetup.py](../launcher/couchmix_launcher/netsetup.py) (plus one-time
  pre-Home re-check on fingerprint mismatch and **Settings → About → Re-run
  performance test**).
- Update [devices.toml](../sites/couchmix.gg/devices.toml) to align with the
  calibrated tiers.

**Acceptance tests:**
- Fresh console runs the benchmark step during first-boot setup, persists the
  cache, and arrives at Home with non-null `gpu_tier` and `cpu_tier`.
- Subsequent boots hit the cache with 0 ms benchmark time; simulated OS/Mesa
  version change does *not* invalidate the cache, while changing `MemTotal`,
  CPU, GPU, or `bench_version` triggers the one-time check screen before Home.
- Simulator (`software_gpu == true`) skips the step automatically with
  `gpu_tier = 1, cpu_tier = 1`.
- Reference boards classify into GPU `1, 2, 3, 4` and CPU `1, 1, 2, 3`
  respectively; an all-E-core mock with high 4T but low 1T stays capped by its
  1T floor.
- Settings re-run updates cached tiers and broadcasts `hardware_changed`.

### Phase 2 — Pre-download compatibility & headless frame-histogram recorder *(implemented & verified on OPi 6 / Odin 2 Portal)*

- Carry `hardware` in GitHub catalog snapshots (`catalog.py`,
  `dev/catalog/publish.py`) and persist `hardware` uniformly on installed
  records in `store.py`.
- Evaluate `hardware.evaluate()` in the supervisor on `library`, `game`,
  `github_search`, and itch search/page replies; wire `hardware_compat` into
  `library_ui.py`, `console.py`, and `GamePage.qml`.
- Add the commit-interval histogram recorder in `wlproxy.c` and store per-run
  histograms in `store.py` (`game_performance`) with no player-facing UI yet.

**Acceptance tests:**
- Discover and `GamePage` show `incompatible` (Install disabled + exact reason)
  *before* downloading when `memory_mb` or `graphics` fails.
- `below_min` warns with the specific bottleneck (*graphics chip* vs.
  *processor*) while keeping Install and Play available; `below_best` shows a
  calm scaling note; omitted `hardware` shows `Requirements: Not specified`.
- Launch-time evaluation still refuses an incompatible `dev:` or modified
  installed game.
- Running `probe`, `time-trial`, and `time-trial-web` records valid commit
  interval histograms excluding paused (`frozen`) intervals.

### Phase 3 — Runtime `hardware.json` & `window.couchmix.hardware` *(implemented, `web-runtime-v2` published & verified on OPi 6 / Odin 2 Portal)*

- Mount `/run/couchmix/hardware.json` in `jail.py`, set `COUCHMIX_GPU_TIER`,
  `COUCHMIX_CPU_TIER`, `COUCHMIX_HARDWARE_MODE`, and `COUCHMIX_HARDWARE_FILE`
  (removing `COUCHMIX_HARDWARE_TIER`), and expose frozen
  `window.couchmix.hardware` in `console/web-runtime/preload.cjs` for all web
  games.
- Resolve `form_factor` from board profile + active output (docked handheld →
  `"tv"`, internal panel → `"handheld"`).

**Acceptance tests:**
- Native probe cart reads `COUCHMIX_HARDWARE_FILE` and env vars inside the
  sandbox; file is read-only and contains no raw benchmark numbers or
  `memory.unified`.
- Both single-profile and `multi_profile` web games read frozen
  `window.couchmix.hardware`; attempting to mutate it fails in strict mode.
- Docked Odin 2 Portal reports `"form_factor": "tv"`; undocked reports
  `"handheld"`.

### Phase 4 — Spike & ship `wp_viewporter` resolution cap, Performance mode & calibrated slow-game prompt *(implemented & verified across SDL2, SDL3, Electron, Godot 4 Vulkan + GLES3 on OPi 6 & Odin 2 Portal)*

- **Spike first:** Prototype `--cap-height 720` in `wlproxy.c` (including
  `wp_viewporter` coexistence and `wl_pointer` + `wl_touch` coordinate
  rescaling) and verify against SDL2, SDL3, Godot 4, and Electron.
- Add per-game `performance_mode` in `store.py`, supervisor socket API, and
  `GamePage.qml`.
- Calibrate the slow-session classifier from Phase 2's recorded multi-board
  histograms and wire the calm Performance mode suggestion on `GamePage.qml`.

**Acceptance tests:**
- Enabling Performance mode on a 1080p or 4K display delivers a 720p logical
  window upscaled cleanly to fullscreen while keeping launcher/HUD overlays
  native, sets `"mode": "performance"` in `hardware.json`, and maps pointer and
  touch hits accurately across the whole screen (including Odin 2 Portal touch).
- Locked 30 fps games, 60 fps games on 120 Hz panels, and dirty-repaint card
  games are never flagged as slow.
- Genuinely stuttering sessions (verified against recorded board traces)
  surface the Performance mode suggestion on `GamePage`.

### Phase 5 — Developer tooling & docs *(implemented & verified on OPi 6)*

- Add post-playtest summary (`memory_mb` + `graphics` suggestion and paired
  console tiers with slowest-tested reminder) to `couchmix dev` /
  `couchmix run`.
- Add `--gpu-tier`, `--cpu-tier`, and `--memory-max` overrides for `dev:` runs.
- Update developer docs
  ([hardware.md](../sites/developer.couchmix.gg/src/content/docs/reference/hardware.md),
  [manifest.md](../sites/developer.couchmix.gg/src/content/docs/reference/manifest.md),
  [discovery.md](../sites/developer.couchmix.gg/src/content/docs/publish/discovery.md))
  and schema tests ([check_schemas.py](../dev/tests/check_schemas.py)).

**Acceptance tests:**
- `couchmix run --wait` (and `couchmix dev` on clean ≥10 s exits) prints
  observed peak memory + paired console `gpu_tier` / `cpu_tier` and a valid
  suggested `hardware` snippet accepted by `couchmix check`.
- `couchmix run --gpu-tier 1 --cpu-tier 1 --memory-max 1024M` delivers those
  tiers and a 1024 MiB cgroup limit to the game without mutating the console's
  persisted hardware profile.
