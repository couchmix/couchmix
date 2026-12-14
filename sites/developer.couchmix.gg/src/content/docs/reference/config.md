---
title: couchmix-dev.json
description: Put optional couchmix-dev.json settings in your game folder. Set the build command, choose which edits restart the game and select a console.
---

Put `couchmix-dev.json` in the game folder on your computer. The file is
optional. Without it, the kit uses the files already in the folder and
watches for edits.

The [SDL3 starter](/docs/build/sdl3/) uses these settings.

```json title="couchmix-dev.json"
{
  "build": "python3 build.py",
  "watch": ["src/**/*", "assets/**/*", "couchmix.json", "cover.*", "build.py"]
}
```

In a [repository with several games](/docs/build/multiple-games/), each game
folder can have its own settings. Games that share a folder also share this
file. Keep the public title and launch command in the repository’s
[`couchmix.json`](/docs/reference/manifest/).

## Build command

`build` is a single command string. The kit runs it in the game folder on
your computer before collecting files. Leave it out if your engine already
exports a playable build there.

Most commands run in a shell. For `python build.py` and `python3 build.py`,
the kit runs the script with its own Python interpreter. The command must
finish without prompting. A nonzero exit code stops that build and the
kit prints the output.

The kit sets `COUCHMIX_BUILD_PROFILE` so one build script can choose
different compiler flags for development and releases.

| Command | Profile |
| --- | --- |
| `dev`, `run`, `run --watch` | `dev` |
| `push`, `check`, `pack`, `release` | `release` |

For `dev`, `run` and `push`, the kit sets `COUCHMIX_ARCH` to the paired
console’s CPU architecture. For local checks and packages, pass an explicit
target such as `couchmix check --arch arm64` to set it. With the default
`--arch auto`, your script can choose a target and the kit inspects the
resulting files.

Use `couchmix pack --no-build` to package an existing build. When
`release` pushes a GitHub Release tag, the local build is a preliminary check. The
[GitHub workflow](/docs/publish/workflows/) builds the published files.

## Publish

Run [`couchmix publish-target`](/docs/reference/cli/#couchmix-publish-target)
to manage destinations. With no target for a game, `release` uses GitHub.
The key under `publish` matches the slug in `couchmix.json`, even when
two games share a folder.

```json title="games/star-hop/couchmix-dev.json"
{
  "build": "python3 build.py",
  "publish": {
    "star-hop": {
      "target": "itch:alice/star-hop",
      "game_id": 123456,
      "mode": "local",
      "targets": ["arm64", "amd64"],
      "exports": {
        "full": "dist/{arch}/full",
        "demo": "dist/{arch}/demo"
      }
    }
  }
}
```

Remove `demo` from `exports` unless you have a separate demo build.
Use `["web"]` for an HTML game. `{arch}` is the only path substitution.
Each path is relative to the game folder. Give every CPU and edition its
own clean directory. Keep keys and credentials outside the checkout.

For each itch.io release build, read `COUCHMIX_BUILD_PROFILE=release`,
`COUCHMIX_ARCH` (`arm64`, `amd64` or `web`) and `COUCHMIX_EDITION`
(`full` or `demo`). Other kit commands leave the edition unset. The
current SDL3 starter exports runtime files only for `COUCHMIX_EDITION=full`
and requires a separate demo exporter before you can select `demo`.
The kit packages each export before running the next build. With
`"mode": "actions"` the tagged workflow performs these builds remotely.

## Watch patterns

`watch` is a list of filename patterns relative to the game folder.
`couchmix dev` and `couchmix run --watch` rebuild and restart when a
matching file changes.

- `src/*.c` matches C files directly inside `src/`.
- `src/**/*.c` also matches C files in subfolders.
- `assets/**/*` matches every file under `assets/`.

Omitting `watch` or setting it to `[]` uses `["**/*"]`. With this default,
the kit follows Git’s ignore rules. The kit also watches the root manifest
and the local settings file. Restart the command after changing the build
command, watch list or console so it reads the new settings.

The watch list only determines when to rebuild. Each sync also includes
changes to files outside the watch list. Git’s ignore rules determine
which files the kit can send. If the kit reports a missing program after
a successful build, check whether Git ignores it.

```sh
git check-ignore -v bin/game
```

If that prints a rule, adjust it so the executable reaches the console.
Leave generated files out of explicit watch patterns so writing the
executable doesn’t trigger another build.

## Console

Set `console` to a paired console’s ID or name, or a `user@host` address
if you manage SSH yourself. The first available setting wins.

1. A command-line choice such as `couchmix dev --console den`
2. The `COUCHMIX_CONSOLE` environment variable
3. The `console` field in this file
4. The default [paired console](/docs/start/pair/) selected with `couchmix use`

If your default console uses game development access, the project can
select only a console paired for game development. The same restriction
applies when you have a development pairing and no default. In either case
the kit skips automatic pairing from prepared cards. Use `--console ID`
to choose another console explicitly.

For a shared project, use the environment variable to keep your choice local.
Running `couchmix use` inside a project also writes its `console` setting.

## Local name

Local play uses the title from the manifest. If the title is missing,
the kit uses the optional `name` string, then falls back to a name derived
from the slug. Changing `name` leaves the game’s ID and saves alone.
