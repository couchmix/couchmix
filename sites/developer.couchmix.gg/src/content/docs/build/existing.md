---
title: Bring an existing game
description: Run couchmix init in the game folder to detect the project and write a manifest. Package a Linux or web export and try the archive on a paired console.
---

If you're using v0.2.0, follow the
[instructions for that version](/docs/start/install/#check-your-kit-version).
It supports one native game per repository and uses a different manifest.

Open a terminal in your game's folder. If the repository holds
[several games](/docs/build/multiple-games/), start in the folder for the game
you want to add.

```sh
couchmix init
```

The kit looks for files like `index.html`, `project.godot` or `Cargo.toml`
and prints the project type it found. For a single game at the repository
root, it writes three files.

| File | What to check |
| --- | --- |
| [couchmix.json](/docs/reference/manifest/) | The title, player count and path to the HTML page or Linux program. |
| [couchmix-dev.json](/docs/reference/config/) | The command to build on your computer and the files to watch for edits. The file can start with just `{}`. |
| `.github/workflows/release.yml` | GitHub runs these steps when you push a version tag. Use `--no-workflow` to skip this file. |

For local playtests, build the game yourself or set `build` in
`couchmix-dev.json`.

## Choose a build

- [Web games](/docs/build/web/) use `entry` to name the first HTML page. One
  build runs on ARM consoles and PCs.
- [Godot 4](/docs/build/godot/) and [Defold](/docs/build/defold/) export a
  Linux game with its assets.
- [Rust](/docs/build/rust/) and [.NET](/docs/build/dotnet/) have templates for
  Cargo and `.csproj` projects.
- [Other native builds](/docs/build/native/) covers CMake, Make, Go, Zig and
  games you already compiled.

If the folder contains several build files, you can pick a template on the
first run, for example `couchmix init --template rust`. Running `init` again
keeps existing files. Save your edits before using `--force` because it
replaces the game's entry, local settings and workflow.

## Check the native launch path

In this example, the Linux export lives in `dist/`.

```text
dist/
  bin/star-hop
  assets/sky.png
  lib/
```

The console opens the game at the root of the export. In the repository's
`couchmix.json`, set `exec` to `["bin/star-hop"]`. Leave `dist/` out of the
path.

```json
{
  "games": {
    "star-hop": {
      "title": "Star Hop",
      "players": 2,
      "exec": ["bin/star-hop"]
    }
  }
}
```

Use a Linux build for the console's processor. Choose `arm64` for the
supported boards and AYN Odin handhelds, or `amd64` for an Intel or AMD PC.

## Test an exported folder

From the game folder, check and [package the export](/docs/publish/package/)
in one step. This example uses an ARM64 build you already made.

```sh
couchmix pack --dir dist --arch arm64 --no-build
```

The kit checks the program and bundled libraries, adds the manifest and writes
`build/star-hop-linux-arm64.tar.gz`. To try exactly what players will get,
unpack it in a fresh folder **outside the Git checkout**. Inside the checkout,
the kit looks up the original project.

On macOS or Linux, run these commands with a
[paired console](/docs/start/pair/).

```sh
play=$(mktemp -d)
tar -xzf build/star-hop-linux-arm64.tar.gz -C "$play"
couchmix -C "$play" run
```

On Windows, extract the archive to a new folder outside the checkout, open a
terminal there and run `couchmix run`.

## Test from the project

If `bin/star-hop` and its assets already sit in the game folder, you can
[playtest while you edit](/docs/develop/playtest/) without making an archive.

```sh
couchmix check
couchmix dev
```

These commands read the game folder and follow Git's ignore rules. If the kit
can't find a file you just built, run `git check-ignore -v bin/star-hop` to
see which rule excludes it.
