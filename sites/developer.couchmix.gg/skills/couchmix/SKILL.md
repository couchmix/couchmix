---
name: couchmix
description: Create or port a game for Couchmix, validate its manifest and build, playtest on a paired console, debug a run, or package a GitHub or itch.io release with the Couchmix dev kit.
---

# Build and test Couchmix games

Use the [documentation index](https://developer.couchmix.gg/llms.txt) to pick an engine guide. Check `couchmix --version` and the installed command's `--help` for version differences. See [installation](https://developer.couchmix.gg/docs/start/install.md) if the kit is missing.

## Select the right project

- For a fresh SDL3 game, use `couchmix new my-game --agents` in a new or empty location, then `cd my-game`.
- For a port, inspect the existing build, export directory and [engine targets](https://developer.couchmix.gg/docs/build/engines.md). Run `couchmix init --agents` in the game folder if it needs Couchmix files. Preserve existing workflows and game entries. Avoid `--force` unless the user wants to replace them.
- The repository's [couchmix.json](https://developer.couchmix.gg/docs/reference/manifest.md) maps stable game slugs under `games`. Choose one launch target per game, `exec` for native or `entry` for web. Renaming a slug changes the save location. The optional [couchmix-dev.json](https://developer.couchmix.gg/docs/reference/config.md) belongs in the game folder. Inspect its build command before executing it.
- See the [manifest schema](https://developer.couchmix.gg/schemas/couchmix.schema.json) and [dev settings schema](https://developer.couchmix.gg/schemas/couchmix-dev.schema.json). Use the kit for checks that require the filesystem, binaries or game context. Ask the author about unknown content ratings instead of guessing.

## Verify a change

For a requested [AI playtest on Linux](https://developer.couchmix.gg/docs/develop/ai-playtest.md), use [Couchmix Playtest](https://github.com/couchmix/couchmix-playtest) with a playable build. Follow its playtest skill and report the campaign path and any gaps. This works without a paired console.

1. Run `couchmix check --json`. Use `--game SLUG` to disambiguate games. Choose `--arch arm64`, `--arch amd64` or `--arch web` for an explicit target. On Pi 5, check 16 KiB alignment of native binaries and bundled libraries.
2. For a console playtest, use `couchmix find` and target the intended console with `--console NAME`. If pairing is needed, [game development access](https://developer.couchmix.gg/docs/start/pair.md) is sufficient for playtests, logs and stats.
3. Run `couchmix dev` from the game folder. Keep it running while editing. In another terminal target the same console for `couchmix logs --no-follow -n 100` and `couchmix stats --once --json`. Verify the run name and look for crashes or memory growth.
4. With full access and permission to control the display, reproduce issues with a free controller slot, for example `couchmix input --pad 2 a right:500ms`. Inspect `couchmix screenshot -o frame.png` and disconnect with `couchmix input --pad 2 disconnect`. Avoid capturing unrelated console activity. Press `q` to end the watcher.
5. Report which build, inputs and device were tested. If no console was available, distinguish the local checks from unverified gameplay. Consult [troubleshooting](https://developer.couchmix.gg/docs/develop/troubleshooting.md) for failures.

## Package and publish

- For [GitHub](https://developer.couchmix.gg/docs/publish/release.md), run `couchmix pack` for each desired target and inspect the archives. Check the release workflow.
- For [itch.io](https://developer.couchmix.gg/docs/publish/itch.md), check the saved destination. [Inspect a clean export](https://developer.couchmix.gg/docs/publish/package/#inspect-an-itch-export) per CPU and edition, for example `couchmix pack --arch arm64 --no-build --dir dist/arm64/full`. Check that demos exclude paid content.
- Preview with `couchmix release v0.1.0 --dry-run`, substituting the intended version. The preview skips the build. Only run the real release when publishing that version and destination is authorized. Catalog submission is separate.
