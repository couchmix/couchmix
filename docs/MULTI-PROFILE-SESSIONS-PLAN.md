# Multi-profile game sessions for Couchmix

Implementation brief for Ultra · v3

## Outcome

Let multiple family members play a local multiplayer game together—each on
their own Couchmix profile—in both **native** and **web** games:

- **Switch-style avatar-grid picker:** Launching an opted-in multiplayer game
  on a console with two or more profiles opens a full-screen **Who’s playing?**
  avatar grid where **every** connected controller (up to 4) gets its own
  P1–P4 cursor and up to `min(4, game.players)` pads can lock in. Any pad can
  pick any profile (or **Guest**) without tying Player 1 to the console’s
  active profile or changing the active profile. Each pad starts on the
  profile it used last: with **one pad connected**, a single **A** press on
  your avatar launches immediately; with **two or more pads**, each player
  presses **A** to lock in, then **Start**. A "Press a button on another
  controller to join" slot lets a sleeping controller wake right on the
  screen.
- **Mid-game join overlay:** If a new controller connects while an opted-in
  game is launching, running, or paused and a player spot is free, the console
  holds that pad back from the game in a FIFO queue (rather than letting it
  slip in unassigned). On a two-or-more-profile console, it pauses a running
  game—or intercepts **Resume** when pads connected while paused—keeping the
  game’s last frame dimmed behind a centered **Who’s playing?** panel, lets
  each queued pad pick an available profile or **Guest**, updates the session
  metadata, releases the virtual pad, and resumes. Pressing **B** dismisses
  the prompt for that pad for the rest of the run; **Home → Players** reopens
  the picker while paused. On a one-profile console, new pads join
  automatically as Guests with no prompt.
- **Per-profile saves & console-wide shared records:** Every participating
  profile gets its own durable save folder (`/saves/<profile_id>` for native,
  `couchmix.storage.forSlot(slot)` for web), `/save` maps to the lowest-slot
  profile for that session (or an ephemeral tmpfs if all players are Guests),
  and the game also gets a durable console-wide shared save (`/shared` /
  `couchmix.storage.shared`) for family leaderboards, lap times, and ghosts.
- **Shared play history:** Starting, joining, and playing a multi-profile
  session credits `play_count`, `last_played`, and `playtime_s` to every
  participating non-guest profile (counting playtime for mid-game joiners only
  from the moment they join).
- **Zero-SDK, opt-in, backwards-compatible:** Games without
  `"multi_profile": true` behave identically to today and remain strictly
  isolated to `/save`. Opted-in games use plain JSON + POSIX files (native) or
  a frozen `window.couchmix` bridge (web), and degrade cleanly on a developer’s
  desktop when the console environment is absent.

---

## Architecture overview

```mermaid
flowchart LR
    subgraph Input["couchmix-input"]
        SLOTS["game_slots + pending_pads (gate_new_pads)"]
    end

    subgraph RoomGlass["RoomGlass (launcher/)"]
        PRE["SessionPlayers.qml (full-screen pre-launch)"]
        OVL["SessionPlayers.qml (dimmed 'overlay' look on mid-game join)"]
    end

    subgraph Supervisor["couchmix-supervisor + store.py"]
        VAL["Validate players[] + pad keys + manifest.multi_profile"]
        HIST["history: credit active session_profiles"]
        MSW["MultiSaveWatch (fsync + per-target 'saved' event)"]
    end

    subgraph Jail["bwrap Game Jail (jail.py)"]
        SESS["/run/couchmix/session/session.json (ro-bind dir, atomic updates)"]
        AV["/run/couchmix/avatars/*.png (ro-bind, 32 stock icons)"]
        P0["/save -> lowest-slot profile (or tmpfs if all-Guest)"]
        PN["/saves/<pid> -> all console profiles for this game"]
        SH["/shared -> saves/_shared/<game>"]
        WEB["Web Runtime: window.couchmix + playerschange + /__couchmix/avatars/"]
    end

    Input -- "pad_join_pending {key, name, layout}" --> VAL
    PRE -- "launch {id, players[{slot, key, profile}]}" --> VAL
    OVL -- "assign_player / dismiss_pad_join" --> VAL
    VAL -- "accept_pad {key, slot}" --> Input
    VAL --> HIST
    VAL --> MSW
    VAL --> Jail
    SESS -. "atomic replace + generation" .-> WEB
    AV -. "same-origin COEP" .-> WEB
    PN -. "kv/ (session-profile allowlist)" .-> WEB
    SH -. "kv/" .-> WEB
```

---

## Locked-in design decisions

### 1. Manifest opt-in (`couchmix.json`)

Add an optional boolean field `multi_profile` (default `false`) to each game
entry in [manifest.py](../console/runner/manifest.py):

```json
{
  "games": {
    "turbo-drift": {
      "title": "Turbo Drift",
      "description": "Split-screen arcade racer with family lap records.",
      "players": 4,
      "multi_profile": true,
      "exec": ["bin/turbo-drift"]
    }
  }
}
```

- **Validation rules:**
  - `multi_profile` must be a JSON boolean (`type(v) is bool`); reject non-booleans with `manifest_damaged`.
  - `"multi_profile": true` requires `"players" >= 2`; reject `"players": 1` with `manifest_damaged` pointing to the game slug.
  - For web games (`entry` set) with `"multi_profile": true`, reject any file or directory whose first path component is `__couchmix` (reserved for same-origin console assets such as `/__couchmix/avatars/`).
- **Persistence & discovery:**
  - Add `multi_profile: bool = False` to `Record` in [registry.py](../console/library/registry.py) and `multi_profile INTEGER NOT NULL DEFAULT 0` to the `games` table in [store.py](../console/library/store.py) (with `reconcile()` backfill from installed `couchmix.json`, matching `content_rating`).
  - Pass optional `multi_profile` through [catalog.py](../console/library/catalog.py) and [itch_catalog.py](../console/library/itch_catalog.py) when present, while treating the **installed** manifest (`load_tree`) as authoritative at launch time.
  - Games without `"multi_profile": true` receive none of the multi-profile mounts, env vars, pad gating, or `window.couchmix` bridge.

### 2. Shared avatar registry

Today `AVATARS` (`"Fox"`, `"Cat"`, … — 32 entries) lives only in
[launcher/couchmix_launcher/profiles.py](../launcher/couchmix_launcher/profiles.py),
while `Store` persists only the integer index `0..31`. Because
[couchmix-launcher.service](../launcher/systemd/couchmix-launcher.service)
runs with `PYTHONPATH=%h/couchmix-launcher` and deploys independently from
`console/`:

- Add `console/library/avatars.py` containing the canonical 32-item tuple
  `AVATAR_SLUGS = ("fox", "cat", ...)` matching the exact persisted indices
  and filenames in `launcher/assets/avatars/`.
- Keep `AVATARS` in `launcher/couchmix_launcher/profiles.py` and add a test in
  [launcher/tests/test_profiles_ui.py](../launcher/tests/test_profiles_ui.py)
  (which has both `launcher` and `console` on `PYTHONPATH`) asserting
  `[a.lower() for a in prof.AVATARS] == list(avatars.AVATAR_SLUGS)` and that
  every `<slug>.png` exists under `launcher/assets/avatars/`.
- `couchmix_supervisor.py` resolves `AVATAR_SLUGS[index]` when writing
  `session.json`.

