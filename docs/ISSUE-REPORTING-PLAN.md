# Console issue reporting for Couchmix

Implementation brief · v1 (+ Phase 4 crash frames follow-up)

## Outcome

Make reporting a console snag effortless for players while capturing rich,
sanitized diagnostics — with **zero custom backend servers** to build or
operate.

- **On a crash, service crash-loop reboot, or A/B update rollback:** One button
  press (**Ⓨ Send report**) uploads a sanitized diagnostic snapshot to Sentry
  and displays an optional QR code to add notes or a photo from a phone.
- **Manual reporting (Home → Options or Settings → About):** Uploads the
  current 2-minute telemetry window immediately and displays the follow-up QR
  code — no TV typing or category picker.
- **Zero false positives on unplugs:** Boot-time prompts trigger **only** on
  positive evidence of a real fault (`reboot.log` crash-loop reboot or A/B
  update rollback in V1), never on a pulled power cord.
- **Privacy by allowlist:** Reports contain only explicitly approved fields.
  Sentry IP storage and `user.geo` location lookup are both stripped
  server-side, phone photos have EXIF/GPS metadata stripped client-side, and a
  plain-English `couchmix.gg/privacy/` page discloses everything clearly.
- **Parental controls:** Under restrictions, players can still press **Send
  report** on crashes and boot faults (anonymous telemetry only), while the
  QR/phone link and manual reporting entries stay hidden.

---

## Architecture overview

```mermaid
flowchart LR
    subgraph Console["Couchmix Console"]
        SUP["couchmix-supervisor"]
        SYS["couchmix-system"]
        LOGS["~/couchmix/results/*.jsonl + runs/* + reboot.log"]
        REP["couchmix-reporter.service (Python stdlib)"]
        UI["couchmix-launcher (QML + ReportDialog)"]

        SUP -- "Unix socket (terminated, state)" --> REP
        SYS -- "Unix socket (info, network, rollback)" --> REP
        LOGS -- "Tail + snapshot" --> REP
        UI <-- "Unix socket (couchmix-reporter.sock)" --> REP
    end

    subgraph Phone["Player's Phone (Optional)"]
        WEB["https://couchmix.gg/report/#id=<event_id> (Static GitHub Pages)"]
    end

    subgraph Sentry["Sentry (org: couchmix, project: couchmix-console)"]
        CKEY["console key (60/min, no Origin)"]
        WKEY["web-report key (30/min, project Allowed Domains: couchmix.gg)"]
        ISSUE["Linked Telemetry Event + Attachments + User Feedback"]
        GH["GitHub Issues (couchmix/couchmix, 1-click promote)"]

        CKEY --> ISSUE
        WKEY --> ISSUE
        ISSUE -. "Promote real bugs" .-> GH
    end

    REP -- "HTTPS POST Envelope (gzip + attachments)" --> CKEY
    UI -. "QR Code (#id=<event_id>, hidden when restricted)" .-> WEB
    WEB -- "HTTPS POST Feedback Envelope (+ EXIF-stripped photo)" --> WKEY
```

### Why a dedicated `couchmix-reporter.service`?

- **Survives supervisor & launcher crashes:** If `couchmix-supervisor` or
  `couchmix-launcher` dies or restarts, the reporter keeps its rolling
  telemetry buffer alive, records the restart, and continues draining the
  offline retry queue.
- **Zero lock contention:** 1 Hz metric polling and HTTPS uploads never block
  the supervisor's game-control lock or `couchmix-system`'s display/volume loop.
- **Zero new runtime dependencies:** Built purely on Python 3.11+ stdlib
  (`urllib.request`, `gzip`, `json`, `uuid`, `socket`) — no `sentry-sdk` needed
  in the OS image.
- **No root helper in V1:** Keeping V1 100% userland avoids polkit rules,
  free-form journal regex redaction, and an OS image-rebuild dependency.

---

## Phase 0 — Sentry spike (completed & verified)

Executed live against org `couchmix` / project `couchmix-console`:

