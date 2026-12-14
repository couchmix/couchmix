# itch.io Device Authorization Grant migration

Implementation brief for migrating Couchmix's itch.io account linking from the LAN HTTP handoff (`https://couchmix.gg/link/itch/` + local TCP listener) to itch.io's approved OAuth 2.0 Device Authorization Grant (`urn:itchio:poll`).

The migration is implemented with new connections and purchases disabled.
See [the rollout checklist](../console/ITCH-ROLLOUT.md) for live verification and activation.

## Outcome

Replace the local pairing server, static `couchmix.gg/link/itch/` callback page, and Playwright pairing harness with direct console-to-`api.itch.io` device authorization polling:

- **Works on any network:** Phones can approve on cellular data, VPNs, guest Wi-Fi, or IPv6-only networks without reaching the console over LAN IPv4 or answering browser local-network permission prompts.
- **No `couchmix.gg` callback coupling:** The website no longer ships OAuth registration state or a callback page, and OS images no longer deploy in lockstep with `couchmix.gg`.
- **Simpler phone flow:** Scanning opens `itch.io` directly (`verification_uri_complete`), with no `sessionStorage` single-tab fragility and no intermediate "Codes match" / "Finish on Couchmix" bounce.
- **Smaller attack surface:** No ephemeral LAN TCP listener on the console during linking.

## Background & Registration

itch.io approved Couchmix Launcher (client ID `52aefcf0ac545f58f5906298b2ce0a0c`) for the device authorization grant (`redirect_uri = urn:itchio:poll`). The requested scopes (`profile:me`, `profile:owned`, `profile:collections`, `game:view:uploads`) are all available to third-party OAuth apps without separate approval.

### Out of scope (do not change)

- Credential storage and vault semantics ([console/supervisor/itch_credentials.py](../console/supervisor/itch_credentials.py))
- Download/access checks, owned-keys polling, paid checkout QR (`https://<creator>.itch.io/<game>`), package validation, catalog/publishing, and parental controls
- Local-only profile disconnect (do **not** call `POST /oauth/revoke` on disconnect; itch.io may issue identical tokens across profiles/consoles, so local disconnect stays offline-capable and scoped to one profile)
- The `/report/` follow-up page and its browser test ([sites/couchmix.gg/pairing-tests/report.cjs](../sites/couchmix.gg/pairing-tests/report.cjs))
- Historical planning docs (e.g. [ISSUE-REPORTING-PLAN.md](ISSUE-REPORTING-PLAN.md))

---

## itch.io API Contract

Reference: `https://itch.io/docs/api/oauth` (Device Authorization Grant with PKCE).

1. **Generate PKCE pair on the console:**
   - `code_verifier`: 32 random bytes, URL-safe base64 without padding (43 ASCII chars).
   - `code_challenge`: `base64url(sha256(code_verifier))` without padding.

2. **Start device authorization:**
   - `POST https://api.itch.io/oauth/device` (`Content-Type: application/x-www-form-urlencoded`, no `Authorization` header)
   - Form fields: `client_id`, `scope` (space-separated), `code_challenge`, `code_challenge_method=S256`
   - `200 OK` JSON response:
     ```json
     {
       "device_code": "Gm0kTB4nW3tJqXfH9pZrV6LsYd2cA8eP",
       "user_code": "KX7T-4MPB",
       "verification_uri": "https://itch.io/user/oauth/device",
       "verification_uri_complete": "https://itch.io/user/oauth/device?code=tQ8wLk2VnR5xZp9bYc3fHs",
       "expires_in": 600,
       "interval": 5
     }
     ```
   - itch.io's device page does not support manual code entry; always encode `verification_uri_complete` in the QR code and display `user_code` on the TV for visual confirmation. Never display or log `device_code`.
   - Error statuses: `400` (invalid scope), `404` (unknown/unapproved `client_id` or `redirect_uri` not set to `urn:itchio:poll`), `429` (rate limited).

