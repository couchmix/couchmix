---
title: couchmix.json
description: Put couchmix.json at the repository root. Give each game a stable slug and set exec for a native launch command or entry for an HTML page.
---

If you installed [v0.2.0](/docs/start/install/#check-your-kit-version), use the
[v0.2.0 manifest format](https://github.com/couchmix/couchmix/blob/v0.2.0/docs/DEVELOPING.md#game-folder).
That version puts the fields at the top level of the file.

Put one `couchmix.json` at the root of your repository. The development kit uses it to
choose which files to send. On GitHub the public manifest also lists your
games. On [itch.io](/docs/publish/itch/) the repository can stay private.
Each build includes just the selected game entry with the folder path removed.
Run `couchmix init` in an existing game folder to create a first draft.

If your Linux executable is `bin/star-hop`, this is a complete manifest.

```json title="couchmix.json"
{
  "games": {
    "star-hop": {
      "title": "Star Hop",
      "description": "Hop between planets and collect more crystals than your rival.",
      "players": 2,
      "exec": ["bin/star-hop"]
    }
  }
}
```

Run `couchmix check` from the game folder to build the game, validate
`hardware` (`gpu_tier` / `cpu_tier`, rejecting legacy `hardware.tier`) and
`content_rating`, and check the launch command. Use `couchmix check --game star-hop`
to pick a game by slug.

## Game IDs

The key under `games` is the **slug**. Couchmix uses it in release filenames,
game IDs and [save folders](/docs/reference/storage/). To rename a game for
players, change `title`. Changing the slug gives the game a new set of saves.

- Start a slug with an ASCII letter or digit. The rest can also include dots,
  underscores and hyphens. The limit is 128 characters.
- Couchmix converts slugs to lowercase. It rejects a file that contains both
  `Star-Hop` and `star-hop`.
- List 1 to 64 games in the `games` object. The file can contain up to 64 KiB of
  UTF-8 JSON. Each key in an object must be unique.

## Game fields

Each game needs exactly one launch target, either `exec` or `entry`. All
other fields are optional.

| Field | Meaning |
| --- | --- |
| `title` | Display name. The public listing falls back to the slug. |
| `description` | Text players see on the game page. Defaults to an empty string. |
| `players` | Player count from 1 to 8. Defaults to 1. The console provides up to four controllers. |
| `multi_profile` | Let each controller choose a [player profile or Guest](/docs/build/multi-profile/). Defaults to `false`. Requires at least two `players` when enabled. |
| `path` | Game folder relative to the repository root. Defaults to `.`. |
| `exec` | Program and arguments for a native game. |
| `entry` | Path to the first HTML file in a web package. |
| `prepare_shaders` | Optional [install-time shader build](#shader-preparation) command (native array) or HTML page (web string). |
| `env` | Extra environment variables for a native game. |
| `internet` | Initial [internet setting](/docs/reference/storage/#internet-access). Defaults to `false`. |
| `content_rating` | Optional [content and interactive features](#content-and-interactive-features) reported by the developer. |
| `native_scale` | Expose the display’s [native scale](/docs/reference/controllers/#display-and-sound) to the game. Defaults to `false`. |
| `hardware` | [Memory, graphics and performance requirements](/docs/reference/hardware/#declare-requirements). |

To add a cover, put `cover.png`, `cover.jpg` or `cover.jpeg` in the game
folder. Couchmix checks those filenames in that order.

With `"multi_profile": true`, the game receives the participants’ names,
avatar choices and profile IDs. It can keep individual saves and shared
records. Only enable this when your game handles Guests, controller
assignments and players joining after launch. A two-player game can
still launch with one player.

## Content and interactive features

Run `couchmix rate` to describe a native or web game for families. In a
repository with several games, use `couchmix rate --game star-hop`. The
questionnaire explains the choices and asks before it updates the selected
game. You can also edit the entry directly.

```json
{
  "entry": "index.html",
  "content_rating": {
    "oars-1.1": {
      "violence-cartoon": "mild",
      "money-advertising": "moderate"
    }
  }
}
```

Use the [OARS 1.1 attributes](https://github.com/hughsie/oars/blob/master/specification/oars-1.1.rnc)
or `money-advertising` from the [OARS questionnaire](https://hughsie.github.io/oars/generate.html).
Each value is `none`, `mild`, `moderate`, `intense` or `unknown`. Include
optional features that players can turn on. Use `unknown` when unsure.

- Omit `content_rating` to leave content information unavailable.
- Inside `oars-1.1`, omitted attributes count as `none`. An empty object
  (`"content_rating": {"oars-1.1": {}}`) reports that no categories apply.
- Run `couchmix check` to catch mistakes before publishing. The console
  shows parents the installed release's declaration when approving a game.
  Only parents can grant access to the game or the internet under parental controls.

## Paths

Use forward slashes on every platform. Write `bin/star-hop` without a leading
slash or `./`. Paths must stay inside their folder. Avoid empty path
components, `..`, backslashes and drive letters.

For example, if `path` is `games/star-hop` and `exec` starts with
`bin/star-hop`, the kit looks for `games/star-hop/bin/star-hop`. When you
[pack a separate build folder](/docs/publish/package/) with `--dir dist`,
it looks for `dist/bin/star-hop` instead. The copy on the console has one game
in its manifest and the kit removes `path`.

See [Multiple games in one repository](/docs/build/multiple-games/) for
folder layout and game selection.

## Native launch command

`exec` is an array of up to 32 strings. The first string names a Linux
executable or a script with a Unix shebang. Each remaining string is one argument.
The console passes these directly to the program without a shell. Each
string can use up to 4,096 UTF-8 bytes.

Use `env` for variables your program reads at launch. For example, a game
that accepts a `--level` argument and reads `GAME_DATA` could use these
fields in its entry.

```json
{
  "exec": ["bin/star-hop", "--level", "Crystal Caves"],
  "env": {
    "GAME_DATA": "/app/assets"
  }
}
```

You can set up to 32 variables. Start each name with a letter or underscore.
Use up to 128 ASCII letters, digits or underscores in total. Each value must
be a string of up to 4,096 UTF-8 bytes. Leave `HOME`, `PATH`,
`LD_LIBRARY_PATH` and all `COUCHMIX_*` variables to the console. See the full list of
[reserved names](https://github.com/couchmix/couchmix/blob/main/console/runner/manifest.py).
Put extra shared libraries in [`lib/`](/docs/reference/runtime/#shared-libraries).

## Web packages

Use `"entry": "index.html"` for a web game. The path can use up to 4,096
UTF-8 bytes and must point to a regular `.html` file inside the game
folder. Omit `exec` and `env`, and leave native Linux binaries out of
the package.

For [multi-profile web games](/docs/build/multi-profile/#web-games),
leave the top-level name `__couchmix` free. The runtime serves avatar
images there. Both `couchmix check` and `couchmix pack` reject a file or
directory with that name at the game root.

Set `entry` relative to the folder you package. If you run
`couchmix pack --arch web --dir dist` and your game opens
`dist/play/start.html`, use `"entry": "play/start.html"`.

The same [web build](/docs/build/web/) runs on ARM64 and AMD64 consoles
with the [web runtime](/docs/reference/runtime/#web-runtime).

## Shader preparation

Add `prepare_shaders` to pre-compile shaders when a player installs or updates
the game instead of stalling on the first launch.

- For a native game, set `prepare_shaders` to an argument array using the same
  path and executable rules as `exec` (for example,
  `["bin/star-hop", "--prepare-shaders"]`).
- For a web game, set `prepare_shaders` to a relative `.html` path inside the
  game folder (for example, `"prepare.html"` or `"index.html"`).

```json
{
  "exec": ["bin/star-hop"],
  "prepare_shaders": ["bin/star-hop", "--prepare-shaders"]
}
```

The console runs `prepare_shaders` offscreen behind the launcher in an isolated
sandbox: `/app` is read-only, `$MESA_SHADER_CACHE_DIR`,
`$COUCHMIX_SHADER_CACHE_DIR` (native) or Chromium’s shared WebGL2 shader caches
(web) are writable and shared with later play launches, and `/save` is a
temporary 64 MiB folder discarded on exit. Network access, `/data`, player
saves, controllers, and audio are unavailable. The console sets
`COUCHMIX_PREPARE_SHADERS=1`, runs with a 120-second limit, lets the player
skip it, and treats failures as non-fatal so the game still installs and
launches.

- Native hooks can print `COUCHMIX_PROGRESS <done>/<total>` on stdout to update
  the launcher’s progress bar, and exit with status `0` once shaders finish
  compiling.
- Web hooks receive `window.couchmixPrepare` with `progress(done, total)`,
  `done()`, and `fail(reason)`. Call `window.couchmixPrepare.done()` once your
  WebGL2 shaders have compiled and drawn.

If another game is open during installation, or after a console Mesa or web
runtime update invalidates the cached shaders, the console defers preparation
to the next launch of the game. Local Dev launches (`couchmix dev` and
`couchmix run`) skip automatic preparation to keep edit-run loops fast; test
your hook explicitly on a paired console with
[`couchmix prepare-shaders`](/docs/reference/cli/#play-a-local-build).
