---
title: Other native builds
description: Build a 64-bit Linux game for arm64 or amd64 with CMake, Make, Go or Zig. You can also package a ready-made export with couchmix pack --dir dist --no-build.
---

A native Couchmix game starts with a 64-bit Linux program or a script that
launches one. Build for `arm64` on the supported boards and handheld, or
`amd64` on an Intel or AMD PC.

These examples use a program called `star-hop`. The
[manifest](/docs/reference/manifest/) sets `"exec": ["bin/star-hop"]`, so the
program goes in `dist/bin/star-hop` when you package `dist/`. The shell
commands assume you're on Linux and building for the same CPU as your console.

## CMake

Run these commands in the folder with `CMakeLists.txt`.

```sh
couchmix init --template cmake
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --target star-hop
install -D -m 755 build/star-hop dist/bin/star-hop
```

The kit looks for a name in `add_executable()`. If you use a variable for the
target, build several programs or change the output name, check the name in
both `couchmix.json` and the release workflow. Adjust the `install` command if
CMake puts the program in a subfolder.

For an ARM64 build, use this configuration command in place of the first
`cmake` line above. It sets the page alignment for the executable and shared
libraries to 16 KiB.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_EXE_LINKER_FLAGS="-Wl,-z,max-page-size=16384" \
  -DCMAKE_SHARED_LINKER_FLAGS="-Wl,-z,max-page-size=16384"
```

## Make

```sh
couchmix init --template make
make
install -D -m 755 star-hop dist/bin/star-hop
```

Check which program the kit found. It looks for names in variables such as
`TARGET` and `PROGRAM`, then falls back to the game folder's name. Update the
workflow and `exec` together if the guess is wrong.

The release workflow sets `LDFLAGS` for each CPU. Use `$(LDFLAGS)` on the link
line in your Makefile. For a local ARM64 build, run
`LDFLAGS="-Wl,-z,max-page-size=16384" make` on a clean tree.

## Go

```sh
couchmix init --template go
mkdir -p dist/bin
CGO_ENABLED=1 go build -trimpath -o dist/bin/star-hop ./cmd/star-hop
```

Use `.` in place of `./cmd/star-hop` if your main package lives beside
`go.mod`. The kit checks that folder first, then looks under `cmd/`. If your
project also builds tools or a server, make sure the workflow builds the game.
The workflow sets the cgo and external linker flags for each processor.

## Zig

```sh
couchmix init --template zig
zig build -Dtarget="$(uname -m)-linux-gnu" -Doptimize=ReleaseFast --prefix dist
```

Check `dist/bin/` for the program your `build.zig` installs. If the filename
differs from the first `.name` field in the build file, change `exec` to match
the installed filename.

## Prebuilt Linux games

For an engine that already exports a complete Linux folder, start in your
project and skip the generated build workflow.

```sh
couchmix init --template generic --no-workflow
```

Point `exec` at the program relative to the export. For example, use
`["start.sh"]` if the export starts with `dist/start.sh`. A script needs a
Unix shebang, such as `#!/bin/sh`, and an interpreter the
[console provides](/docs/reference/runtime/).

## Check the finished game

Copy the assets the program reads into `dist/` and any extra shared libraries
into `dist/lib/`. Leave out build tools and files for other processors. Choose
one target for this folder.

```sh
couchmix pack --dir dist --arch amd64 --no-build
```

For an ARM console, change `amd64` to `arm64`. The kit checks the architecture
and alignment of the program and its libraries.
[Try the archive on your console](/docs/build/existing/#test-an-exported-folder)
before you [publish](/docs/publish/release/).
