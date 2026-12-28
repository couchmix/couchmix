---
title: Saves, downloads and networking
description: Native games use /save for progress and /data for shared downloads. Multi-profile games also get personal saves and a shared area for family records.
---

Native games save player progress in `/save` and shared downloads in
`/data`. Web games use [browser storage](#web-saves). To save for several
players in one game, enable [multi-profile sessions](#multi-profile-saves).

[An itch.io demo and full game](/docs/publish/itch/) use the same saves for
each player. Keep save formats compatible and test a demo upgrade. Another
project, a GitHub version and a Local Dev copy each have their own storage.
Keep account credentials out of game files, saves and shared downloads.

## Web saves

Write progress to `localStorage` or IndexedDB at checkpoints during play.
The console keeps a separate browser profile for each game and player
profile. The game’s origin stays the same across launches and updates, so
the browser can read the previous save.

For example, save a level number and default to level 1 on the first launch.

```js
const level = Number(localStorage.getItem("level") ?? "1")

function saveLevel(nextLevel) {
  localStorage.setItem("level", String(nextLevel))
}
```

## Game folders

| Path | Contents and lifetime |
| --- | --- |
| `/app` | Read-only game files. This is the working directory. Updates replace these files. |
| `/save` | Progress and settings for the active profile, or the primary player in a multi-profile session. [Temporary for Guests](#guests). Also `$HOME` and `$COUCHMIX_SAVE_DIR`. |
| `/data` | Downloads for this game, shared across profiles. Also `$COUCHMIX_DATA_DIR`. |
| `/tmp` | Up to 256 MiB of temporary files for one launch. |
| `$XDG_CACHE_HOME` | Files the game can recreate, separate for each player profile. Temporary for Guests. |
| `$MESA_SHADER_CACHE_DIR` | Mesa’s shader cache for this game, shared across profiles. Leave this directory to the graphics driver. |
| `$COUCHMIX_SHADER_CACHE_DIR` | Shared engine shader cache (`/var/cache/shaders`) for native games, writable during both [`prepare_shaders`](/docs/reference/manifest/#shader-preparation) and play (for `VkPipelineCache`, SPIR-V, or program binaries). |

The console checks each mounted cache independently after exit and clears it
if it exceeds 128 MiB or 5,000 files and directories, so an oversized
`$XDG_CACHE_HOME` never wipes a healthy shared shader cache. Web games also
share Chromium’s WebGL2 GPU shader cache across profiles outside player saves
under the same per-cache limit, and games that declare
[`prepare_shaders`](/docs/reference/manifest/#shader-preparation) warm these
shared caches during installation. Uninstalling the game removes its caches.
Players can clear saves and downloads independently on the game page.
Check that downloaded files still exist before loading a save that refers to
them.

## Guests

Anyone can play as **Guest** instead of using a profile, in any game. When
only Guests are playing, `/save` starts empty, holds up to 64 MiB and
disappears on exit. That includes a web game's browser storage. Save as
usual, and handle a failed write. Downloads in `/data` and shared caches
are kept.

## Multi-profile saves

With [`multi_profile`](/docs/build/multi-profile/) enabled, each player
can use the same settings whether they play solo or join someone else.

| Purpose | Native | Web |
| --- | --- | --- |
| Personal progress | Each participant’s `save_dir` at `/saves/<id>` | `couchmix.storage.forSlot(slot)` or `forProfile(id)` |
| Shared records for this game on this console | `/shared` or `$COUCHMIX_SHARED_SAVE_DIR` | `couchmix.storage.shared` |
| Existing single-player data | `/save` | `localStorage` and IndexedDB |

The lowest controller slot with a profile at launch owns `/save` and
browser storage for the entire run. Joining later never changes that
choice. If everyone starts as a [Guest](#guests), both are temporary.
Guests have no personal `save_dir` or storage area. Shared records still
persist.

To support late joins, native games can reach the save folders of every
profile present at launch **for this game**. Read and write only the
participants’ folders listed in the session file. Web games can request
personal storage only for participants.

The console keeps personal saves and shared records through updates and
uninstalls. **Clear save data** removes the active profile’s save.
**Clear shared data** removes the shared records for everyone. Deleting a
profile leaves shared records intact, including any copied names or avatars.
**Clear downloaded data** affects `/data`, which also goes away on uninstall.

## Save a game

Write progress at checkpoints and when the player closes the game. A player
can pause the game at any time, including during a write. For a single save
file, write a temporary file beside the previous save, check that the write
and close succeeded, then rename it over the previous file. Couchmix syncs
the changes to disk once the files stop changing.

Updates, downgrades and [pre-releases](/docs/publish/updates/) use the same
saves. Include a format version so older builds can detect a newer save and
leave it intact.

### Which save will I see?

The game ID and the profile that owns the save determine which files appear in
`/save`. For a game with the slug `star-hop`, the source is part of the ID.

- `couchmix dev`, `run` and `push` use `dev:star-hop`. Two local projects
  with that slug share the same saves on a console.
- A release installed from a GitHub repository called `orbit/games` uses
  `github:orbit/games/star-hop`. Its saves are separate from Local Dev.

To test a first launch, switch the console to **Guest**. With full console
access you can also run `couchmix run --reset-save`. This deletes the
active profile’s Local Dev save. Other profiles, the GitHub install
and shared downloads keep their data.
Use `couchmix run --reset-shared-save` to clear only the Local Dev
game’s shared records.

## Disk space

Leave at least **256 MiB** free. Couchmix can stop a running game if its
saves, downloads or cache grow while free space is below that reserve.
The download folder can hold up to 100,000 files and directories combined.
Native saves have no fixed file count limit. The
[web storage API](/docs/build/multi-profile/#web-games) limits each
personal or shared area separately.

In a native game, call `statvfs` on `/data` before a large download. This
function returns the number of bytes available after the reserve, or zero
if the check fails.

```c
#include <stdint.h>
#include <sys/statvfs.h>

uint64_t download_budget(void) {
    struct statvfs fs;
    if (statvfs("/data", &fs) != 0) return 0;
    uint64_t available = (uint64_t)fs.f_bavail * fs.f_frsize;
    uint64_t reserve = 256ULL << 20;
    return available > reserve ? available - reserve : 0;
}
```

Allow room for temporary files and the extracted content. Free space can
change during a download, so handle a failed write even after this check.

## Internet access

Games start offline by default. Set `"internet": true` inside the game’s
[`couchmix.json` entry](/docs/reference/manifest/#game-fields) to request
access by default. Players can override this setting on the game page.

With access enabled, native games can make outbound TCP and UDP connections
to public IPv4 addresses and resolve domain names. Games cannot reach other
devices on the player’s LAN or accept unsolicited inbound connections.

Web games still follow browser rules for remote assets. The runtime uses
`Cross-Origin-Embedder-Policy: require-corp`. A remote server must allow
the request through CORS or a suitable `Cross-Origin-Resource-Policy`
header. Bundle assets with your game when you need them for offline play.

Try a playtest with access turned off. Then turn it on and press **Home**
during a download. On resume, check that a timed-out request can retry or
cancel without losing the player’s save.