- **Online order (`event` → 5 s → `feedback` + photo):** Linked bidirectionally
  (`userReportCount: 1` on error issue, `has_linked_error: true` on feedback
  issue, `metrics.json` attached to error event, `photo.jpg` attached to
  feedback event).
- **Offline order (`feedback` + photo → 12 s → delayed `event`):** Also linked
  bidirectionally (`userReportCount: 1` on error issue, `has_linked_error: true`
  on feedback issue, `timeline.jsonl` attached to error event, `photo.jpg`
  attached to feedback event). *(Empirically verified at 12 s; offline queue
  TTL is capped at 72 hours.)*
- **Allowed Domains + per-key rate limits (both supported on current plan):**
  - `allowedDomains: ["couchmix.gg"]` is **project-level** (not per-key).
    Verified live: console requests without `Origin` are **accepted**, browser
    requests with `Origin: https://couchmix.gg` are **accepted**, and requests
    with `Origin: https://evil.example` are **dropped** (`outcome: invalid`,
    `reason: cors` for both feedback and attachments).
  - Per-key rate limits are active: `console` (`60 / 60s`) and `web-report`
    (`30 / 60s`).
- **IP + geo scrubbing verified:** `scrubIPAddresses: true` removes
  `user.ip_address`, **but Sentry still derives `user.geo` (city/region/country)
  unless scrubbed explicitly**. Added project `relayPiiConfig` rule
  `{"applications":{"$user.geo.**":["@anything:remove"]}}` and verified live
  that `user.ip_address` is `null` and `user.geo` is `{}`.
- **Searchable tags verified:** `report_ref:<CM-XXXX>` resolves both error
  issues and (`issue.category:feedback`) linked feedback issues;
  `issue.category:feedback github:<handle>` resolves feedback by GitHub handle.

---

## 1. Configuration & CI injection (`console/reporter/config.py`)

Follows the shared-config pattern of
[itch_config.py](../console/supervisor/itch_config.py), **kept empty in git** so
dev boards, sim runs, unit tests, and repository forks never accidentally send
events into production Sentry:

```python
CONSOLE_DSN = ""  # Injected during official image builds; empty disables reporting
WEB_DSN = ""      # Injected during official website builds; empty disables /report/
REPORT_URL = "https://couchmix.gg/report/"
```

- **Build-time injection (gated to `github.repository == 'couchmix/couchmix'`):**
  - [.github/workflows/images.yml](../.github/workflows/images.yml) populates
    `CONSOLE_DSN` from repository variable `vars.COUCHMIX_SENTRY_CONSOLE_DSN`.
  - [.github/workflows/pages.yml](../.github/workflows/pages.yml) passes
    `vars.COUCHMIX_SENTRY_WEB_DSN` to
    [sites/couchmix.gg/build.py](../sites/couchmix.gg/build.py) to generate
    `dist/report/config.js` (and triggers on `console/reporter/config.py`
    alongside `itch_config.py`).
- **Local dev & test safety:**
  - `couchmix-reporter` supports an explicit opt-in env override
    (`COUCHMIX_REPORT_DSN`) for manual testing on a dev console; unit tests and
    `sim` runs never touch the network.
  - Because `localhost` is not in Sentry's `allowedDomains`, automated tests
    for `/report/` run against a local stub endpoint (same offline pattern as
    [sites/couchmix.gg/pairing-tests/](../sites/couchmix.gg/pairing-tests/)).
- [image/check/check_rootfs.py](../image/check/check_rootfs.py) validates syntax
  of `CONSOLE_DSN`, `WEB_DSN`, and `REPORT_URL` just like `itch_config.py`.
- **GitHub integration:** Connect `couchmix/couchmix` in Sentry for 1-click
  promotion of triaged issues (mentioning `@username` from the `github` tag when
  present so GitHub handles follow-up and close notifications automatically).

---

## 2. Flight recorder & telemetry (`console/reporter/`)

### Module layout