### 3. Host storage layout, durability & per-target `saved` events

Keep all persistent save data under `~/couchmix/saves/` (`store.saves`) so A/B
updates ([image/ab/data.py](../image/ab/data.py)), `storage()["saves_bytes"]`,
and `.trash-*` background retirement ([game_data.py](../console/library/game_data.py))
cover everything automatically:

| Purpose | Host path | Jail path (native) | Lifetime & UI |
|---|---|---|---|
| Primary session save | `saves/<primary>/<source>/<slug>` (lowest-slot profile at launch) — or ephemeral tmpfs if all players are Guests | `/save` | Durable when backed by a profile; fixed for the lifetime of the launch (never swapped mid-game). |
| Per-profile saves (all console profiles at launch) | `saves/<pid>/<source>/<slug>` | `/saves/<pid>` | Durable (`MultiSaveWatch`); mounted at launch for all existing console profiles (≤ 8) of **this game only** so mid-game joins need no live mount-namespace mutation. Never touches other games. |
| Console-wide shared save | `saves/_shared/<source>/<slug>` | `/shared` | Durable (`MultiSaveWatch`); cleared only by *Clear shared data*; kept on uninstall. |
| Shared disposable downloads | `data/<source>/<slug>` | `/data` | Unchanged (not fsynced, cleared by *Clear downloaded data*, retired on uninstall). |

- **Collision safety:** Valid profile IDs match `SLUG` (`[A-Za-z0-9][A-Za-z0-9._-]{0,127}`), so `_shared` can never collide with any profile ID. Enforce in `Store` that profile IDs never start with `_`.
- **All-Guest `/save` safety:** In [jail.py:433,468](../console/runner/jail.py), `--dir /save` followed by `--remount-ro /` leaves `/save` read-only when `save_dir is None`, which would crash native writes or Electron’s `/save/webdata`. When a `multi_profile` launch has `primary_profile is None` (all Guests), mount a writable ephemeral `--size 67108864 --tmpfs /save` instead of `--dir /save`, discarding guest `/save` data on exit while keeping `/shared` durable.
- **No false `has_save` from empty mount points:** `Store.summary()`, `Store.clear_save()`, and `Store.remove()` already test for actual files (`any(files for _, _, files in os.walk(...))`), so pre-creating empty `saves/<pid>/<source>/<slug>` directories for bwrap bind-mounts does not falsely mark a profile as having a save.
- **Per-target `MultiSaveWatch` & `saved` event:**
  - Add `MultiSaveWatch` in [saves.py](../console/runner/saves.py) wrapping labeled `SaveWatch` instances (`"shared"` plus each mounted `profile_id`, deduplicated by host path so `/save` and `/saves/<primary>` share one watch).
  - `poll(final=...)` returns `(changed_labels, over)` (or `(bool, over)` plus `changed_profiles` / `changed_shared`), sums `total`, and reports `disk_full` if **any** watched directory grows while free space is below `DISK_RESERVE` (256 MiB).
  - `sync(observer=...)` syncs every dirty watch; if one raises `OSError`, continues syncing the rest and re-raises the first error.
  - Supervisor’s `saved` broadcast carries explicit targets:
    ```json
    {"event": "saved", "cart": "...", "game": "...", "profiles": ["p9f8..."], "shared": true}
    ```
    (Single-profile launches emit `"profiles": [game.profile], "shared": false`.)
  - Update `Console.on_saved()` ([console.py:3505](../launcher/couchmix_launcher/console.py)) so it sets `has_save=True` **only** when `self.profile in msg.get("profiles", [])`, and sets `has_shared_save=True` **only** when `msg.get("shared")` is true. Writing only to `/shared` or P2’s save never falsely marks the active profile as having a save.
- **Uninstall & clear rules:**
  - `Store.clear_save(gid)` clears **only** `saves/<active>/<source>/<slug>`.
  - Add `Store.clear_shared_save(gid)` to atomically retire + `fsync_dir` `saves/_shared/<source>/<slug>`.
  - `Store.remove(gid)` sets `save_kept = True` if any profile save **or** `_shared` save contains files; never deletes `_shared` on uninstall.
  - `Store.summary(row, detail=True)` includes `multi_profile`, `has_shared_save`, and `shared_save_bytes`.

### 4. Native game contract (zero-SDK, live-updatable)

When launching a game with `man.multi_profile == True`, [jail.py](../console/runner/jail.py) configures:

- **Environment variables** (all `COUCHMIX_*` keys are already reserved in `manifest.py`):
  - `COUCHMIX_SAVE_DIR=/save` (unchanged)
  - `COUCHMIX_SHARED_SAVE_DIR=/shared`
  - `COUCHMIX_SESSION_FILE=/run/couchmix/session/session.json`
- **Bind mounts (ordering invariant):**
  - `--bind <host_shared> /shared`
  - `--bind <host_profile_save> /saves/<pid>` for every profile in `game.mounted_profiles` (existing console profiles at launch, ≤ 8).
  - **After `--tmpfs /run`:**
    - `--ro-bind <host_session_dir> /run/couchmix/session` where `<host_session_dir>` is a per-launch `0700` directory under `$XDG_RUNTIME_DIR` (cleaned up in `jail.release()`). Mounting a directory read-only—rather than a single `--ro-bind-data` memfd—lets the supervisor atomically replace `session.json` (`write .tmp` + `os.replace`) whenever a player joins mid-game while keeping the directory strictly read-only to the game and supporting `inotify` (`IN_MOVED_TO`).
    - `--ro-bind-try <avatars_dir> /run/couchmix/avatars` (read-only directory of the 32 stock avatar PNGs—zero PII, lets games render any historical leaderboard entry’s saved avatar even when that player is not in the current session). Search `/opt/couchmix/launcher/assets/avatars`, `~/couchmix-launcher/assets/avatars`, and repo fallback `<repo>/launcher/assets/avatars` (or explicit `avatars_dir` in tests). Never fail a launch if artwork is absent.
- **`/run/couchmix/session/session.json` schema (`version: 1`):**
  ```json
  {
    "version": 1,
    "generation": 1,
    "primary_profile": "p1a2b3c4d5e6f708",
    "shared_save_dir": "/shared",
    "players": [
      {
        "slot": 0,
        "device": "/dev/input/event0",
        "kind": "profile",
        "id": "p1a2b3c4d5e6f708",
        "name": "Chris",
        "avatar": "fox",
        "avatar_index": 0,
        "avatar_path": "/run/couchmix/avatars/fox.png",
        "save_dir": "/saves/p1a2b3c4d5e6f708"
      },
      {
        "slot": 1,
        "device": "/dev/input/event1",
        "kind": "guest",
        "id": null,
        "name": "Guest",
        "avatar": null,
        "avatar_index": null,
        "avatar_path": null,
        "save_dir": null
      }
    ]
  }
  ```
- **Live mid-game updates & ordering guarantee:**
  - `players` lists **only** the people currently in the session (never non-participating profiles, even though their `/saves/<pid>` directories are pre-mounted for this game).
  - `generation` starts at `1` and increments by `1` whenever a player joins mid-game.
  - Existing players never change profile mid-run (changing an existing player requires relaunching, avoiding save swaps under a live game).
  - `primary_profile` is the lowest-slot profile chosen at launch (`null` if all-Guest) and never changes mid-run.
  - On mid-game join, the supervisor atomically replaces `session.json` **before** releasing the new controller’s virtual pad clone and **before** thawing the game. A native SDL game therefore sees the updated `session.json` as soon as `SDL_EVENT_GAMEPAD_ADDED` arrives—no `inotify` watcher required (though `inotify` on `/run/couchmix/session` also works).
