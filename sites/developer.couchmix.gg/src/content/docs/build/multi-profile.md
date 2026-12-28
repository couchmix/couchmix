---
title: Multiplayer with profiles
description: Let each controller choose a local profile or Guest. Save individual settings and keep a shared leaderboard in a native or web game.
---

Suppose Chris and Leo race together. Chris uses steering assist, Leo
drives without it, and both want to see the fastest lap on each track.
Save steering assist in each player's personal save. Put lap records
in the game's shared save, keyed by track and profile ID. When Leo
plays solo tomorrow, the game can load his settings and show both times.

## Enable profile selection

In [couchmix.json](/docs/reference/manifest/), set `multi_profile` to
`true` and `players` to at least 2. The console can assign up to four
controllers. For a web game, replace `exec` with `"entry": "index.html"`.

```json title="couchmix.json"
{
  "games": {
    "hill-race": {
      "title": "Hill Race",
      "players": 4,
      "multi_profile": true,
      "exec": ["bin/hill-race"]
    }
  }
}
```

With one controller connected (or one external controller on a docked
handheld, where the built-in gamepad is suppressed while an external
controller is connected), **Play** starts the game with the active
console profile, or as a Guest if the console is set to **Guest**. With
several controllers and several profiles, **Play** opens **Who’s
playing?** Press **A** on each participating controller to choose an
available profile or **Guest**, then press **Start**. These choices leave
the active console profile unchanged. On a one-profile console the first
controller gets that profile, unless the console is set to **Guest**, and
other players join as Guests.

When a new controller connects and there's room, Couchmix holds it
until the player chooses a profile or Guest. The game may pause during
that choice. **B** skips the controller. Players can add it later from
**Home → Players**. Reconnecting an assigned controller keeps its
player. Switching an assigned player to a different profile requires
a new launch.

## Native games

Read the UTF-8 JSON file named by `COUCHMIX_SESSION_FILE` at launch.
The file is read-only. On a desktop without that variable, use the
game’s own player selection or temporary Guest slots.

| Field | Meaning |
| --- | --- |
| `version` | The file format, currently `1`. |
| `generation` | Starts at `1` and increases when a player joins. |
| `primary_profile` | The lowest-slot profile at launch or `null` for all Guests. This stays fixed. |
| `shared_save_dir` | `/shared`, also available as `COUCHMIX_SHARED_SAVE_DIR`. |
| `players` | An array of this session’s participants, including Guests. |

Each player has a zero-based `slot`, a `device` such as
`/dev/input/event2`, a `kind` of `profile` or `guest`, and a display
`name`. A profile also has an opaque `id`, an avatar slug such as
`fox` in `avatar`, an integer `avatar_index`, a PNG filename in
`avatar_path`, and a personal `save_dir`. Those five fields are
`null` for Guests. Allow for missing artwork.

In SDL3, open the controller from `SDL_EVENT_GAMEPAD_ADDED` and match
its path to `device`. Reopen the session file each time. Couchmix
replaces it atomically before the controller appears, so an old open
file can still refer to the previous generation.

```c
#include <SDL3/SDL.h>
#include <stdlib.h>

// Implement this callback with your game's JSON parser. Copy any
// player fields you need before the caller frees the JSON buffer.
bool join_from_json(const char *json, const char *device);

bool join_controller(SDL_Gamepad *pad) {
    const char *file = getenv("COUCHMIX_SESSION_FILE");
    const char *device = SDL_GetGamepadPath(pad);
    if (!file || !device) return false;
    char *json = SDL_LoadFile(file, NULL);
    if (!json) return false;
    bool joined = join_from_json(json, device);
    SDL_free(json);
    return joined;
}
```