| File | Responsibility |
|---|---|
| `console/reporter/config.py` | Public `CONSOLE_DSN`, `WEB_DSN`, `REPORT_URL` (empty in git; populated in release/Pages builds). |
| `console/reporter/recorder.py` | 1 Hz rolling 120-second **in-memory** ring buffer (no periodic flash writes or `fsync` stalls; written to disk only when a report is triggered). |
| `console/reporter/boot_check.py` | Positive-evidence-only previous-boot fault detector (`reboot.log` + A/B update rollback; passive-only `watchdog*/bootstatus` telemetry). |
| `console/reporter/bundle.py` | Strict allowlist sanitizer + incident assembler across all 5 service JSONL logs, `results/runs/*`, system info, and rolling metrics. |
| `console/reporter/sentry.py` | Zero-dependency Sentry Envelope serializer (gzipped event JSON + bounded attachments) and persistent offline retry queue (`~/couchmix/results/reporter/queue/`). |
| `console/reporter/service.py` | Daemon listening on `/run/user/%U/couchmix-reporter.sock` (JSONL protocol matching [sockets.py](../launcher/couchmix_launcher/sockets.py)), subscribing to `couchmix-supervisor` and `couchmix-system`. |
| `console/reporter/__main__.py` | CLI entrypoint (`python3 -m reporter --results ~/couchmix/results`). |

### What gets collected (allowlist only)

| Category | Source | Included fields |
|---|---|---|
| **Hardware & OS** | `couchmix-system` `info` ([info.py](../system/couchmix_system/info.py)), `/proc/meminfo`, `statvfs`, `/sys/class/watchdog/*/bootstatus` (passive) | Board model, CPU/arch, GPU driver, RAM total/avail, free disk on `/data`, OS/kernel/labwc/runner/launcher/console/system revisions, active A/B slot, update channel, hardware warnings, raw watchdog `bootstatus` (passive field only). |
| **Rolling metrics (2 min @ 1 Hz)** | `recorder.py` (RAM-only ring) | CPU %, RAM used/available, PSI pressure averages (`/proc/pressure/*`), die temperature curve, thermal/undervoltage throttle flags (`now` and `since_boot`), uptime. |
| **Game & failure evidence** | `couchmix-supervisor` `terminated` event + `~/couchmix/results/runs/*` | Game ID, version/channel, runtime (native/web), launch ID, exit reason, signal/rc, `ran_s`, `memory_peak`, `tasks_peak`, `tasks_refused`, `consecutive_failures`, allowlist-sanitized `detail` (plus raw crash offsets / faulting `.so` basename once Phase 4 lands). |
| **Display & audio** | `couchmix-system` `system` event | Output connector type, active resolution/refresh rate, audio sink kind, volume/mute state, screen power state. |
| **Controllers & Bluetooth** | Sanitized `bt-events.jsonl` + `input.jsonl` | Controller count, vendor/product/model, transport (BT/USB), disconnect/reconnect/silent-pad events, RSSI. |
| **Network (sanitized)** | `couchmix-system` `system` event | Connection type (Wi-Fi/Ethernet/offline), signal dBm, connectivity/download error codes. |
| **Unified 2-minute timeline** | `events.jsonl`, `launcher.jsonl`, `system.jsonl`, `input.jsonl`, `bt-events.jsonl` (all share `CLOCK_MONOTONIC`) | Merged, strictly allowlisted event names and safe fields for the last 120 seconds (top ~100 as Sentry breadcrumbs; full sanitized window attached as `timeline.jsonl`). |

### Strict privacy exclusions (never collected)

- **No hardware/user tracking ID:** Never send `/data/system/console-id`,
  machine-id, or `user.id`. Sentry IP storage and `user.geo` lookup are both
  disabled server-side.
- **No network identifiers:** Strip Wi-Fi SSIDs, BSSIDs, MAC addresses (Wi-Fi &
  Bluetooth), IPv4/IPv6 addresses, mDNS hostnames, and router info.