- **Controller matching:** `players[].slot` (`0..3`) and `players[].device` (`/dev/input/event<slot>`) match `SDL_GetGamepadPath()` / `SDL_GameControllerPath()` deterministically.

### 5. Pad-key binding & mid-game pad gating (`couchmix-input` + supervisor)

- **Launch payload & mismatch rejection:**
  - Extend `launch` and `parental_play_once` with optional:
    ```json
    "players": [
      {"slot": 0, "key": "e4:17:d8:aa:bb:cc", "profile": "p1a2b3c4d5e6f708"},
      {"slot": 1, "key": "dc:68:eb:11:22:33", "profile": null}
    ]
    ```
  - **Strict supervisor validation:**
    1. **When `players` is omitted/`null`** (e.g. a one-profile console where the picker is skipped, or `couchmix run` without `--players`): include **every** connected pad in `self.slots` in ascending slot order up to `min(4, man.players)`—assigning the lowest-slot connected pad to `store.active` and every remaining connected pad to `None` (**Guest**). If no pads are connected (e.g. headless / keyboard-only test), default to `[{"slot": 0, "key": None, "profile": store.active}]`.
    2. **When `players` is provided:** list of `1..4` dicts with keys `slot`, `profile`, and optional `key`. Each `slot` is an `int` (reject `bool`) in `0..3`, unique. Each `profile` is `None` (Guest) or an existing profile ID in `store.profiles()`, unique across all slots. **No requirement that `store.active` be in `players` or in slot 0.**
    3. **Pad-key check:** For every entry where `key` is provided (always sent by RoomGlass), verify under `self.lock` that `self.slots.get(str(slot))` exists, is connected, and has `["key"] == key`. On any mismatch (a pad dropped or swapped between confirm and launch), refuse immediately with `{"ok": False, "error": "pads_changed"}` without starting the game.
    4. After `load_tree` in `start_when_ready`: verify `len(players) <= min(4, man.players)` (and trim omitted-list defaults to `min(4, man.players)` using the manifest’s authoritative `players` count). If `not man.multi_profile`, fail closed (`bad_request`) if an explicit `players` list was supplied with anything other than the default active-profile assignment.
  - **Initial `game_slots` alignment:** The supervisor’s `state: "launching"` broadcast for a `multi_profile` game includes `"assigned_slots": {"0": key0, ...}`, `"gate_new_pads": True`, and `"max_players": min(4, man.players)`. `couchmix-input` seeds `self.game_slots` from `assigned_slots` (for keys still connected) so no racing or unselected pad slips into the game unassigned during startup.
- **Mid-game new-controller gating (across `launching`, `running`, AND `paused`):**
  - While `self.state in GAME_OWNS_SLOTS` (`"launching"`, `"running"`, `"paused"` — covering [couchmix_input.py:1427-1433](../console/input/couchmix_input.py)) and `gate_new_pads` is true:
    - **Reconnecting pad** (`key` already in `self.game_slots`): reconnect immediately into its existing slot and resume forwarding—**never** held back and **never** triggers the picker.
    - **Brand-new pad** (`key` not in `self.game_slots`):
      - Do **not** call `make_virtual()` and do **not** assign a slot yet.
      - If `len(self.game_slots) >= max_players`: ignore for the game (no free player spot; never interrupts gameplay).
      - Otherwise hold the pad in an ordered `self.pending_pads[key] = {"key": key, "name": p.name, "layout": p.layout}` (without lighting a player LED) and send `{"cmd": "pad_join_pending", "key": key, "name": p.name, "layout": p.layout}` to the supervisor.
    - If a pending pad disconnects before assignment, `couchmix-input` drops it from `pending_pads` and sends `{"cmd": "pad_join_cancelled", "key": key}` so the supervisor removes it from the queue (and advances or closes any open join overlay cleanly).
- **Supervisor mid-game join queue & commands:**
  - Maintain a FIFO queue `game.pending_pads: list[dict]` on `Game` (deduplicated by `key`, ignoring keys already in `game.session_players` or `game.dismissed_pads`).
  - **On `pad_join_pending` `{key, name, layout}`:**
    - Ignore if no `multi_profile` game is active, `key` is already in `game.session_players` / `game.dismissed_pads` / `game.pending_pads`, or `len(game.session_players) >= min(4, game.man.players)`.
    - **One-profile console (`len(game.mounted_profiles) < 2`):** No pause and no overlay—immediately assign the lowest free slot in `0..3` as **Guest** (`profile: None`), atomically update `session.json` (`generation += 1`), and send `{"event": "accept_pad", "key": key, "slot": slot}` right back to `couchmix-input` so the pad joins automatically as a Guest with `session.json` already updated before `event<slot>` appears.
    - **Multi-profile console (`len(game.mounted_profiles) >= 2`):** Append `{key, name, layout}` to `game.pending_pads`:
      - **While `running`:** Pause immediately with `game.pause_reason = "player_join"` and `game.pending_pad = game.pending_pads[0]`, running the normal pause path (`set_state("paused")` carrying `pause_reason`, `pending_pad`, and `pending_pads`, focus launcher, mute rumble, fade audio, freeze cgroup, flush playtime).
      - **While `launching`:** Keep queued; once the game maps and enters `running`, immediately pause into the `"player_join"` overlay for `game.pending_pads[0]` if free spots remain.
      - **While `paused` in the `"player_join"` overlay:** Keep queued behind the current `pending_pad` (e.g. two kids wake pads at once); once the current pad is assigned or dismissed, pop it and show the next queued pad if spots remain.
      - **While `paused` in normal Home (`pause_reason is None`):** Do not hijack Home; broadcast the updated `pending_pads` (so **Home → Players** lists waiting pads right away). When the user selects **Resume**, if `game.pending_pads` is non-empty and free spots remain, `resume()` intercepts before thawing, sets `pause_reason = "player_join"` and `pending_pad = game.pending_pads[0]`, and broadcasts `state: "paused"` so RoomGlass enters the `"overlay"` look, drains the queue, and then resumes.
  - **On `pad_join_cancelled` `{key}`:** Remove `key` from `game.pending_pads`. If `game.pause_reason == "player_join"` and `game.pending_pad["key"] == key`, advance to the next queued pad (if any and spots remain) or clear `pause_reason`/`pending_pad` and call `resume()`.
  - **`assign_player` `{key, profile}`:** Valid while paused on a `multi_profile` game. Verifies `key` is in `game.pending_pads` or is a currently connected unassigned/dismissed pad (from **Home → Players**), `profile` is `None` or in `game.mounted_profiles` and unused in `game.session_players`, and `len(game.session_players) < min(4, game.man.players)`. Picks the lowest free slot in `0..3` (unused in `game.session_players`), removes `key` from `game.pending_pads` (and `game.dismissed_pads`), appends the player, credits `mark_started` for the new profile (playtime was already flushed at pause, so the newcomer never receives retroactive playtime), atomically replaces `session.json` (`generation += 1`), sends `{"event": "accept_pad", "key": key, "slot": slot}` to `couchmix-input` (which moves it into `game_slots`, lights its player LED, creates its `VirtualPad` clone, and replies `pad_accepted`), and waits briefly via `pad_there` for `event<slot>`. If triggered from the `"player_join"` overlay: advance to the next entry in `game.pending_pads` if spots remain, otherwise clear `game.pending_pads` (if full), clear `pause_reason`/`pending_pad`, and call `resume()`. If triggered from **Home → Players**, stay paused in Home.
  - **`dismiss_pad_join` `{key}`:** Removes `key` from `game.pending_pads` and adds `key` to `game.dismissed_pads`. If another pad is waiting in `game.pending_pads` and spots remain, advance `game.pending_pad = game.pending_pads[0]` and stay in the overlay; otherwise clear `pause_reason`/`pending_pad` and call `resume()`. Dismissed pads stay out of `game_slots` and never auto-prompt again during this run, but remain selectable via **Home → Players**.
  - Pressing **Home** while the mid-game overlay is open clears `pause_reason` (transitioning to normal paused Home) while keeping `game.pending_pads` queued (accessible in **Home → Players** and shown on **Resume**).