3. **Poll for authorization status:**
   - `POST https://api.itch.io/oauth/device/poll` (`Content-Type: application/x-www-form-urlencoded`, no `Authorization` header)
   - Form fields: `client_id`, `device_code`
   - Wait `interval` seconds before the first poll and **after each response returns** (never on a fixed timer). itch.io notes the endpoint may become a long-poll in the future.
   - `200 OK` JSON responses:
     - `{"status": "pending"}` — keep polling
     - `{"status": "approved", "code": "..."}` — stop polling and exchange `code`
     - `{"status": "denied"}` — stop polling and report declined
     - `{"status": "expired"}` — stop polling and report expired
   - Error statuses: `400` (`{"error": "invalid_grant"}` for unknown/mismatched `device_code`), `429` (polling too fast; back off). itch.io documents `404` only for `/oauth/device`; handle it on the poll defensively.

4. **Exchange authorization code for access token:**
   - `POST https://api.itch.io/oauth/token` (`Content-Type: application/x-www-form-urlencoded`, no `Authorization` header)
   - Form fields: `grant_type=authorization_code`, `code`, `code_verifier`, `client_id`, `redirect_uri=urn:itchio:poll`
   - Existing `Player.exchange()` + `Player.profile()` validation stays unchanged.

---

## Locked-In Design Decisions

- **`CLIENT_ID`:** Keep `CLIENT_ID = ""` in this change (record approved ID `52aefcf0ac545f58f5906298b2ce0a0c` in a comment and in [ITCH-ROLLOUT.md](../console/ITCH-ROLLOUT.md)). Flip `CLIENT_ID` in a one-line follow-up after itch.io deploys and live verification passes.
- **`BUY_INSTALL`:** Keep `BUY_INSTALL = False`.
- **`SCOPES`:** Keep `"profile:me profile:owned game:view:uploads"` (least privilege; omit `profile:collections` until collections browsing exists).
- **`device_info`:** Do not send `device_info` in `/oauth/token`.
- **Bounds:**
  - `verification_uri_complete`: max **458 bytes** (the hard limit of [launcher/couchmix_launcher/qr.py](../launcher/couchmix_launcher/qr.py)), enforced in **both** `itch_player.py` and `itch_ui.py`; reject longer URLs as `itch_response`.
  - `user_code`: `re.fullmatch(r"[A-Za-z0-9-]{4,32}", user_code)`
  - `device_code`: `re.fullmatch(r"[!-~]{1,1024}", device_code)`
  - `interval`: positive `int` (via `numeric_id`, rejecting `bool`) in `1..60`.
  - `expires_in`: positive `int` (via `numeric_id`, rejecting `bool`) in `1..3600`.
  - Effective pairing lifetime: `min(300, expires_in)` in supervisor; launcher caps both `pairing` and `checkout` at 300s (matching the 5-minute default idle screen-off timeout).
- **HTTP error handling:**
  - `400` on `/oauth/device` or `/oauth/device/poll` stays mapped to `itch_response` by `Player._send()` (no new error kinds).
  - `404` on `/oauth/device` or `/oauth/device/poll` translates `missing_upload` → `itch_unavailable` (so a misconfigured client never shows "This build is missing from itch.io").
  - `device_start()` fails fast on any error (`offline`, `server`, `busy`, `rate_limit`, `itch_unavailable`, `itch_response`).
  - `device_poll()` treats transient `ReleaseError` kinds `offline`, `server`, and `busy` like `pending` (wait `auth.interval` after the attempt and poll again until `op.deadline`). Keep the 12s transport timeout in `itch_player.py` so a future long-poll neither kills an active QR nor holds one of the three shared `Player.slots` request slots after Cancel or a profile switch.
  - On `rate_limit` (`429`) during `device_poll()`: do not abort the QR; back off by doubling the current poll delay (capped at 60s) and waiting `max(delay, self.player.retry_at - self.player.clock())`, bounded by `op.deadline`. The doubled delay stays in force for the rest of that pairing; `pending` does not reset it.
  - Terminal poll outcomes: `approved` (proceed to `exchange`), `denied` → `ReleaseError("declined", ...)`, `expired` → `ReleaseError("expired", ...)`, `itch_response`, `itch_unavailable`, cancellation, and `op.deadline`.
  - Failed `exchange()`: preserve `itch_auth` → `itch_scope` conversion so a failed exchange never invalidates an existing linked account.