Have the callback check the version, find the matching player, and
attach their existing state on reconnect. Only write personal settings
when `save_dir` is present. When a player beats a time, update that
player's entry in memory and [replace the shared records file
atomically](/docs/reference/storage/#save-a-game). See the
[native time trial](https://github.com/couchmix/couchmix/tree/main/console/carts/time-trial)
for a complete game.

## Web games

Ordinary browsers leave `window.couchmix` undefined, and single-profile web
games receive `window.couchmix.hardware` without session fields. Check for
`window.couchmix?.players` before using the session API and fall back to
temporary players with the Gamepad API.

For opted-in games, `window.couchmix` provides `version`, `generation`,
`primaryProfile`, `players`, `avatarUrl`, `addEventListener`,
`removeEventListener`, and `storage` alongside `hardware`. Single-profile web
games only receive `window.couchmix.hardware`, so check
`window.couchmix?.players` before reading session state. Each player has
`slot`, `kind`, `id`, `name`, `avatar`, `avatarIndex` and `avatarUrl`. Match
`slot` to `Gamepad.index`. There may be gaps in slot numbers.

```js
const cm = window.couchmix
const racers = new Map()

function readPlayers() {
  for (const player of cm.players) {
    racers.set(player.slot, player)
  }
}

if (cm?.players) {
  readPlayers()
  cm.addEventListener("playerschange", readPlayers)
}
```

The bridge updates `cm.players` and fires `playerschange` before the
new player's `gamepadconnected` event. Read the new array in the
listener. To stop listening, call
`cm.removeEventListener("playerschange", readPlayers)`.

Use `player.avatarUrl` as an image source, or call `cm.avatarUrl("fox")`
for a previously saved slug. These same-origin URLs work on a canvas.
Use a placeholder if the URL is `null` or the image fails to load.

```js
// Call once per finisher and await completion before starting the next lap.
async function finish(slot, milliseconds, assist) {
  const player = racers.get(slot)
  if (!player?.id) return // Guest or desktop
  const prefs = cm.storage.forSlot(slot)
  await prefs.set("assist", JSON.stringify(assist))

  const scores = cm.storage.shared
  const key = "hill." + player.id
  const previous = await scores.get(key)
  if (previous === null || milliseconds < Number(previous)) {
    await scores.set(key, String(milliseconds))
  }
}
```

To display the leaderboard, read `await cm.storage.shared.keys()`,
select keys starting with `hill.`, load the times and sort numerically.
Use the profile ID after the prefix to look up current players. Catch
failed writes and let the race continue even if a record couldn't be saved.
See the [web time trial](https://github.com/couchmix/couchmix/tree/main/console/carts/time-trial-web)
for a working example.

- `storage.forSlot(slot)` and `storage.forProfile(id)` return the same
  personal area for a participant. They return `null` for Guests and
  unknown players. `storage.shared` is available even in an all-Guest game.
- Each area provides asynchronous `get(key)`, `set(key, value)`,
  `delete(key)`, `keys()` and `clear()`. A missing key reads as `null`.
- Use string keys of 1–256 UTF-8 bytes. Avoid slashes, backslashes,
  NUL and the keys `.` and `..`. String values can use up to 4 MiB
  each. Each area allows 1,024 keys and 64 MiB including JSON encoding.

## Protect player data

Use profile IDs for records. Names can change. A saved copy of a name
can remain on a shared leaderboard after the profile is deleted. Offer a
way to remove old scores and explain what you keep. Keep local profile
names off the network and out of logs.

Guests can play without a profile. Keep their personal settings in memory.
The [storage reference](/docs/reference/storage/#multi-profile-saves)
explains who owns `/save`, browser data and shared records.

## Test on a console

Use existing profile names or IDs. The [development kit](/docs/reference/cli/#play-a-local-build)
numbers controllers from 1 to 4. Run these playtests separately.

```sh
couchmix run --players 1:Chris,2:Leo
couchmix run --players 1:Leo
couchmix dev --players 1:Chris,2:guest
```

1. Set different preferences and record a time for each player.
2. Check that Leo still has his settings as player 1 and can see both times.
3. Confirm that the Guest has no personal save. Wake another controller
   during a race and check the join flow.

Omit `--players` for the active profile (or Guest) followed by Guests. With full
console access, use `--reset-shared-save` on `run` or `dev` to clear
the Local Dev game's shared records once before launch. Personal saves
stay intact.
