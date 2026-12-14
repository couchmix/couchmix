---
title: Your first game
description: Run couchmix new outside an existing Git repository to create an SDL3 game. Play on TV with couchmix dev and keep a copy on the console with couchmix push.
---

The starter is a small C game. Each player controls a bouncing ball. You
can change how it moves by editing one line of code.

## Create a project

[Install the kit](/docs/start/install/) first. Open a terminal outside any
existing Git repository and choose a new folder name for your game.

```sh
couchmix new my-game
cd my-game
couchmix check
```

The kit creates the project and checks the game. You can do this part
without a console. The starter comes with an ARM64 build in `bin/game`.

## Play on the TV

[Pair your console](/docs/start/pair/) and start Docker or Podman on your
computer. The starter uses it to compile your changes unless you have a
matching Linux compiler and SDL3 installed.

```sh
couchmix dev
```

The kit checks which CPU the console has and sends the game over your
network. If you're playing on a PC, the first build can take a few minutes
while it downloads the SDK.

Connect a second controller to add another player. You can also
[play on your computer](/docs/build/sdl3/#play-on-your-computer) with a keyboard.

| Action | Controller | Keyboard |
| --- | --- | --- |
| Move | Left stick or D-pad | Arrow keys or WASD |
| Jump | A | Space or Enter |
| Change color | B | X |

## Make the players faster

Leave the terminal open. In your editor, open `my-game/src/main.c` and
find the line that starts with `#define SPEED`. Change it from `170.0f`
to `300.0f`.

```c
#define SPEED 300.0f
```

Save the file. The terminal shows the build, then the game restarts.
Hold the stick to one side and see how quickly you cross the screen.
Try [changing the jump height](/docs/build/sdl3/#change-the-jump) next.

## Keep a copy on the console

Press `q` in the terminal to stop watching for changes. To play again
without your computer, run this from the game folder.

```sh
couchmix push
```

Look for **My Game** in **Local Dev**. You can keep
[playtesting](/docs/develop/playtest/) or [publish a release](/docs/publish/release/)
for other people to install.