---

## File-by-File Plan

### 1. Configuration — [console/supervisor/itch_config.py](../console/supervisor/itch_config.py)
- Update module docstring (no longer shared with the static website build).
- Set `REDIRECT_URI = "urn:itchio:poll"`.
- Keep `CLIENT_ID = ""` (with comment noting approved client ID `52aefcf0ac545f58f5906298b2ce0a0c`), `SCOPES = "profile:me profile:owned game:view:uploads"`, and `BUY_INSTALL = False`.

### 2. Player HTTP Adapter — [console/library/itch_player.py](../console/library/itch_player.py)
- Add `DEVICE_URL_LIMIT = 458` (matching `qr.py`).
- Add frozen `DeviceAuth` dataclass:
  - `user_code: str`
  - `expires_in: int`
  - `interval: int`
  - `device_code: str = field(repr=False)`
  - `verification_uri_complete: str = field(repr=False)`
- Add `device_verification_url(url)` validator:
  - `isinstance(url, str)`, printable ASCII only (`re.fullmatch("[!-~]+", url)`), `len(url) <= DEVICE_URL_LIMIT`, no `\` or `#`.
  - `urlsplit(url)`: `scheme == "https"`, `netloc == "itch.io"` (exact, no userinfo/port), `path == "/user/oauth/device"`.
  - Require exactly one `code` parameter. Its decoded value must be non-empty and use only URL-safe unreserved ASCII characters. Reject anything else with `invalid()`.
- Add `Player.device_start(client_id, scopes, challenge) -> DeviceAuth`:
  - `POST /oauth/device` with `client_id`, `scope=scopes`, `code_challenge=challenge`, `code_challenge_method="S256"`.
  - Translate `ReleaseError` with `kind == "missing_upload"` (HTTP 404) to `ReleaseError("itch_unavailable", "Could not start itch.io sign-in. Try again later.")`.
  - Validate all five fields against the locked-in bounds and return `DeviceAuth`.
- Add `Player.device_poll(client_id, device_code) -> tuple[str, str | None]`:
  - `POST /oauth/device/poll` with `client_id`, `device_code`.
  - Translate `missing_upload` (404) to `itch_unavailable`.
  - Validate `status`:
    - `"pending"`, `"denied"`, `"expired"` → return `(status, None)`.
    - `"approved"` → require `isinstance(code, str)` with `1 <= len(code.encode("utf-8")) <= 1024` and `code.isprintable()`, return `("approved", code)`.
    - Anything else → `raise invalid()`.
- Keep `Player.exchange(...)` unchanged (called with `redirect_uri=itch_config.REDIRECT_URI`).

