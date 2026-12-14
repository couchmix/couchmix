---
title: Defold
description: Export a Defold Linux bundle for the console’s CPU. Put the executable beside game.projectc and package the whole folder with couchmix pack.
---

Run the kit in the folder with `game.project`.

```sh
couchmix init --template defold
```

The kit uses the project's title for the game tile. In
[couchmix.json](/docs/reference/manifest/) it sets `exec` to `["game"]`.
That's the name the release workflow gives the Linux executable.

## Prepare a bundle

Use the Defold editor or Bob to make a Linux release bundle. Choose
`arm64-linux` for an ARM console or `x86_64-linux` for a PC.

1. Find the folder containing `game.projectc` in the bundle.
2. Copy everything in that folder into a new `dist/` folder in your project.
   Include the archive files and any shared libraries.
3. Rename the game's executable to `game` so the program sits at `dist/game`.
   Leave the data files under their original names.

From the project folder, package the ARM64 build.

```sh
couchmix pack --dir dist --arch arm64 --no-build
```

If the kit reports that `game` is missing, look for an extra folder between
`dist/` and `game.projectc`. Both `game` and `game.projectc` should sit
directly under `dist/`.

[Try the archive on a console](/docs/build/existing/#test-an-exported-folder)
before you publish. Use a fresh `dist/` for the other architecture so you
don't mix libraries from the two builds.

## Build on GitHub

The generated [release workflow](/docs/publish/workflows/) installs Java 21
and downloads the stable version of `bob.jar`. It runs Bob once per processor
and copies the bundle. It skips shared libraries and renames the first
executable it finds to `game`.

If your bundle contains several programs, edit the workflow to select your
game's executable by name. If you use a specific version of Bob locally, set
up the workflow to download the same version.