- **No personal/account data:** Exclude profile names, parent PIN state/inputs,
  itch.io accounts/tokens, local dev SSH keys/paired hostnames, save files, raw
  button presses, screenshots, core dumps, and arbitrary game `stdout`/`stderr`.
- **Sanitize `terminated.detail`:** Never pass arbitrary free-text `detail`
  verbatim; emit only matched known reason tokens or bounded scrubbed strings
  (paths/IPs/MACs removed).
- **Attachment budget:** Hard cap of **≤ 200 KB uncompressed** per console
  report across `metrics.json`, `timeline.jsonl`, and `failure.json` (fits
  comfortably inside Sentry's 1 GB/month attachment allowance alongside phone
  photos).

---

## 3. Previous-boot fault detection (V1 — userland only, zero unplug false positives)

On startup, `boot_check.py` checks **only positive fault signals**:

| Signal | Detection | Deduplication |
|---|---|---|
| **1. Service crash-loop reboot** | Parse `~/couchmix/results/reboot.log` written by [couchmix-reboot@.service](../console/setup/systemd/couchmix-reboot@.service). Match **only** lines containing `rebooting:` (ignore `not rebooting:` and `would reboot:`). | Track last-seen byte offset + line hash in `~/couchmix/results/reporter/seen-state.json` (since lines carry no boot ID). |
| **2. Failed A/B update rollback** | Unseen `update.rollback` record from `couchmix-system` ([updates.py:46-50](../launcher/couchmix_launcher/updates.py)). | Keyed by `failed_version` + rollback timestamp. |

- **Deferred post-V1 (requires per-board hardware verification):**
  - Promoting `/sys/class/watchdog/*/bootstatus` (`WDIOF_CARDRESET`) from
    passive telemetry to a boot prompt once cold-unplug vs watchdog-reset is
    verified on Pi 5, ROCK 5C, Orange Pi 5B, Odin 2 Portal, and x86-64.
  - Enabling `pstore`/`ramoops` + a read-only kernel-panic helper if hard
    kernel panics appear in field reports.

---

## 4. Offline queue & Sentry Envelope wire protocol

1. Immediately on trigger, `couchmix-reporter` generates `event_id = uuid.uuid4().hex`
   (32 lowercase hex chars) and a short searchable reference
   `report_ref = "CM-" + <4-char-base32-prefix>`, returning `{event_id, ref, qr_url}`
   to the launcher without blocking on the network.
2. `sentry.py` writes the gzipped Envelope atomically into
   `~/couchmix/results/reporter/queue/<event_id>.env.gz` (bounded queue: max 10
   reports / 3 MB, oldest dropped first, **auto-expire after 72 hours**).
3. Background sender thread POSTs to `https://{host}/api/{project_id}/envelope/`
   with `Content-Type: application/x-sentry-envelope`, `Content-Encoding: gzip`,
   and `X-Sentry-Auth`.
4. Retries with exponential backoff (5 s → 30 s → 2 m → 10 m) and wakes
   immediately when `couchmix-system` reports connectivity restored.
5. **Sentry metadata & grouping:**
   - `release`: `couchmix@<version>`
   - `environment`: `stable` | `beta` | `dev`
   - `tags`: `report_ref` (`CM-7K4P`), `board`, `os_version`, `kernel`, `slot`,
     `trigger` (`game_failure` | `boot_fault` | `rollback` | `manual`),
     `reason`, `game_id`, `game_runtime`, `fault_lib` (Phase 4), `throttled`,
     `offline_queued`
   - `fingerprint`:
     - Game failure: `["game-failure", "<game_id>", "<reason>", "<fault_key_or_rc>"]`
     - Boot fault: `["boot-fault", "<unit>", "<board>"]`
     - Update rollback: `["update-rollback", "<failed_version>", "<board>"]`
     - Manual report: `["manual-report", "<event_id>"]` (distinct per manual
       report so unrelated user issues do not collapse into one Sentry issue)

---

## 5. Console TV experience (`launcher/`)

### Entry points