### 3. Supervisor Pairing Flow — [console/supervisor/itch_service.py](../console/supervisor/itch_service.py)
- Delete `console/supervisor/itch_pairing.py`.
- Remove `itch_pairing` import, `Operation.receiver`, `ItchService.receiver`, and `op.receiver.cancel()` in `cancel()`.
- Add a test-friendly poll delay scale (e.g. `self.device_poll_scale = 1`, with unit tests setting it to `0.01` or similar so production `1..60` interval validation stays intact while tests stay fast).
- Rewrite `_pair(self, op, free=None)`:
  1. Generate `verifier` (32 random bytes, URL-safe base64 without padding) and `challenge` (`sha256(verifier)` URL-safe base64 without padding).
  2. Call `auth = self.player.device_start(itch_config.CLIENT_ID, itch_config.SCOPES, challenge)`.
  3. Set `lifetime = min(300, auth.expires_in)` and `op.deadline = elapsed() + lifetime`.
  4. Emit `self._emit(op, "pairing", url=auth.verification_uri_complete, comparison=auth.user_code, expires_at=int(time.time() + lifetime), free=free)`.
  5. Initialize `delay = auth.interval` and loop:
     - Wait `delay * self.device_poll_scale` seconds (capped at `op.deadline`) via the interruptible `op.signal.wait(...)` loop calling `self._check(op)` every tick and after wake.
     - Call `self.player.device_poll(itch_config.CLIENT_ID, auth.device_code)`:
       - `ReleaseError` with `kind in ("offline", "server", "busy")`: treat as `pending`, leave `delay` unchanged, continue until `op.deadline`.
       - `ReleaseError` with `kind == "rate_limit"`: double `delay = min(60, max(delay * 2, auth.interval))` and wait `max(delay, self.player.retry_at - self.player.clock())`, continue until `op.deadline`.
       - `status == "pending"`: leave `delay` unchanged, continue. `delay` only ever grows during one pairing, so a `429` is not followed by a return to the interval that caused it.
       - `status == "approved"`: break with `code`.
       - `status == "denied"`: raise `ReleaseError("declined", "Account connection declined. Your previous connection is unchanged.")`.
       - `status == "expired"`: raise `ReleaseError("expired", "This request expired. Start again on the TV.")`.
  6. Call `self._check(op)`, then `self.player.exchange(code, verifier, itch_config.CLIENT_ID, itch_config.REDIRECT_URI, itch_config.SCOPES)` (preserving `itch_auth -> itch_scope` handling).
  7. After a successful exchange within the QR deadline, give account-switch confirmation (`replace`) its own 300 seconds. Keep `credentials.save(...)`, `connected` emission and `library.changed()` unchanged.

### 4. Launcher UI — [launcher/couchmix_launcher/itch_ui.py](../launcher/couchmix_launcher/itch_ui.py) & [launcher/qml/ItchDialog.qml](../launcher/qml/ItchDialog.qml)
- In `itch_ui.py`:
  - Replace `PAIRING` regex with a strict validator matching `https://itch.io/user/oauth/device?code=...` with `len(url) <= 458` (exact origin/path, no `#`, printable URL-safe `code`).
  - Update `comparison` validation from `re.fullmatch("[0-9]{6}", code)` to `re.fullmatch(r"[A-Za-z0-9-]{4,32}", code)`.
  - Update `pairing` dialog fields:
    - `host="itch.io"`
    - `body`: `"Scan with your phone, check that this code matches on itch.io, and approve access."` (preserving `free in ("demo", "game")` and `installing` prefixes).
    - `help`: `"Your phone doesn't need to be on the same network. Cancel if the code doesn't match."`
  - Update `ERRORS["itch_unavailable"]` to `"Couldn't connect to itch.io right now. Try again later."` and remove stale `ERRORS["unreachable"]`. Keep `ERRORS["declined"]`.
  - Keep the 300s deadline cap in `on_itch()` for both `pairing` and `checkout`.
  - Keep raw `url` out of `self.itch_flow` and `itch_dialog()` (store only `qr=qr.encode(url)`).
- In `ItchDialog.qml`:
  - Scale `itchComparison` `font.pixelSize` and `font.letterSpacing` gracefully for longer `user_code` values (e.g. `> 12` chars) so codes up to 32 chars never clip or truncate at 1280×720.