### 6. Playtime, profile safety, parental controls & privacy

- **Two distinct profile concepts on `Game`:**
  - `game.profile = store.active` — the RoomGlass console session context (keeps `parental.py:297` `can_resume`, `Play once`, and profile-switch-while-paused rules unchanged, even when P1 in the game is another profile).
  - `game.primary_save_profile` — lowest-slot non-null profile at launch (or `None` if all Guests), backing `/save`.
  - `game.mounted_profiles` — tuple of all profile IDs mounted at launch (≤ 8).
  - `game.session_profiles` — ordered list of distinct non-null profile IDs actually participating in the session (updated on mid-game join).
- **Playtime & history:** `mark_started` and `add_playtime` credit **only** `game.session_profiles` (inside one SQLite transaction). A profile created *after* launch is not in `mounted_profiles` and becomes available on the next launch.
- **`delete_profile` protection:** Pass `locked_profiles = set(game.mounted_profiles) | {game.profile}` (when a game is running/paused) into `Store.profile_command`. Deleting any locked profile returns `{"ok": False, "error": "game"}` so a running jail never holds a bind mount to a deleted directory.
- **`set_profile` while paused:** Unchanged—refused with `error: "game"`; RoomGlass asks to close the paused game first. `edit_profile` stays allowed and takes effect on the next launch.
- **`clear_shared_save`:** Added to `LIBRARY_COMMANDS` and `LIBRARY_MUTATIONS`; denied while restricted under parental controls, while updating, while downloading, or while the game is running/paused.
- **Parental controls:** Console-wide rules stay unchanged ([PARENTAL-CONTROLS-PLAN.md](PARENTAL-CONTROLS-PLAN.md)): no per-profile PINs; anyone can pick any avatar without a PIN. `parental_play_once` accepts optional `players`, keeps `internet = False`, binds the one-run exception to `store.active` and `(id, tag, asset_id)`, and expires on exit/profile-switch/sleep/restart. `status` omits `session_players`, `pending_pad`, and `pending_pads` when the game is hidden under restrictions.
- **Privacy & UI disclosures:**
  - **Online games (`internet == True`):** Show a clear disclosure on Game Info / parental approval (that participating profile names are visible to the game) and a quiet hint on `SessionPlayers` when launching with internet enabled (*"Online game — selected profile names are shared with this game. Pick Guest to stay anonymous."*).
  - **Cached names in `/shared` after `delete_profile`:** In the delete-profile confirmation dialog, disclose that shared leaderboards in multiplayer games may keep showing the deleted name until **Clear shared data** is run on those games.
  - **Telemetry (`console/reporter/`):** Never log profile display names in supervisor `events.jsonl` or reporter bundles—log only opaque `profile_id`s or `player_count`.

### 7. RoomGlass UI: Avatar-grid picker & mid-game overlay (`launcher/`)

- **Visual design (`launcher/qml/SessionPlayers.qml` + `launcher/couchmix_launcher/session_players.py`):**
  - Avatar grid modeled on [WhosPlaying.qml](../launcher/qml/WhosPlaying.qml), with a final **Guest** tile always available.
  - **Every connected controller** (all connected pads in slots `0..3`, even when `len(pads) > min(4, game.players)`) gets its own colored **P1–P4 cursor ring / badge** moving simultaneously across the grid using `self.press_key` / `self.press_slot` from `couchmix-input`. That way an idle spare controller sitting on the table can never shut out a real player’s controller on a 2-player game.
  - **Joining & locking:** Up to `max_players = min(4, game.players)` pads may lock in. Each player moves their cursor to an avatar (or **Guest**) and presses **A** to lock in; a locked profile avatar cannot be picked by another pad (shows the owning `P1`–`P4` badge), while **Guest** accepts any number of pads. Once `max_players` pads are locked in, additional cursors cannot lock in (showing a brief *"Full (2/2 players)"* hint until someone unlocks with **B**). Pressing **B** on a locked pad unlocks its choice; pressing **B** when unlocked cancels (pre-launch) or dismisses (mid-game).
  - **Defaults & pad affinity:** Persist soft per-controller preferences `pad_profiles` (`{pad_key: profile_id}`) in `library_settings` on confirmed launch/join. On open, each pad’s cursor starts on its last-used profile (if still present and free; otherwise an unused profile or **Guest**).
  - **Pre-launch screen (full-screen page):**
    - Opens automatically on **Play** (and `Play once`) whenever `rec.get("multi_profile")` is true and `len(self.profiles) >= 2`—**even when only 1 controller is connected**.
    - **One-press solo launch:** When only **1 controller** is connected, pressing **A** on the highlighted avatar (or **Guest**) **launches immediately**—one extra press total, no separate **Start** confirmation needed. If a second player wakes a controller while the screen is open, its cursor appears live and the screen switches seamlessly to the multi-pad lock-in flow; if they wake a controller *after* launch, the mid-game overlay catches them.
    - **Multi-pad launch (2+ connected controllers):** Shows a bottom strip with connected pads (`P1`, `P2`, …) and a **"Press a button on another controller to join"** hint while `len(pads) < 4`. **Start** activates once at least one pad has locked in and auto-focuses once either all connected pads or `max_players` pads have locked in (and can be triggered via **Start** or **A** on the Start button). Launching sends `{slot, key, profile}` for the locked-in pads only; unlocked spare pads stay out of `game_slots` (available later in **Home → Players** if spots remain). If the supervisor replies `pads_changed`, stay on the grid with updated pads and a brief toast.
    - Cancelling with **B** returns cleanly (revoking any `parental_play_once` token via `parental_end`).
  - **Mid-game join overlay (dimmed panel over paused game):**
    - Uses a new launcher look `"overlay"` in [console.py:771](../launcher/couchmix_launcher/console.py) and [Main.qml](../launcher/qml/Main.qml) that skips `pageBackground`, `TopBar`, and `content`, rendering only a semi-transparent dark scrim + centered **Who’s playing?** modal panel over the paused game’s frozen last frame (relying on the existing 8-bit alpha `QQuickView` with `QColor(0, 0, 0, 0)` at [app.py:113-119](../launcher/couchmix_launcher/app.py)).
    - Shows already-joined players as locked badges and displays the head queued pad’s cursor (`pending_pad`, plus keyboard fallback for testing, and a subtle queue indicator if another pad is waiting behind it). Picking a profile or **Guest** calls `assign_player`; pressing **B** calls `dismiss_pad_join`; once the queue drains (or fills `max_players`), the overlay fades out and the game resumes cleanly without ever flashing Home.
    - **Hardware fallback:** The OPi6 spike (below) confirmed compositor visibility and zero Home flash under `labwc 0.8.3`; keep an opaque cover-art picker as the fallback only if a `WLR_RENDERER=gles2` GPU board shows 4K compositing regressions.
  - **Home → Players (while paused):**
    - When a `multi_profile` game is paused in normal Home (`"content"` look) and `len(self.profiles) >= 2`, offer **Players** on the paused game’s menu/card to open the full-screen picker showing locked existing players and allowing any queued, unassigned, or previously dismissed connected pad to join.
  - **GamePage shared data management:**
    - Show **Clear shared data** in [library_ui.py](../launcher/couchmix_launcher/library_ui.py) when `rec.get("has_shared_save")` is true (hidden when restricted), behind a `DESTRUCTIVE` confirmation dialog.