1. **Game failure prompt** (replaces toast-only handling in
   [console.py:3212](../launcher/couchmix_launcher/console.py) `on_ended` when
   reporting is enabled):
   - Triggers for actionable failures: `crashed`, `oom`, `tasks_max`,
     `quit_timeout`, `jail_failed`, `web_runtime_failed`, `disk_error`,
     `repeated_failures`, `missing_library`, `bad_elf`, `bad_exec`, `bad_tree`,
     `malformed`.
   - **Never triggers** for normal exits (`exited`, `quit`, `cancelled`),
     storage/compat user messages (`no_space`, `disk_full`, `data_too_large`,
     `web_runtime_offline`, `hardware_*`, `runtime_unsupported`), or **`dev:*`
     Local Dev games** (except console-level `jail_failed` / `disk_error`).
   - Rate-limited: repeated crashes of the same `game + reason` within 5
     minutes fall back to a toast instead of nagging.
   - Modal actions: **Send report** (**Ⓨ** shortcut) · **Play again** (where
     applicable) · **Dismiss** (**Ⓑ**).
2. **Boot fault prompt:** Shown once at Home after a positive `reboot.log`
   crash-loop reboot:
   - *"Couchmix restarted after a service error. Send diagnostics from the
     previous session?"* → **Send report** / **Dismiss**.
3. **Update rollback notice:** In
   [updates.py:93-96](../launcher/couchmix_launcher/updates.py), add a **Send
   report** row beside **Dismiss notice**.
4. **Manual reporting:**
   - **Home → Options → Report a problem** (added in `option_items` at
     [console.py:1501](../launcher/couchmix_launcher/console.py)).
   - **Settings → About → Report a problem** (added in `about_groups` at
     [console.py:5213](../launcher/couchmix_launcher/console.py)).
   - Sends the snapshot immediately and opens straight to the **Sent + QR**
     state.

### UI component (`launcher/qml/ReportDialog.qml` + `launcher/couchmix_launcher/report_ui.py`)

Reuses `ModalBackdrop`, `ModalPanel`, `Ringed`, and `QrCode` (modeled on
[Dialog.qml](../launcher/qml/Dialog.qml) and
[SupportDialog.qml](../launcher/qml/SupportDialog.qml)):

