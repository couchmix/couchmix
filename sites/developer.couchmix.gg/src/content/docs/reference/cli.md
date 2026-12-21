---
title: Couchmix CLI
description: Run couchmix --help for installed commands and add --help after a command for its options. Use the CLI to pair, test, publish and submit a game to Discover.
tableOfContents:
  maxHeadingLevel: 2
---

Run `couchmix --help` to list commands in your installed kit. Add
`--help` after a command for its full list of options, for example
`couchmix release --help`.

## Choose a project or console

Use `-C` to run a command from another directory. Use `--console` to
choose a paired console by name or ID for one command.

```sh
couchmix -C games/pong dev --console den
```

In a [repository with several games](/docs/build/multiple-games/),
`--game` takes a slug from [couchmix.json](/docs/reference/manifest/).
It works with `check`, `rate`, `dev`, `run`, `prepare-shaders`, `push`, `pack`, `publish-target`, `release` and `submit`.
If your kit doesn't recognize this option, [check its version](/docs/start/install/#check-your-kit-version).

## Create and check a game

### couchmix new

`couchmix new my-game` creates a [starter game](/docs/start/first-game/)
in a new or empty directory. The default name is `my-game`.

### couchmix init

`couchmix init` adds Couchmix files to [an existing project](/docs/build/existing/).
Use `--name` to set the title, `--build` for a local build command and
`--watch` for each file pattern you want to watch.

```sh
couchmix init --template make --build "make" --watch "src/**/*"
```

Add `--no-workflow` to skip the GitHub workflow. Save your edits before
using `--force`. It replaces the selected game entry and regenerates its
settings and workflow. Both `new` and `init` accept `--agents` to write
playtesting instructions in `AGENTS.md`.

### couchmix rate

`couchmix rate` asks about a game's [content and interactive features](/docs/reference/manifest/#content-and-interactive-features).
Press Enter to keep the suggested answer or type `q` to cancel.
Confirm the summary to save your answers in `couchmix.json`.

### couchmix check

`couchmix check` validates any hardware (`gpu_tier` / `cpu_tier`) and content
declarations, runs the local build, and checks the launch target.
It doesn't need a console. Add `--json` for scripts.

```sh
couchmix check --arch arm64 --json
```

Use `arm64` for ARM boards and handhelds, `amd64` for Intel or AMD PCs,
or `web` for [HTML packages](/docs/build/web/). The default, `auto`,
inspects the build output.

## Connect a console