### 8. Web game contract (`window.couchmix`, dynamic updates)

Web games run in Electron ([console/web-runtime/](../console/web-runtime/)) with `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, and `COEP: require-corp`:

- **Exposure:** Installed **only** when `process.env.COUCHMIX_SESSION_FILE` is set and valid; omitted (`window.couchmix === undefined`) for non-`multi_profile` games and desktop browsers.
- **Synchronous boot + live mid-game updates:**
  - Main process parses `COUCHMIX_SESSION_FILE` before creating `BrowserWindow`; `preload.cjs` reads the initial snapshot once synchronously via `ipcRenderer.sendSync('couchmix:session')` so `window.couchmix.players` is ready before the first page script runs.
  - Main process watches `/run/couchmix/session` via `fs.watch` **and** runs a synchronous generation check inside `pads.cjs` right before emitting any new pad event. That guarantees **strict event ordering**: `storage.cjs` updates its allowed-profile set → `window.couchmix.players` updates and `playerschange` fires → `gamepadconnected` fires for `navigator.getGamepads()[slot]`.
- **Frozen page-world API (leaking zero `ipcRenderer`, `Event`, or Node objects):**
  ```ts
  interface CouchmixAPI {
    readonly version: 1
    readonly generation: number           // increments on mid-game joins
    readonly primaryProfile: string | null
    readonly players: ReadonlyArray<{
      readonly slot: number               // 0..3, matches navigator.getGamepads()[slot]
      readonly kind: "profile" | "guest"
      readonly id: string | null
      readonly name: string
      readonly avatar: string | null      // lowercase slug, e.g. "fox"
      readonly avatarIndex: number | null
      readonly avatarUrl: string | null   // "/__couchmix/avatars/fox.png" or null
    }>
    avatarUrl(slug: string): string | null
    addEventListener(type: "playerschange", listener: () => void): void
    removeEventListener(type: "playerschange", listener: () => void): void
    readonly storage: {
      readonly shared: CouchmixStorageArea
      forProfile(profileId: string): CouchmixStorageArea | null
      forSlot(slot: number): CouchmixStorageArea | null
    }
  }

  interface CouchmixStorageArea {
    get(key: string): Promise<string | null>
    set(key: string, value: string): Promise<void>
    delete(key: string): Promise<void>
    keys(): Promise<string[]>
    clear(): Promise<void>
  }
  ```
- **Same-origin avatars under COEP (`server.cjs`):**
  - Serve `GET`/`HEAD` `/__couchmix/avatars/<slug>.png` from `/run/couchmix/avatars/<slug>.png` with `Content-Type: image/png`, `Cross-Origin-Resource-Policy: same-origin`, `Cross-Origin-Embedder-Policy: require-corp`, `Cross-Origin-Opener-Policy: same-origin`, `X-Content-Type-Options: nosniff`. Validate `<slug>` against `/^[a-z0-9_-]{1,32}$/`, use `O_NOFOLLOW`, return `404` when absent.
- **Main-process KV storage (`storage.cjs`):**
  - Scope `"shared"` → `/shared/kv/`; scope `profileId` → `/saves/<profileId>/kv/` **only** when `profileId` is currently in `session.json.players` (enforcing least privilege in the web sandbox even though all `/saves/<pid>` dirs are pre-mounted in the jail; refreshes dynamically when a player joins mid-game).
  - **Symmetry with solo play:** `storage.forSlot(0)` writes to `/saves/<p0>/kv/` (the exact host dir of that profile), so P2’s data saved during a 2P race is read seamlessly when P2 plays solo as P1 tomorrow. Legacy `localStorage`/`IndexedDB` in `/save/webdata` stays untouched.
  - **Crash-safe format & hard bounds:** One file per key named `<sha256(key)>.json` containing `{"k": key, "v": value}`, written atomically (`.tmp-<random>` + `rename`) via a per-`(scope, key)` promise queue drained cleanly in `shutdown()`. Enforce in main process: `event.senderFrame === contents.mainFrame`, mounted-session scope allowlist, key `1..256` UTF-8 bytes (no `\0`), value string `<= 4 MiB` UTF-8, max `1,024` keys and `64 MiB` total bytes per area.

---

## Phased implementation plan

### Phase 1 — Native Core, Mid-Game Gating, Dev CLI & Native Time-Trial Sample

**Scope:** Build and verify the entire console backend, native jail contract, mid-game pad gating, `couchmix run --players`, and a working native sample game before touching the web runtime or RoomGlass UI.

**Files to add / modify:**
- `console/library/avatars.py` *(new)* — canonical 32-item `AVATAR_SLUGS` tuple + helper.
- [console/runner/manifest.py](../console/runner/manifest.py) — parse/validate `multi_profile` (bool, requires `players >= 2`), reject top-level `__couchmix` in web packages with `multi_profile`.
- [console/library/registry.py](../console/library/registry.py), [console/library/catalog.py](../console/library/catalog.py), [console/library/itch_catalog.py](../console/library/itch_catalog.py) — carry `multi_profile`.
- [console/library/store.py](../console/library/store.py) — `multi_profile` DB column + `reconcile()` backfill; `shared_save_dir(gid)` (`saves/_shared/...`); `clear_shared_save(gid)`; preserve `_shared` on `remove(gid)`; `has_shared_save` / `shared_save_bytes` / `multi_profile` in `summary()`; multi-profile `played(...)`; block `delete_profile` for any profile in `locked_profiles`; `pad_profiles` JSON preference helpers in `library_settings`.
- [console/runner/saves.py](../console/runner/saves.py) — `MultiSaveWatch` with labeled per-root polling, combined `total`, per-root 256 MiB reserve enforcement, fault-tolerant `sync()`, and per-target change reporting (`profiles`, `shared`).
- [console/runner/jail.py](../console/runner/jail.py) — support `shared_save_dir`, `player_saves` (all `mounted_profiles`), writable ephemeral tmpfs `/save` when `save_dir is None` on multi-profile all-Guest launches, read-only session dir (`--ro-bind <dir> /run/couchmix/session` after `--tmpfs /run`), `--ro-bind-try <avatars_dir> /run/couchmix/avatars`, and `COUCHMIX_SHARED_SAVE_DIR` / `COUCHMIX_SESSION_FILE`; clean up `<host_session_dir>` in `release()`.
- [console/input/couchmix_input.py](../console/input/couchmix_input.py) — handle `assigned_slots`, `gate_new_pads`, and `max_players` from supervisor `state`; hold brand-new pads across all `GAME_OWNS_SLOTS` states (`launching`, `running`, `paused`) in `pending_pads` (without `make_virtual`) and emit `pad_join_pending` / `pad_join_cancelled`; handle `accept_pad {key, slot}` (creating `VirtualPad`, lighting player LED, replying `pad_accepted`).
- [console/supervisor/couchmix_supervisor.py](../console/supervisor/couchmix_supervisor.py), [console/supervisor/library_service.py](../console/supervisor/library_service.py), [console/supervisor/parental.py](../console/supervisor/parental.py) — validate `players` + pad-key matching (`pads_changed`) on `launch` and `parental_play_once`; when `players` is omitted, include all connected pads up to `min(4, man.players)` (first as `store.active`, rest as Guests); auto-accept mid-game pads as Guests without pausing on 1-profile consoles; maintain FIFO `pending_pads` queue across `launching`/`running`/`paused` and intercept `resume()` to show the overlay for pads queued while paused; implement `pad_join_pending`, `pad_join_cancelled`, `assign_player`, `dismiss_pad_join`, `clear_shared_save`, and `set_pad_profiles`; emit per-target `saved` events (`profiles`, `shared`); credit history/playtime to `session_profiles` only; enforce `delete_profile` lock across `mounted_profiles | {game.profile}`; scrub hidden fields in `status`.
- [dev/couchmix-dev](../dev/couchmix-dev), [console/supervisor/dev_agent.py](../console/supervisor/dev_agent.py) — add `--players <spec>` (e.g., `1:chris,2:leo` or `1:default,2:guest`) and `--reset-shared-save` to `couchmix run` / `couchmix dev` so Phase 1 is directly playtestable on a console without the RoomGlass picker.
- `console/carts/time-trial/` *(new, wired into [console/carts/Makefile](../console/carts/Makefile))* — tiny SDL3 native sample game (`"players": 4, "multi_profile": true`) where players complete a quick lap, see their avatar + name per pad, write lap records to `/shared/records.json` and per-player preferences to `/saves/<id>/prefs.json`, handle Guests, and re-read `COUCHMIX_SESSION_FILE` when a pad joins mid-game.

**Exit criteria:**
- `python3 scripts/test.py runner-py console input dev` passes, including real `bwrap` tests covering multi-profile launch, all-Guest launch, pad-key mismatch rejection, mid-game join atomic `session.json` update before pad release, per-target `saved` events, and playtime attribution.
- Native `time-trial` cart runs via `couchmix run --players ...` on a dev console or sim.

---

### Phase 2 — RoomGlass Avatar-Grid Picker & Mid-Game Overlay (`launcher/`)

**Scope:** Build the Switch-style avatar-grid picker (pre-launch + mid-game transparent overlay + Home → Players), per-target save status, and privacy disclosures.

**Hardware spike · 2026-12-17 (Orange Pi 6, `0512e548b00b`, `labwc 0.8.3`, `PySide6 6.8.2.1`):**
Verified on an isolated headless `labwc -C /etc/xdg/labwc` session with a real jailed `couchmix-game` (`wlproxy` + `bwrap` + `systemd-run --user --scope` + `cgroup.freeze=1`) and a fullscreen `QQuickView` configured identically to [app.py:111-122](../launcher/couchmix_launcher/app.py) (`setAlphaBufferSize(8)`, `QColor(0, 0, 0, 0)` + `Gate`):
1. **Paused frame stays visible — PASS:** Under `labwc 0.8.3`, both `QT_QUICK_BACKEND=software` and Qt GL (`llvmpipe`) composite the frozen fullscreen `couchmix-game` cleanly behind the transparent fullscreen `couchmix-launcher` at **1920×1080** and **3840×2160** (bright game quadrants `[255, 0, 255]` dimmed to `[115, 0, 115]` behind a 55% black scrim with the modal panel crisp on top; frozen progress bar remained motionless until thaw and resumed cleanly).
2. **No Home flash on entry or exit — PASS:** Because the launcher freezes on a transparent `"clear"` frame behind a running game, even focusing `couchmix-launcher` *before* `Gate.open()` and before setting `look = "overlay"` produced **0 Home-color pixels** on entry, mid-fade, and exit (`"overlay"` → `"clear"` → focus game → thaw), with `0` hidden frames while `Gate` was closed.
3. **4K blend smoothness — PASS on CPU software; GPU re-check pending:** This OPi6 bringup image (`7.0.14-couchmix-opi6`) currently blacklists `panthor` (`WLR_RENDERER=pixman`, `LIBGL_ALWAYS_SOFTWARE=1`, no DRM render node, no HDMI attached). Even in pure CPU software rendering (`pixman` + `QT_QUICK_BACKEND=software`), a 500 ms fade ran steadily at `p50 = 22.8 ms` (`max = 23.4 ms`) at 1080p and `p50 = 33.2 ms` (`p95 = 34.0 ms`, `max = 40.4 ms`) at 4K (and `p50 = 30.0 ms`, `max = 36.9 ms` at 4K under `llvmpipe`). **Action:** Proceed with the transparent `"overlay"` look as the primary mid-game UI, and run a quick `WLR_RENDERER=gles2` 4K spot-check on a GPU-accelerated board (ROCK 5C / Pi 5 / OPi6 once Panthor is active) to confirm 60 fps GPU blending and check for any first-frame shader hitch on `Gate.open()`; keep the opaque cover-art picker as the fallback only if GPU `gles2` compositing regresses.

**Files to add / modify:**
- `launcher/couchmix_launcher/session_players.py` *(new)* — pure state machine for the avatar-grid picker (pre-launch, mid-game overlay, and Home → Players modes; colored P1–P4 cursors; pad-key binding; last-used profile defaults; taken-avatar locking; Guest tile; simultaneous per-pad navigation + keyboard fallback; live pad hotplug; `pads_changed` recovery).
- `launcher/qml/SessionPlayers.qml` *(new)* — avatar grid with multi-cursor P1–P4 badges, Guest tile, "Press a button on another controller to join" strip (pre-launch), and dimmed centered panel variant (`overlay` mode).
- [launcher/qml/Main.qml](../launcher/qml/Main.qml), [launcher/couchmix_launcher/backend.py](../launcher/couchmix_launcher/backend.py), [launcher/couchmix_launcher/navigation.py](../launcher/couchmix_launcher/navigation.py) — add `"overlay"` look (omitting `pageBackground`/`TopBar`/`content`), `"session_players"` screen, and `sessionPlayers` view property.
- [launcher/couchmix_launcher/console.py](../launcher/couchmix_launcher/console.py), [launcher/couchmix_launcher/library_ui.py](../launcher/couchmix_launcher/library_ui.py) — route `start_play` and `Play once` through `SessionPlayers` whenever `multi_profile && len(profiles) >= 2`; handle `pause_reason == "player_join"` overlay entry/dismissal and **Home → Players** while paused; fix `on_saved()` to respect per-target `profiles` and `shared`; add **Clear shared data** action + destructive confirmation; add online profile-name disclosure and delete-profile shared-leaderboard disclosure; persist soft `pad_profiles` preferences.
- [launcher/tests/test_profiles_ui.py](../launcher/tests/test_profiles_ui.py) + new `launcher/tests/test_session_players_ui.py` — avatar parity test (`AVATARS` vs `AVATAR_SLUGS` vs PNGs) and full headless Qt + real supervisor controller tests.

**Exit criteria:**
- `python3 scripts/test.py launcher` passes.
- Real couch playtest with native `time-trial` confirms pre-launch 1-pad and 2-pad launches, sleeping-pad mid-game join overlay, B dismissal + Home → Players rejoin, and solo follow-up run by P2.

---

### Phase 3 — Web Runtime Bridge (`window.couchmix`), Web Time-Trial Sample & `web-runtime-v2`

**Scope:** Ship full web-game parity (including live `playerschange` on mid-game join) after the native couch UX is proven, and before announcing the feature.

**Files to add / modify:**
- `console/web-runtime/session.cjs` *(new)* — load, validate, and watch `COUCHMIX_SESSION_FILE` (`fs.watch` + synchronous `refresh()` helper called from `pads.cjs` before pad connect events); maintain frozen renderer snapshot, monotonic `generation`, mounted session-profile allowlist, and valid avatar slug set.
- `console/web-runtime/storage.cjs` *(new)* — atomic SHA-256-keyed KV store (`/shared/kv/`, `/saves/<id>/kv/`), per-key write serialization queue, strict `mainFrame`/session-scope/size/count bounds, clean `drain()` on shutdown.
- [console/web-runtime/server.cjs](../console/web-runtime/server.cjs) — serve `/__couchmix/avatars/<slug>.png` from `/run/couchmix/avatars/` with strict slug validation, `O_NOFOLLOW`, and same-origin COEP/CORP headers.
- [console/web-runtime/pads.cjs](../console/web-runtime/pads.cjs) — call `session.refresh()` before forwarding a newly connected pad to the renderer so `playerschange` always precedes `gamepadconnected`.
- [console/web-runtime/main.cjs](../console/web-runtime/main.cjs) & [console/web-runtime/preload.cjs](../console/web-runtime/preload.cjs) — wire `session.cjs` + `storage.cjs` when `COUCHMIX_SESSION_FILE` is set; expose deeply frozen `window.couchmix` with `addEventListener("playerschange", ...)` / `removeEventListener`; drain storage queue in `shutdown()`.
- [console/web-runtime/build.py](../console/web-runtime/build.py) — bundle `session.cjs` and `storage.cjs` into `resources/app/`.
- [console/library/web_runtime.py](../console/library/web_runtime.py) — add `resources/app/session.cjs` and `resources/app/storage.cjs` to `REQUIRED` when cutting `web-runtime-v2`.
- `console/web-runtime/tests/` & `console/web-runtime/probe/` — Node unit tests (`session.test.cjs`, `storage.test.cjs`, `server.test.cjs` avatar tests) plus Electron `xvfb-run` integration tests covering boot sync, mid-game `playerschange` → `gamepadconnected` ordering, COEP `<canvas>` avatar draw, all-Guest tmpfs `/save`, cross-session solo/2P storage symmetry, and IPC fuzz/bounds rejection.
- `console/carts/time-trial-web/` *(new)* — matching minimal web time-trial game using `window.couchmix`, `playerschange`, `avatarUrl`, `couchmix.storage.shared`, and `couchmix.storage.forSlot(slot)` with graceful desktop fallback.

**Release sequence (follows [console/web-runtime/README.md](../console/web-runtime/README.md)):**
1. Land runtime code, web sample, and offline Node/Electron tests (keep `web-runtime-v1` pin until native workflow builds complete).
2. Dispatch `.github/workflows/web-runtime.yml` on `main` (dry run) for `arm64` and `amd64` artifacts; run the board probe.
3. Run `python3 console/web-runtime/release.py --run <RUN_ID>`, bump [console/runner/web_runtime_pins.py](../console/runner/web_runtime_pins.py) to `web-runtime-v2` (and `REQUIRED` in `web_runtime.py`), land, and publish the workflow run.

**Exit criteria:**
- `node --test console/web-runtime/tests/*.test.cjs` and Electron `xvfb-run` tests pass.
- Web `time-trial-web` passes full couch playtest (pre-launch 2P, mid-game join overlay, solo P2 follow-up).

---

### Phase 4 — Developer Kit Polish & Documentation

**Scope:** Complete CLI packaging checks and publish developer/user documentation once both native and web runtimes are proven.

**Files to modify / add:**
- [dev/kit/pack.py](../dev/kit/pack.py), [dev/kit/catalog.py](../dev/kit/catalog.py), [dev/tests/](../dev/tests/) — package validation for `multi_profile` and web `__couchmix` reservation; tests for `couchmix check`, `pack`, `run --players`, and `--reset-shared-save`.
- [sites/developer.couchmix.gg/src/content/docs/reference/manifest.md](../sites/developer.couchmix.gg/src/content/docs/reference/manifest.md), [storage.md](../sites/developer.couchmix.gg/src/content/docs/reference/storage.md), [controllers.md](../sites/developer.couchmix.gg/src/content/docs/reference/controllers.md), [build/web.md](../sites/developer.couchmix.gg/src/content/docs/build/web.md), plus a new `sites/developer.couchmix.gg/src/content/docs/build/multi-profile.md` guide covering native C/SDL3 and web racing-leaderboard patterns, mid-game joins, Guests, and desktop fallback.
- [launcher/README.md](../launcher/README.md) & [dev/README.md](../dev/README.md) — document the avatar-grid picker, mid-game join overlay, **Home → Players**, **Clear shared data**, and `--players` / `--reset-shared-save`.

**Exit criteria:**
- Full test suite and developer site build pass cleanly.

---

## Security & privacy invariants checklist

- [ ] **Opt-in isolation:** Games without `"multi_profile": true` never receive `/shared`, `/saves/<id>`, `COUCHMIX_SESSION_FILE`, `/run/couchmix/avatars`, `gate_new_pads`, or `window.couchmix`.
- [ ] **Same-game save scope:** Pre-mounted `/saves/<pid>` directories belong strictly to the launched game (`saves/<pid>/<source>/<slug>`), never other games; `session.json` and `window.couchmix.players` disclose **only** profiles participating in the session.
- [ ] **Pad-key integrity:** Supervisor rejects any RoomGlass launch whose `{slot, key}` no longer matches `self.slots` (`pads_changed`) and gates new mid-game pads in `couchmix-input` until assigned via `assign_player`.
- [ ] **Paused session integrity:** `delete_profile` fails closed (`error: "game"`) for every profile in `mounted_profiles | {game.profile}` while a game is running or paused; existing players cannot swap profiles mid-run.
- [ ] **All-Guest sandbox safety:** When all players are Guests, `/save` is a writable ephemeral tmpfs (never read-only and never attached to any profile’s real save directory).
- [ ] **Web sandbox integrity:** `preload.cjs` leaks no `ipcRenderer`, `Event`, or Node globals; `storage.cjs` enforces `event.senderFrame === contents.mainFrame`, active session-profile allowlist (updated dynamically on mid-game join), UTF-8 key/value bounds, and key/area quotas; `server.cjs` validates avatar slugs strictly and never follows symlinks.
- [ ] **Parental controls & disclosures:** `clear_shared_save` is denied while restricted; `Play once` keeps `internet=False` and revokes its token on cancel; hidden games scrub `session_players`, `pending_pad`, and `pending_pads` from `status`; online profile-name visibility and delete-profile shared-leaderboard persistence are disclosed in RoomGlass.
- [ ] **No PII in telemetry:** Profile display names never enter supervisor `events.jsonl` or `couchmix-reporter` bundles.

---

## Acceptance tests

- **Manifest & backward compatibility:**
  - Existing games without `multi_profile` launch identically with only `/save`, no `/shared`, no `COUCHMIX_SESSION_FILE`, no mid-game pad gating, and `window.couchmix === undefined`.
  - `"multi_profile": true` with `"players": 1`, non-boolean `multi_profile`, and web packages containing top-level `__couchmix/` are rejected with clear errors by `manifest.load_tree` and `couchmix check`.
- **Avatar parity:**
  - Unit test confirms `console/library/avatars.py` (`AVATAR_SLUGS`), `launcher/couchmix_launcher/profiles.py` (`AVATARS`), and `launcher/assets/avatars/*.png` match 1:1 in order and count.
- **Native multi-profile, 1-profile default, pad-key safety & mid-game queue (real `bwrap`):**
  - On a **1-profile console** (or `couchmix run` without `--players`) with 2 connected pads: verify launching without `players` includes both pads (slot 0 as `store.active`, slot 1 as Guest), and connecting a 3rd pad mid-game auto-assigns it as Guest with no pause/overlay while still updating `session.json` before `event2` appears.
  - Launch with Leo on slot 0 (even while Chris is `store.active`) and Guest on slot 1 on a 3-profile console (Sam not playing). Verify `store.active` stays Chris, `/save` maps to Leo’s save dir, `session.json` lists Leo and Guest only (`generation: 1`, `primary_profile: leo`), and Chris is not credited with playtime.
  - Simulate a pad drop/swap before `launch` arrives: verify supervisor rejects with `pads_changed` and refuses to start.
  - Connect a new pad mid-game while `running` for Chris: verify `couchmix-input` holds its virtual pad back until `assign_player`, supervisor pauses with `pause_reason: "player_join"`, flushes Leo’s prior playtime, atomically updates `session.json` (`generation: 2`) **before** publishing `event2` and thawing, and credits Chris playtime only from join onward.
  - Connect **two** new pads while `paused` (both in Home and while an overlay is already open): verify neither receives a virtual pad early, both queue in FIFO order, choosing **Resume** from Home opens the overlay for the first queued pad, and assigning/dismissing advances cleanly to the second queued pad before thawing.
  - Dismiss a pad with **B** (`dismiss_pad_join`): verify it gets no virtual pad and does not re-trigger the overlay on reconnect/activity, then assign it via **Home → Players** while paused and verify it joins cleanly.
  - Launch an all-Guest session (`players: [{slot: 0, profile: null}]`): verify `/save` is writable ephemeral tmpfs, `/shared` is durable, and no profile gets `play_count` or `playtime_s`.
- **Per-target `saved` events, durability & lifecycle:**
  - Write only to `/shared` → verify `saved` emits `profiles: [], shared: true` and RoomGlass updates `has_shared_save` without falsely setting `has_save=True` on the active profile.
  - Write only to P2’s `/saves/<leo>` → verify `saved` emits `profiles: [leo], shared: false` and RoomGlass does not mark Chris’s profile as having a save.
  - Verify growth below the 256 MiB reserve in `/shared` or any `/saves/<pid>` triggers `disk_full`.
  - Pause a multi-profile game: verify `delete_profile` fails with `error: "game"` for every mounted profile; test *Clear save data* (active only), *Clear shared data* (`/shared` only; denied while running or restricted), and *Uninstall* (keeps per-profile and `_shared` saves while retiring `/data`).
- **RoomGlass picker & overlay (headless Qt + real supervisor + GPU `gles2` spot-check):**
  - Single-profile console or non-`multi_profile` game skips `SessionPlayers` and launches immediately (with all connected pads up to `min(4, man.players)`).
  - `multi_profile` game on a 2+ profile console with **1 pad connected** opens full-screen `SessionPlayers` (showing the "press a button to join" hint): pressing **A** on the highlighted avatar launches immediately in a single press; waking Pad 2 before pressing **A** adds a second colored cursor live and switches to the multi-pad lock-in + Start flow.
  - On a **2-player game with 3 pads connected**, verify all 3 pads receive cursors, any 2 can lock in (even pads 1 and 3 while pad 2 sits untouched), the 3rd cursor is blocked with a full indicator until someone unlocks with **B**, and launching sends only the 2 locked-in pads.
  - With 2+ pads on the avatar grid: pads move independently, locking an avatar prevents another pad from taking it, Guest accepts multiple pads, P1 can pick a profile other than `store.active`, and repeat launch pre-positions each pad on its last-used profile.
  - Mid-game `pause_reason: "player_join"` switches directly to `look = "overlay"` without flashing Home, shows already-joined players locked and the head queued pad’s cursor, drains multiple queued pads sequentially, and fades back into the game on the last pick or **B**.
  - Approve **Play once** under parental controls on a `multi_profile` game: cancelling on `SessionPlayers` revokes the token; confirming launches offline with the chosen players.
  - Verify online game disclosure appears on `SessionPlayers` when `internet` is on, and `delete_profile` dialog mentions shared leaderboards.
- **Web multi-profile & live `playerschange` (Node + Electron `xvfb-run`):**
  - Verify `window.couchmix` is deeply frozen, synchronously available at startup, and absent on non-`multi_profile` games.
  - Load `player.avatarUrl` and `couchmix.avatarUrl("fox")` onto `<canvas>` under `COEP: require-corp` without error or tainting.
  - Verify `storage.shared` and `storage.forSlot(0/1)` persist across relaunch; P2’s writes appear when P2 later launches solo as P1; `forSlot` on a Guest slot and `forProfile` on an unjoined profile return `null`; traversal keys (`"../evil"`), oversized values (`> 4 MiB`), and key-count overflow reject cleanly.
  - Simulate atomic `session.json` bump + new pad connect mid-run: verify `storage.forProfile(newId)` unlocks, `playerschange` fires with `generation: 2`, and `playerschange` arrives **before** `gamepadconnected`.
  - Verify all-Guest web launch succeeds (writable ephemeral `/save/webdata` + durable `storage.shared`).
- **Developer CLI & sample games:**
  - `couchmix run --players 1:chris,2:leo` and `--reset-shared-save` work against a sim/dev console with both `time-trial` (native) and `time-trial-web`.

---

## Verification

Run from the repository root:

```sh
python3 scripts/test.py dev runner-py console input system launcher
node --test console/web-runtime/tests/*.test.cjs
(cd sites/developer.couchmix.gg && npm ci && npm run build && python3 check_site.py)
```

For Phase 2 hardware verification (on a GPU-accelerated `WLR_RENDERER=gles2` board at 4K, e.g. ROCK 5C / Pi 5 / OPi6 once Panthor is enabled):
- Re-confirm 60 fps fade smoothness and zero first-frame hitch under hardware `gles2` compositing (compositor transparency and zero Home flash are already verified on OPi6 under `labwc 0.8.3` + `pixman`).

For Phase 3 web runtime packaging (on Linux with Xvfb or target board):

```sh
xvfb-run -a console/web-runtime/tests/pads.sh /tmp/runtime/electron
```

Report any skipped UI, Electron, or hardware coverage explicitly.