- **State 1 — Prompt:** Title + concise summary + honest disclosure line
  (*"Sends sanitized system diagnostics to Couchmix (via Sentry) — no personal
  info, passwords, Wi-Fi names, or saves. Details at couchmix.gg/privacy."*),
  plus action buttons.
- **State 2 — Sent / Queued (+ optional QR):**
  - Shows `"Report sent · CM-7K4P"` (or `"Saved to send when online · CM-7K4P"`
    if offline).
  - When **not** under parental restrictions: shows crisp `QrCode` for
    `https://couchmix.gg/report/#id=<32-hex-event_id>` (64 bytes — Version 4 QR
    via [qr.py](../launcher/couchmix_launcher/qr.py)) + *"Scan with your phone
    to describe what happened or attach a photo (optional)."*
  - Single **Done** button (**Ⓐ** / **Ⓑ**).

### Parental controls (`self.restricted`)

- **Allow anonymous 1-button crash & boot-fault reporting, hide the QR/phone
  link:**
  - While restricted, players can still choose **Send report** on a crash or
    boot fault (sends strictly sanitized, unlinkable telemetry — zero PII, zero
    free text, zero contact info). Confirmation shows `"Thanks! Report CM-7K4P
    sent."` **with no QR code or external URL**.
  - Manual **Report a problem** entries (which depend on the phone QR form)
    stay hidden while restricted and reappear when a parent temporarily lifts
    restrictions.

---

## 6. Static follow-up page & privacy page (`sites/couchmix.gg/`)

### `/report/` (`sites/couchmix.gg/public/report/`)

Follows the standalone static-page pattern of
[sites/couchmix.gg/public/link/itch/](../sites/couchmix.gg/public/link/itch/index.html)
and [sites/couchmix.gg/build.py](../sites/couchmix.gg/build.py):

- `public/report/index.html`, `public/report/report.css`,
  `public/report/report.js` (vanilla ES module, zero third-party SDKs,
  `referrer: no-referrer`, `robots: noindex,nofollow`, zero analytics).
- `dist/report/config.js` — generated by `build.py` from
  `console/reporter/config.py` / `COUCHMIX_SENTRY_WEB_DSN`.
- **Strict CSP:** `default-src 'none'; script-src 'self'; style-src 'self'; img-src blob:; connect-src https://<parsed-ingest-host>; base-uri 'none'; form-action 'none'`
  (verified in `test_website.py`).
- **Form fields & behavior:**
  1. **Fragment parsing:** Reads `#id=<32-hex-event_id>` from `location.hash`,
     validates `/^[0-9a-f]{32}$/`, clears the hash via
     `history.replaceState(null, "", location.pathname)`. Shows a clean
     standalone/rescan message if opened without a valid ID.
  2. **What happened?** — Required textarea (max 4,000 chars).
  3. **Add a photo (optional)** — `<input type="file" accept="image/*">` (no
     `capture` attribute so mobile users can pick camera **or** gallery).
     Client-side `<canvas>` resize to **max 1280 px longest edge / JPEG ≤ 300
     KB**, automatically stripping phone EXIF / GPS / camera metadata.
  4. **GitHub `@username` or email, for updates (optional)** — Single input,
     auto-routed in JS:
     - Email (`^[^\s@]+@[^\s@]+\.[^\s@]+$`) → `contexts.feedback.contact_email`
     - GitHub handle (`^@?[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$`) →
       strip leading `@`, set `contexts.feedback.name = "@" + handle` **and**
       `tags.github = handle`
     - Anything else → inline validation message (*"Enter an email address or a
       GitHub @username"*).
  5. **Submission:** Builds a Sentry `feedback` Envelope (`type: "feedback"`
     with `contexts.feedback.associated_event_id = eventId` + `tags.report_ref`
     + optional `attachment` `photo.jpg`) and `fetch()`es
     `POST https://{host}/api/{project_id}/envelope/?sentry_key={public_key}&sentry_version=7`.
  6. Links directly to `/privacy/` below the submit button.

### `/privacy/` (`sites/couchmix.gg/templates/privacy.html.j2`)

Concise, plain-English privacy disclosure covering issue reporting:
- What diagnostics are sent (hardware, versions, sanitized 2-minute metrics &
  timeline, game failure metadata) and what is excluded (Wi-Fi names/passwords,
  MACs/IPs, saves, profile names, PINs, accounts, raw input, game output).
- Reports are processed via **Sentry** with IP address and geographic location
  (`user.geo`) scrubbing enabled and 30-day retention.
- Optional phone notes, EXIF-stripped photos, and optional GitHub handle/email
  are used only to diagnose and follow up on the reported issue (and how to
  request deletion if contact info was provided).

---

## 7. Systemd, deployment & image wiring

- **User service:** `console/setup/systemd/couchmix-reporter.service`
  (`PartOf=couchmix.target`, `Restart=always`, `RestartSec=2`, `CPUWeight=20`)
  added to `Wants=` in
  [couchmix.target](../console/setup/systemd/couchmix.target).
- **Persistent queue & seen state:** Stored under
  `~/couchmix/results/reporter/` (persists across A/B updates via
  `"home/couchmix": "/home/couchmix"` in
  [image/ab/data.py](../image/ab/data.py)).
- **Dev deploy:** `console/reporter/` syncs automatically with
  `console/setup/deploy.sh`
  ([deploy-component.sh](../console/setup/deploy-component.sh)).

---

## 8. Implementation phases & verification

### Phase 1 — Console core (`console/reporter/`)
- Implement `config.py`, `recorder.py`, `boot_check.py`, `bundle.py`,
  `sentry.py`, `service.py`, `__main__.py`, and `couchmix-reporter.service`.
- Wire `COUCHMIX_SENTRY_CONSOLE_DSN` build injection into `images.yml` and
  config validation into `image/check/check_rootfs.py`.
- **Tests:** RAM ring buffer, strict PII redaction (SSIDs, MACs, IPs, profiles,
  PINs, itch tokens, `terminated.detail`), Sentry Envelope format & 72 h
  offline queue, `reboot.log` (`rebooting:` only + offset dedupe), negative
  unplug tests, and guarantee that tests/sim never touch the network.

### Phase 2 — Launcher TV UI (`launcher/`)
- Add `ReportSocket` client + `report_ui.py` + `ReportDialog.qml` wired into
  `Main.qml`, `console.py` (`on_ended`, `option_items`, `about_groups`), and
  `updates.py`.
- **Tests:** Crash prompt → send → QR state, restricted mode (anonymous
  1-button send with QR hidden, manual entries hidden), offline queued copy,
  `dev:*` suppression, rate limiting.

### Phase 3 — Static follow-up & privacy pages (`sites/couchmix.gg/`)
- Build `public/report/{index.html,report.css,report.js}`,
  `templates/privacy.html.j2`, `build.py` generation of `dist/report/config.js`
  & CSP validation, and `pages.yml` `COUCHMIX_SENTRY_WEB_DSN` injection.
- **Tests:** Extend `test_website.py` + offline JS/Playwright tests against a
  local stub server (matching `pairing-tests/`) covering hash parsing, email vs
  `@handle` routing + `github` tag, invalid contact rejection, canvas
  resize/EXIF stripping, and Sentry feedback Envelope format.
- **End-to-end verification:** Live test from a console (`COUCHMIX_REPORT_DSN`)
  + live `/report/#id=...` follow-up confirming linked telemetry, attachments,
  and zero IP/geo storage in `couchmix-console`.

### Phase 4 — Production crash frames follow-up (`console/runner/`, `console/supervisor/`)

Ships **after** V1 is live and stable, since preloading `couchmix-shim.so` into
every dynamically linked store game carries broader third-party compatibility
risk than the rest of V1:

1. **Split crash tracing from stdout line-buffering in
   [shim.c](../console/runner/shim.c):** Gate crash handler behind
   `COUCHMIX_CRASH_TRACE=1`, keeping `setvbuf(stdout, NULL, _IOLBF, 0)` on
   `COUCHMIX_DEV_TRACE=1` only.
2. **Best-effort shim preload in [jail.py](../console/runner/jail.py):** Keep
   `COUCHMIX_DEV_TRACE=1` strict if `couchmix-shim.so` is missing, but degrade
   silently for `COUCHMIX_CRASH_TRACE=1`.
3. **Resolve faulting shared library from `/proc/self/maps` inside
   `crash_trace()`:** Do **not** rely on a startup library cache — Mesa,
   Panthor, RADV, Vulkan, and PipeWire libraries are `dlopen()`ed after
   `shim_init()`. Use async-signal-safe `open("/proc/self/maps", O_RDONLY)` +
   `read()` (zero `malloc`) inside `crash_trace()` to match the faulting `pc`
   and emit `couchmix-fault-lib: <basename> <offset>` (e.g.
   `libvulkan_panfrost.so 0x1234`), cleanly separating console/GPU-driver bugs
   from third-party game bugs.
4. **Raw offsets only for store games (skip `addr2line`):** Store games emit
   only relative PC offsets + faulting `.so` basename — no `addr2line` latency
   on return-to-Home and no third-party developer build paths sent to Sentry.
   (`symbolize_crash` stays dev-only for `dev:*` Local Dev games.)
5. **Documented coverage limits:** Static ELFs and web games don't use
   `LD_PRELOAD`; engines that install their own crash handler after `shim_init`
   (e.g., Godot) override the shim; x86-64 release builds compiled without
   frame pointers yield only the faulting address. All cases still fall back
   cleanly to `rc`/signal + timeline.
6. **Verification:** Run compatibility + soak checks across representative
   native store games (SDL2, Vulkan, Godot, Unity/custom) on Pi 5, ROCK 5C, and
   x86-64 before enabling by default.