| Command | What it does |
| --- | --- |
| `couchmix find` | List consoles on your network. Add `--wait 30` to allow time for a console to boot. |
| `couchmix pair --development` | Request [game development access](/docs/start/pair/#game-development-only) on every profile. Use `--console` with an address or ID to choose a device. |
| `couchmix pair` | Request full console access, including a shell. |
| `couchmix use den` | Make the paired console named `den` the default. Also update this project's [local settings](/docs/reference/config/#console). |
| `couchmix forget den` | Remove the pairing and saved host key from this computer. |

### couchmix flash

`couchmix flash` writes a console image to a supported device. **Flashing can
erase the selected drive.** Follow the [setup guide for your device](https://couchmix.gg/devices/guides/)
and check its name and capacity before confirming. Add `--wifi "Home Wi-Fi"`
to supply a network name. The kit prompts for the password.

For a console with two system slots, see the
[repair instructions](https://github.com/couchmix/couchmix/blob/main/dev/README.md#repair-an-ab-console)
before using `--repair`.

### couchmix prepare-card

`couchmix prepare-card` sets up pairing on an already flashed card.
Mount the boot partition on your computer before the console's first boot.
The kit can find a single card automatically. To choose one, pass the
mounted boot directory. Add `--wifi` to set up Wi-Fi at the same time.

## Play a local build

Run these commands from the game folder. They send files to the console
over SSH and share the same local saves.

| Command | When to use it |
| --- | --- |
| `couchmix dev` | [Play while you edit](/docs/develop/playtest/). Prints a post-playtest hardware summary after clean runs of 10 s or more. Add `--verbose` to see more build and sync details. |
| `couchmix run` | Play once. Use `--wait` to wait for exit and print the post-playtest summary, `--watch` (mutually exclusive with `--wait`) to restart on edits, or `--reset-save` to clear the active profile's progress for this game. |
| `couchmix prepare-shaders` | Sync the game and run its [`prepare_shaders`](/docs/reference/manifest/#shader-preparation) hook in the prepare sandbox, printing logs and Mesa shader cache stats. Add `--no-build`, `--no-stats` or `--json`. |
| `couchmix push` | Keep the game in the library. Add `--launch` to play immediately. |

To test lower-tier presets and tighter RAM budgets on a fast console, `dev`
and `run` accept `--gpu-tier N`, `--cpu-tier N`, and `--memory-max SIZE`
(for example `--gpu-tier 1 --cpu-tier 1 --memory-max 1024M`). Overrides apply
only to that Local Dev run (after manifest compatibility checks), `--memory-max`
cannot exceed the console’s game memory limit, and the console’s cached tiers
stay unchanged.

For [multi-profile games](/docs/build/multi-profile/#test-on-a-console),
`run`, `run --watch` and `dev` accept `--players 1:Chris,2:guest`.
Use controller numbers 1 through 4 and profile names, profile IDs or
`guest`. With full console access, `--reset-shared-save` clears the
game’s shared Local Dev records before the first launch.

With game development access, the console installs the web runtime
itself if needed. With full access, all three commands can install the
[shared web runtime](/docs/reference/runtime/#first-launch) on the console
over SSH the first time you use it.

## Inspect a run

Open another terminal and run these commands while the game is playing.
See [Debug a game](/docs/develop/debug/) for examples. Game development
access includes shared Local Dev logs and stats. Sending input, taking
screenshots and resetting a save require full console access.

| Command | Result |
| --- | --- |
| `couchmix logs` | Print the last 40 lines and follow new output. Change the count with `-n` or stop after printing with `--no-follow`. |
| `couchmix stats` | Show resource use until you quit. Add `--once --json` for one reading. |
| `couchmix input --pad 2 a` | Tap A on a virtual controller in slot 2. Slots run from 1 to 4. |
| `couchmix screenshot` | Save the TV image as `screenshot.png`. Use `-o frame.png` to choose a filename. |

## Package and publish

### couchmix pack

`couchmix pack` creates a [release archive](/docs/publish/package/) in
`build/`. Use `--dir` for a separate export folder, `--no-build` to skip
the build command, and `-o` to choose an existing output directory or
the exact release filename.

```sh
couchmix pack --arch amd64 --dir dist --no-build
```

### couchmix publish-target

Set or inspect a game's [itch.io destination](/docs/publish/itch/). Omit
the address to inspect the current target. Choose the slug explicitly
when several games share a folder.

```sh
couchmix publish-target --game star-hop itch:alice/star-hop --mode local \
  --arch arm64 --arch amd64 --full-dir 'dist/{arch}/full' --dry-run
```

| Option | Effect |
| --- | --- |
| `--game-id ID` | Bind a draft project or confirm a change of numeric ID. |
| `--mode actions` or `--mode local` | Use a private GitHub Actions workflow or run Butler here. |
| `--arch TARGET` | Repeat for `arm64` and `amd64`, or select `web` alone. |
| `--full-dir DIR` | Folder of runnable files relative to the selected game. |
| `--demo-dir DIR` | Enable a free demo from its own separate export folder. |
| `--dry-run` | Preview settings, channels and workflow without writing. |
| `--json` | Return machine-readable output without prompting. |
| `--yes` | Apply settings without prompting. |
| `--remove` | Remove the selected settings and restore GitHub as the default. Review workflow files separately. |

### couchmix release

Preview the repository, tag and [release method](/docs/publish/release/)
before you publish.

```sh
couchmix release v0.1.0 --dry-run
```

Remove `--dry-run` to publish. For GitHub, the kit pushes a tag if it finds a release
workflow. Otherwise, it builds and uploads from this computer using the
GitHub CLI. Use `--upload` to choose a local upload even with a workflow.
It accepts the same build options as `pack`. Use `--add-topic` only if
you want to add `couchmix-game` for older consoles that search by topic.

For itch.io the saved target controls publication. Use a stable version.
`--upload` overrides Actions for one local publication. Select a subset
locally with `--arch` and `--edition full` or `--edition demo`. A `--dir`
override must identify one target and edition and point to a clean folder
beneath the game. Use `--no-build` to package an existing export. GitHub
release notes, topic, repository and prerelease flags don't apply.

### couchmix submit

After publishing, run `couchmix submit` in your game checkout to
[request a catalog listing](/docs/publish/discovery/#submit-a-game).
For a GitHub game, the kit uses the signed-in GitHub CLI (`gh`) to read
the public default branch. For an [itch.io game](/docs/publish/discovery/#submit-an-itch-game)
it previews the public fields from your local manifest and verifies the
published project and channels. If `gh` is missing or signed out, use
`--dry-run` to preview the itch.io JSON and open a PR by hand. With
`gh` signed in, review the diff before confirming. The kit creates or
reuses a fork when needed and opens a pull request in `couchmix/catalog`.
You don't need a paired console.

```sh
couchmix submit --game pong --game snake --support pong --dry-run
```

| Option | Effect |
| --- | --- |
| `--repo OWNER/REPO` | Choose the GitHub repository explicitly instead of using the checkout's remote. |
| `--game SLUG` | Repeat for multiple games. GitHub uses one PR per repository, itch.io one per game. Submit each provider separately. |
| `--support SLUG` | Request the **Support developer** action for this game. Uses the [repository's funding links](/docs/publish/discovery/#offer-developer-support). |
| `--no-support SLUG` | Keep this game listed and turn off developer support. |
| `--dry-run` | Preview the changes without creating a fork, branch or pull request. |
| `--json` | Return machine-readable output for scripts. |
| `--yes` | Submit without asking for confirmation. |

Both support options apply only to GitHub. Repeat either option for additional slugs. When using `--game`,
include each slug whose support setting you want to change. New games
default to support off. To submit from a script, pass the game slugs
and `--yes`.

If `submit` is missing from `couchmix --help`, [check your kit version](/docs/start/install/#check-your-kit-version)
or [submit by hand](/docs/publish/discovery/#submit-by-hand).

## Manage the kit

| Command | What it does |
| --- | --- |
| `couchmix --version` | Show the installed version. |
| `couchmix upgrade` | Install the latest release (alias: `couchmix update`). |
| `couchmix completion --install` | Set up completion for detected shells. |
| `couchmix uninstall` | List the files it plans to remove and ask for confirmation. |