### 5. Website & CI Cleanup
- Delete `sites/couchmix.gg/public/link/itch/` (`index.html`, `link.js`, `link.css`) and empty `public/link/`.
- [sites/couchmix.gg/build.py](../sites/couchmix.gg/build.py): remove `ITCH_CONFIG`, `itch_client()`, `DIST / "link/itch/client.js"` generation, and `ITCH_CONFIG` from `inputs()`.
- [sites/couchmix.gg/test_website.py](../sites/couchmix.gg/test_website.py): remove `LinkPageTests` (and unused `run_path` import); assert `not (build.DIST / "link").exists()`.
- Delete `sites/couchmix.gg/pairing-tests/pairing.cjs` and `sites/couchmix.gg/pairing-tests/receiver.py`.
- [sites/couchmix.gg/pairing-tests/run.sh](../sites/couchmix.gg/pairing-tests/run.sh): remove `test -f ../dist/link/itch/client.js`, remove itch-only SANs/hosts/routes (`couchmix.gg`, `itch.io`, `api.itch.io`, `192.168.1.10`, `93.184.216.*`), and run `exec node report.cjs` directly. Keep `report.cjs` passing in Chromium and WebKit. Remove unused `jsqr` from `package.json` / `package-lock.json` if clean to do so.
- [.github/workflows/pages.yml](../.github/workflows/pages.yml): remove `'console/supervisor/itch_config.py'` from `on.push.paths`.
- [.github/workflows/ci.yml](../.github/workflows/ci.yml): rename step to `"Test phone report form in isolated Chromium and WebKit"`.
- [sites/couchmix.gg/templates/privacy.html.j2](../sites/couchmix.gg/templates/privacy.html.j2): update the itch paragraph to `"When you link itch.io, you sign in directly on itch.io and your console keeps a token to download games you own."`

### 6. Image Checks & Test Suites
- [image/check/check_rootfs.py](../image/check/check_rootfs.py):
  - In `check_itch`: remove `hmac`, `selectors`, `itch_pairing`, and `assert shutil.which('ip')`.
  - Assert `itch_config.REDIRECT_URI == 'urn:itchio:poll'`.
  - Update check description (no longer refers to the website build input).
- [image/tests/test_pipeline.py](../image/tests/test_pipeline.py):
  - Replace deleted paths (`console/tests/test_itch_pairing.py`, `sites/couchmix.gg/pairing-tests/receiver.py`) with surviving test paths (e.g. `console/tests/test_itch_supervisor.py`) in the non-packaged assertion; drop the itch-specific `iproute2` assertion.
- [console/runner/tests/test_game_network.py](../console/runner/tests/test_game_network.py):
  - Keep the host-LAN isolation + `not any("ITCH" in name for name in os.environ)` test intact by replacing `itch_pairing.Receiver()` with a plain `socket.create_server(("10.23.0.2", 0))`.
- Move the vault tests to [test_itch_credentials.py](../console/tests/test_itch_credentials.py) and delete `console/tests/test_itch_pairing.py`.
- [console/tests/test_itch_player.py](../console/tests/test_itch_player.py):
  - Extend `Provider` to implement `POST /oauth/device` (checking `client_id`, `scope`, `code_challenge`, `code_challenge_method == "S256"`, verifying real S256 PKCE match in `/oauth/token` and `redirect_uri == "urn:itchio:poll"`) and `POST /oauth/device/poll` (supporting `pending`, `approved`, `denied`, `expired`, `429` + `Retry-After`, `404`, `400 invalid_grant`).
  - Add unit tests for:
    - Happy path device start → poll → exchange
    - `verification_uri_complete` length boundary at **458 bytes (accepted)** and **459 bytes (rejected as `itch_response`)**, plus wrong scheme/host/path/userinfo/port/fragment/query
    - Invalid `user_code`, `device_code`, `interval` (`0`, `61`, `True`), `expires_in` (`0`, `3601`, `True`)
    - `404` mapping to `itch_unavailable` (not `missing_upload`), `400` mapping to `itch_response`
    - `repr(DeviceAuth)` redacting `device_code` and `verification_uri_complete`
