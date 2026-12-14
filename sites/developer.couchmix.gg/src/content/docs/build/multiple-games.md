---
title: Multiple games in one repository
description: Keep one couchmix.json at the repository root and give each game a slug and folder. Use --game to choose which game to test or release.
---

To check whether your kit supports multiple games, run `couchmix check --help`
and look for `--game`. [Version 0.2.0](/docs/start/install/#check-your-kit-version)
supports one game per repository.

Keep one `couchmix.json` at the Git repository root. Each game gets a key,
called a *slug*, and a path to its folder. The slug identifies the game's
saves and releases, so keep it when you rename or move the folder.

## Add two games

For a new collection, create the Git repository **before** you add the games.
That tells the kit where to put the shared
[manifest](/docs/reference/manifest/).

```sh
git init arcade
cd arcade
couchmix new games/pong
couchmix new games/racer
```

If you already have both games in a Git checkout, run `couchmix init` in each
folder instead.

```sh
couchmix -C games/pong init
couchmix -C games/racer init
```

A minimal `couchmix.json` for the two starters only needs the paths and launch
commands.

```json
{
  "games": {
    "pong": {
      "path": "games/pong",
      "exec": ["bin/game"]
    },
    "racer": {
      "path": "games/racer",
      "exec": ["bin/game"]
    }
  }
}
```

Each `exec` starts at the game's own folder. Pong runs `games/pong/bin/game`
and uses `games/pong/cover.png`. It can have its own
[build and watch settings](/docs/reference/config/) in
`games/pong/couchmix-dev.json`.

## Choose a game

At the repository root, pass the slug with `--game`.

```sh
couchmix check --game pong
couchmix dev --game racer
```

Inside a game's folder or one of its subfolders, the kit chooses the nearest
game. If two games use the same folder, they share files and you need to pass
`--game` to choose between them.

If a game lives at the repository root, the kit skips the other games' folders
when it watches, syncs or packages that game.

## Package one game

For an export in `games/pong/dist/`, use either command. The kit resolves
`--dir` and `-o` from the directory where the command runs.

```sh
# From the repository root
couchmix pack --game pong --dir games/pong/dist --no-build

# From the game folder
cd games/pong
couchmix pack --dir dist --no-build
```

The archive contains a new `couchmix.json` with only Pong's entry. The kit
drops `path` because the files are now at the root of the archive.

## Choose a provider per game

A private checkout can [publish to itch.io](/docs/publish/itch/). Use
`couchmix publish-target --game pong itch:alice/pong` and supply the
export options for that game. Configure each other game separately.
Each itch.io project represents one game. A game without a configured
target defaults to GitHub and needs a public repository for console lookup.

## Release one game at a time

The kit creates `.github/workflows/release-pong.yml` and
`.github/workflows/release-racer.yml`. After you commit and push the project,
preview Pong's first release.

```sh
couchmix release --game pong v0.1.0 --dry-run
```

Look for the tag `pong/v0.1.0`. Remove `--dry-run` to publish. Racer keeps its
own version. If you prefer one version for the whole collection, use a
[shared release workflow](/docs/publish/workflows/).

## List games in Discover

For GitHub, once both builds are published, you can
[submit the games for review](/docs/publish/discovery/#submit-a-game)
together. Preview the change from the repository root.

```sh
couchmix submit --game pong --game racer --dry-run
```

Remove `--dry-run` to submit. Adding a new slug later requires its own
approval. Players can always look up a public game by `owner/repo/slug`.

For itch.io, repeat `--game` to preview separate one-file pull requests.
Submit games from different providers in separate commands.
