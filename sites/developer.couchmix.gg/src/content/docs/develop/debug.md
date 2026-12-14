---
title: Debug a game
description: Run couchmix logs and couchmix stats in a second terminal during playtests. Screenshots and virtual controller input require full console access.
---

Keep `couchmix dev` running and open a second terminal in the same game
folder. These commands inspect the selected console. If you have several,
pass the same `--console` name or ID in both terminals.

With [game development access](/docs/start/pair/#game-development-only),
`logs` and `stats` show only Local Dev playtests. These are shared across
profiles, so keep private data out of logs. Use `-n` with a value from 0
to 500. Display details, virtual controllers and screenshots require
full console access.

## Read the last run's log

```sh
couchmix logs --no-follow -n 100
```

This prints up to 100 lines from the latest game on the console. Check the
run name at the top if someone else has used the console. To follow the
output through restarts, run `couchmix logs`. Press Ctrl+C to stop reading.

If a native game crashes, `couchmix dev` can print the file and line where
it failed. For C or C++, compile with `-g -fno-omit-frame-pointer` and keep
debug symbols in the executable you send. The SDL3 starter already does
this. On consoles with developer backtraces enabled, the crash tracer works
with dynamically linked local builds. A stripped binary may show only
addresses.

## Check memory use

```sh
couchmix stats --once --json
```

Check `game` and `state` first. While the game is running, compare
`memory.current` and `memory.peak` with `memory.max`. The values are in
bytes. The console also reports `gpu_bytes`, `cpu_seconds`, and the screen
mode and scale when available. CPU seconds accumulate over the run.

To watch memory while you play, run `couchmix stats`. Load a level, return
to the menu, and repeat. If memory keeps climbing, check which textures and
sounds the game still holds after leaving the level. See
[hardware limits](/docs/reference/hardware/) for the budget on your console.

## Reproduce a controller issue

Pick a free player slot from 1 to 4. If you're using a physical controller
for player one, try player two.

```sh
couchmix input --pad 2 a right:500ms
```

This connects a virtual controller, taps A for 100 ms, then holds Right for
half a second. The kit releases each button before it presses the next one.
To test what happens when the controller drops out and comes back, run
each command separately.

```sh
couchmix input --pad 2 disconnect
couchmix input --pad 2 connect
```

Check that the game pauses and the same player can resume. Run
`couchmix input --pad 2 disconnect` when you're done.

## Capture the screen

```sh
couchmix screenshot -o frame.png
```

The PNG shows what's on the console display, including the launcher if
you pressed Home. Wake the display first if the console is asleep. During
a [playtest](/docs/develop/playtest/), press `p` instead to save a new
timestamped file for each capture.
