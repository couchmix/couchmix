---
title: Playtest on your console
description: Run couchmix dev to rebuild and restart the game on a paired console when you save. Use couchmix run for one session or couchmix push to keep a copy.
---

From your game folder, start a session on a [paired console](/docs/start/pair/).

```sh
couchmix dev
```

The kit builds on your computer, sends changed files over SSH, and starts
the game on the console. Save a source file and watch the terminal. Once the
build succeeds, the game restarts with your changes. If the build fails,
fix the error and save again.

For a [repository with several games](/docs/build/multiple-games/), you can
also run `couchmix dev --game pong` from the repository root.

On Linux, you can also [playtest with an AI agent](/docs/develop/ai-playtest/)
without pairing a console.

## With game development access

A [laptop approved for game development](/docs/start/pair/#game-development-only)
can run `dev`, `run` and `push` for any player. The console runs the build
in the game sandbox. The build command runs directly on the laptop, so
review it before trying someone else's project.

Local Dev games are visible during a session. If you and another developer
use the same slug, you update the same game. Saves and play history follow
the active profile by default, and a [Guest](/docs/reference/storage/#guests)
keeps neither. For [multi-profile games](/docs/build/multi-profile/#test-on-a-console),
`couchmix dev --players 1:Chris,2:Leo` selects the players for each restart.
Only the watch that started a playtest can restart it.
If another game is running, quit it on the TV first.

Switching profiles, putting the console to sleep or restarting it ends the
session. Run the command again to start a new one. A dropped connection
also ends the watch. The laptop keeps its approval.

Internet starts off even for games that request it. A parent can change
**Settings → System → Game development → Local Dev internet access** for each
game. The choice applies across edits and during a temporary unlock.
Turning off parental controls keeps the shared project's internet setting.
You can then change it from **Game info → Details** too.
A GitHub release of the same game needs its own approval.

## Control the session

Press these keys in the terminal running `couchmix dev`.

| Key | What it does |
| --- | --- |
| `r` | Rebuild and restart. With full access this also reconnects after a dropped connection. |
| `c` | Check the current files and print the game's entry point. |
| `p` | Save a PNG in `build/screenshots/`. |
| `h` | Press Home to pause the game and open the launcher. |
| `s` | Reset the active profile's save for this local game and restart. |
| `q` | Stop watching. The game can keep running on the console. |

Screenshots and save resets require full console access.
Both `s` and `couchmix run --reset-save` delete the current save.
The game starts fresh on that profile. Other profiles keep their saves.
Use `couchmix dev --reset-shared-save` to clear shared records once at
the start of a watch session. Later edits keep the new records.

## Run once or keep a build

Use `run` when you want to try a build without restarting on edits. Add
`--wait` (mutually exclusive with `--watch`) to wait for the game to exit and
print the post-playtest hardware summary (peak memory, detected graphics API,
and paired console tiers).

```sh
couchmix run
couchmix run --wait
```

The console dims a game after a while without input, and later pauses it.
That waits while `couchmix dev` or `couchmix run --wait` is connected, so a
test can play itself. After a plain `couchmix run`, it applies as usual.

Both `dev` and `run` also accept `--gpu-tier N`, `--cpu-tier N`, and
`--memory-max SIZE` (up to the console's own game memory limit) to test
lower-tier presets and tighter memory limits on a faster console without
altering the console's cached hardware profile. Overrides apply after manifest
compatibility checks so you can test tighter budgets without editing
`couchmix.json`.

Use `push` to leave a copy in the library for someone to play later. Add
`--launch` to start it right away.

```sh
couchmix push --launch
```

The build command gets `COUCHMIX_ARCH` from the console. It also gets
`COUCHMIX_BUILD_PROFILE=dev` for `dev` and `run`, or `release` for `push`.
All three use the same local game ID, such as `dev:pong`. The version
installed from GitHub has its own saves.

## When an edit doesn't show up

1. Press `r`. If the change appears, check that the file matches a `watch`
   pattern in [couchmix-dev.json](/docs/reference/config/).
2. Run `couchmix dev --verbose` to see how many files each sync sends.
   The kit skips files that Git ignores. Run `git check-ignore -v bin/game`
   in a Git checkout to see which rule excludes your executable.
3. Press `c` and compare the path with the file your build writes. Update
   [couchmix.json](/docs/reference/manifest/) if they differ.

If the game starts and then exits, [read the last run's log](/docs/develop/debug/).
