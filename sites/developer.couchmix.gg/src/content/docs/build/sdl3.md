---
title: SDL3
description: The Couchmix SDL3 starter gives each controller a character. Edit the C source and run couchmix dev to rebuild for the paired console.
---

The [starter game](/docs/start/first-game/) draws a character for each
controller. Move with the left stick or D-pad, press **A** to jump and **B**
to change color. The game prints a line in the terminal each time a player
joins or leaves.

```sh
couchmix new star-hop
cd star-hop
couchmix dev
```

## Change the jump

In `src/main.c`, find `#define GRAVITY 900.0f` and replace it with this line.

```c
#define GRAVITY 600.0f
```

Save the file and wait for the game to restart. Press **A** again. The jump
goes higher, and the confetti stays in the air longer. Both use `GRAVITY` in
`update()`. To change the jump alone, restore the original gravity and adjust
`p->vz = 330;` in `hop()`.

You can change these settings in
[src/main.c](https://github.com/couchmix/couchmix/blob/main/dev/kit/starter/src/main.c).

| To change | Edit |
| --- | --- |
| How fast players move | `SPEED` |
| The colors players cycle through | `PALETTE` |
| How far to push the stick before moving | The `0.2f` thresholds in `direction()` |
| The sound of a jump | `boing()` |

## Play on your computer

Install a C compiler, the SDL3 development files and `pkg-config`. Then run
the desktop build.

```sh
python3 build.py --desktop
```

Press **Space** to join from the keyboard. Move with the arrow keys or
**WASD**, jump with **Space** and change color with **X**. The desktop build
stays in `build/desktop/`, so you can keep using the console build in
`bin/game`.

## Compile for a console

The starter includes a working ARM64 build. Once you change the C source or
switch to an AMD64 console, you need a compiler. The build script tries a
matching Linux toolchain, a cross compiler, then the Couchmix SDK through
Podman or Docker.

During a [playtest](/docs/develop/playtest/) the kit picks the right processor
for your console. To check both targets before a release, run these commands
separately.

```sh
couchmix check --arch arm64
couchmix check --arch amd64
```

Both builds write to `bin/game`. To keep a copy for each processor, run
[couchmix pack](/docs/publish/package/) with the same `--arch` options
instead.