- [console/tests/test_itch_supervisor.py](../console/tests/test_itch_supervisor.py):
  - Remove fake `Receiver`; drive pairing through `Provider`'s `/oauth/device` + `/oauth/device/poll` endpoints.
  - Preserve all lifecycle/security tests (profile switch during pairing, catalog refresh vs withdrawal/slug-change during pairing, secret redaction including `device_code`, `verifier`, `verification_uri_complete`, `access_token`).
  - Add tests for:
    - `pending` → `approved` across multiple polls
    - Transient `offline`, `server`, and `busy` poll errors continuing until approval (one test or subtest per kind)
    - `429` (`rate_limit`) backoff during polling continuing until approval
    - `device_start()` failing immediately on `offline` / `404`
    - `denied` → `declined` (leaves existing link intact), `expired` → `expired`, `404` during poll → `itch_unavailable`
    - Failed `/oauth/token` exchange leaving an existing link intact
- [launcher/tests/test_itch_ui.py](../launcher/tests/test_itch_ui.py):
  - Update `PAIR` and `CODE` fixtures to `https://itch.io/user/oauth/device?code=...` and `KX7T-4MPB`.
  - Replace `Phone(support.Receiver)` with `Provider` poll gating (`pending` until `self.finish.is_set()`, then `approved`).
  - Add tests for: 458-byte vs 459-byte pairing URL boundary, non-`itch.io` pairing URL rejection, `declined` toast copy, `PAIR` absent from `backend.views` and `*.jsonl`, and long `user_code` rendering at 1280×720.

### 7. Documentation
- [console/ITCH-ROLLOUT.md](../console/ITCH-ROLLOUT.md):
  - Update intro, offline evidence table, release sequence (set redirect URI to `urn:itchio:poll` for client ID `52aefcf0ac545f58f5906298b2ce0a0c`, no site deploy coupling), and rollback section.
  - Update live gates: replace callback + LAN-handoff checks with live Device Authorization Grant checks (QR scan on iOS/Android across Wi-Fi, cellular, and VPN; `user_code` confirmation; denial/expiry; no secret leakage in logs; **confirm `/oauth/device` and `/oauth/device/poll` accept the `Accept: application/vnd.itch.v2` header `_send` always sends and return snake_case fields**).
- [console/README.md](../console/README.md): remove mention of deploying a matching callback.
- [sites/couchmix.gg/README.md](../sites/couchmix.gg/README.md): remove `## Phone linking` and fold Playwright test prerequisites into `## Console report follow-up`.
- [sites/developer.couchmix.gg/src/content/docs/publish/itch-play.md](../sites/developer.couchmix.gg/src/content/docs/publish/itch-play.md): rewrite "Connect a profile" for the direct `itch.io` device flow (remove same-network, IPv4, VPN, guest Wi-Fi, single-tab, and "Finish on Couchmix" instructions).

---

## Security & Privacy Invariants Checklist

- [x] Never log or put `device_code`, `code_verifier`, `verification_uri_complete`, authorization `code`, or `access_token` in IPC events (except `verification_uri_complete` once on the initiating connection's `pairing` event), `backend.views`, `*.jsonl`, or `repr()`.
- [x] Reject any `verification_uri_complete` not strictly on `https://itch.io/user/oauth/device?code=...` or exceeding 458 bytes in both supervisor and launcher.
- [x] Profile switch, parental relock, screen-off/suspend, Back/Cancel, or catalog withdrawal/slug-change cancels polling immediately and never redeems or saves credentials.
- [x] Failed `/oauth/token` exchange or `denied` poll never invalidates an existing linked account.

---

## Verification

Run from the repository root:

```sh
./scripts/test.py
python3 -m unittest discover -s sites/couchmix.gg -p 'test_*.py'
python3 sites/couchmix.gg/build.py
python3 sites/couchmix.gg/build.py --check
sites/couchmix.gg/pairing-tests/run.sh
(cd sites/developer.couchmix.gg && npm ci && npm run build && python3 check_site.py)
```

Confirm no stale references remain outside historical docs:

```sh
rg -n "link/itch|itch_pairing|pairing\.cjs|receiver\.py" . --glob '!docs/ISSUE-REPORTING-PLAN.md' --glob '!docs/ITCH-DEVICE-AUTH-PLAN.md'
```
