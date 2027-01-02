# Developing games for Couchmix

Build [web games](#web-games) or native Linux ARM64 and AMD64 games on your laptop and sync them to a Couchmix console over SSH.

## Install and pair

Run the release installer with `sh install.sh` on macOS or Linux, or `. ./install.ps1` in PowerShell. The installer adds `couchmix` to PATH and configures shell completion. From this checkout, run `dev/couchmix-dev` directly with Python 3.11 or later.

On the console, turn on **Settings → About → Developer mode**. On the laptop, run `couchmix find`. Choose the access this laptop needs.

- **Game development only** works with parental controls. Run `couchmix pair --development` for limited access through the console's agent without a shell. Check the laptop name and key fingerprint on the TV. Type the TV's six digits into the laptop. Once the codes match, review the warning, choose **Approve** and enter the parent PIN on the TV if prompted.
- **Full console access** grants a shell that can read profile credentials, including itch.io tokens. Reserve it for trusted administrators. Run `couchmix pair`, type the TV code, then choose **Allow** on the TV once the codes match. Pairing during setup with `couchmix flash` or `couchmix prepare-card` also grants full access. To pair before first boot, mount the freshly flashed SD card's FAT boot partition and run `couchmix prepare-card`. Add `--wifi SSID` to configure Wi-Fi.

### Game development with parental controls

The kit uses a separate SSH key and the console's installed agent. If the console is already paired, add `--console ID` to `couchmix pair --development`. This selects game development in the kit. Revoke any existing full access separately on the console. An older console that lacks the agent needs an update.

Anyone using the approved laptop can run `couchmix dev`, `run` and `push` for any profile. The console runs each build in the game sandbox. On your laptop, review a downloaded project's build commands before running them. Projects with the same slug update the same Local Dev game. Each profile keeps its own saves and play history. GitHub releases have separate approvals.

A watch can restart its own playtest. After a profile change, sleep, reboot or dropped connection, run the command again. No new approval is needed. The Local Dev shelf is visible during a session. Playtest logs and performance data are shared across profiles, so keep secrets out of game logs. `logs` and `stats` exclude GitHub games and system diagnostics. Resetting saves, sending controller input and taking screenshots require full access.

Internet starts off even if the game requests it. Under **Settings → System → Game development**, choose **Local Dev internet access** for a per-game decision that survives edits. To end a laptop's access, open **Game development laptops**, select the laptop and confirm revocation. This ends its connections and playtests and preserves projects and saves.

## Flash a console over USB

```sh
couchmix flash --wifi "Home Wi-Fi"
```

Run this as your usual user. The CLI finds the board, verifies the image and USB tools, shows the target model and capacity, and asks before erasing it. It creates or reuses your Couchmix SSH key and adds its public half and a fresh pairing secret to the boot partition. Enter the Wi-Fi password at the prompt, or omit `--wifi` to use Ethernet. After first boot, run `couchmix dev` from your game folder.

| Board | Connect to the computer | Storage written |
| --- | --- | --- |
| Raspberry Pi 5 | Remove power, hold the Pi’s Power button, and connect a USB-C **data** cable. | An inserted microSD or attached NVMe that the Pi exposes over USB. For NVMe, the Pi firmware must already support booting from it. |
| Radxa ROCK 5C | Remove power and microSD. Install eMMC, short the MaskROM pins, connect the upper blue USB-A OTG port to the computer, and apply USB-C power. Release the short after detection. | The installed eMMC module. Verify the model on the board, since multiple Rockchip boards share its USB ID. |
| [AYN Odin 2 Portal](https://couchmix.gg/devices/ayn-odin-2-portal/) | On the powered-off Portal, hold Volume Down and Power to enter Fastboot. Connect the bottom USB-C port with a data cable. | Internal storage. Back up Android before the first install, even for dual-boot. Use the [Odin image and bootstrapper](../image/README.md#ayn-odin-2-portal--odin-3). |
| [AYN Odin 3](https://couchmix.gg/devices/ayn-odin-3/) | On the powered-off Odin 3, hold Volume Down and Power to enter Fastboot. Connect the bottom USB-C port with a data cable. | Internal storage. Back up Android before the first install, even for dual-boot. Use the [Odin image and bootstrapper](../image/README.md#ayn-odin-2-portal--odin-3). |

You can also flash a card reader or external enclosure. Supply the **whole drive** and a board or image. Examples below use Linux device names.

```sh
couchmix flash --board rock5c --device /dev/sdX
couchmix flash --board pi5 --image ./couchmix-launcher-pi5.img.xz
```

`--image` accepts local `.img` and `.img.xz` files. Keep the matching `.sha256` beside the file for verification. Without `--image`, the CLI looks up the latest stable published image for the board (pass `--prerelease` to allow weekly snapshots or pre-releases). Pass `--no-prepare` for a stock image, or `--system` to grant the console user passwordless sudo. Scripts can pass `--yes` and read Wi-Fi credentials with `--wifi-psk-stdin`. For direct RK3588 eMMC flashing, pass `--board rock5c` or `--board opi5b`. Both boards report USB ID `2207:350b` in MaskROM mode.

The first flash over USB recovery downloads the USB tool and firmware for your board. The kit verifies their pinned SHA-256 on download and on cache reuse. macOS and Linux store them under `$XDG_CACHE_HOME/couchmix/flash-tools` (default `~/.cache/couchmix/flash-tools`). Windows uses `%LOCALAPPDATA%\couchmix\flash-tools`. After the first download, use `--image` with a local image for an offline flash.

For the [Orange Pi 6](../image/spike/opi6/README.md), use a microSD card reader or external NVMe enclosure and select the whole drive for both flashing and offline repair. On macOS, use `diskutil list` and substitute the whole drive's `/dev/diskN` path. The kit does not support direct USB recovery on this board.

```sh
couchmix flash --board opi6 --device /dev/sdX
```

For an [x86-64 PC](https://couchmix.gg/devices/x86-64/), write the live USB with `couchmix flash --board x86_64 --device /dev/sdX`. Boot the PC from that drive to try Couchmix, install to internal storage, or repair an existing installation while preserving games and saves.

Raw disk writes use a scoped sudo or UAC prompt. On Windows, an unbound Pi recovery device uses Raspberry Pi’s signed WinUSB package. Windows can also ask you to trust Raspberry Pi as the package publisher. An unbound ROCK 5C uses the Microsoft WinUSB driver included with Windows. Linux may also request sudo for USB recovery access. RK3588 USB flashing needs temporary space for the **uncompressed image**. Pi and card-reader flashing stream the image and stage its FAT partition for provisioning.

For an offline tool installation, point `COUCHMIX_FLASH_TOOLS_DIR` at a trusted directory with `rpiboot` and `mass-storage-gadget64/{boot.img,bootfiles.bin,config.txt}` for Pi 5, or `rkdeveloptool` and `rk3588_spl_loader_v1.22.114.bin` for either RK3588 board. Windows executable names end in `.exe`; a first-time driver bind also needs `rpiboot-winusb.inf` and its `.cat`, or `bind-rockusb.exe`, respectively. To use a compatible USB tool already installed on PATH with the kit’s verified firmware, set `COUCHMIX_FLASH_USE_PATH=1`.

For board-specific photos and recovery instructions, see the [Raspberry Pi USB boot guide](https://github.com/raspberrypi/usbboot#raspberry-pi-5-pi-500-and-pi-500) and [Radxa’s ROCK 5C MaskROM guide](https://docs.radxa.com/en/rock5/rock5c/low-level-dev/maskrom/linux#enter-to-maskrom).

## Repair an A/B console

Connect the board over USB as above or insert its card into a reader. Select the matching board when starting repair.

```sh
couchmix flash --repair --board pi5
```

Repair installs the latest signed stable release into both system slots, restores slot A as the boot default, and preserves the DATA partition containing games, saves and console settings. Supply `--version vX.Y.Z` to select a specific published release. Choose a version compatible with your saved data. The kit verifies the release before opening the disk writer and checks both GPT copies against the expected A/B layout. Single-root v0.1.0 media require a backup and full flash.

On the Odin 2 Portal and Odin 3, use a release with Fastboot repair support. Its first boot resets the update journal and the boot selector while keeping the existing panel and partition settings. If the device starts in slot B or an unfinished trial, it restarts once more into slot A. Older bundles that lack this first-boot step only replace the two system slots.

To repair offline, keep the bundle, its matching `-manifest.json` and `-manifest.json.sig` in one directory and pass the bundle to `--image`. For a local test build signed with a development key, explicitly name the trusted OpenSSH allowed_signers file from the candidate build. Public releases use the kit's embedded signing keys.

```sh
couchmix flash --repair --board pi5 --image ./couchmix-ota-pi5-v0.2.0.tar.zst
couchmix flash --repair --board pi5 --image ./couchmix-ota-pi5-v0.2.0-beta.1.tar.zst --repair-signers ./update-signers
```

Repair stages the system images in the Couchmix user cache. To use a different drive, set `TMPDIR` to a directory on it. Repair checks free space before transferring the bundle and falls back to the user cache if `TMPDIR` is too small. For the current layout, allow 8.5 GiB on Pi 5 or 8 GiB on ROCK 5C, plus the compressed download and 16 MiB. ROCK reserves at least 128 MiB for USB card-partition readback in place of the download. The temporary files are removed when repair exits.

The computer needs OpenSSH with `ssh-keygen -Y`. Repair can decompress with Python 3.14's standard zstd module, a `zstd` command on PATH, or a zstd-capable `bsdtar` (including a system `tar` based on libarchive). The kit's bundled Python 3.13 needs an external decoder. If the system tar lacks zstd support, use `brew install zstd` on macOS or add the official `zstd.exe` to PATH on Windows. A Windows machine also needs the OpenSSH Client optional feature. [Zstandard releases](https://github.com/facebook/zstd/releases)

## Start a game

For an existing game, run `couchmix init` in its folder. The CLI recognizes web games, the native starter, CMake, Make, Rust, Go, Zig, Godot 4, Defold, .NET and plain game folders. It writes `couchmix-dev.json`, a repository-root `couchmix.json` and a GitHub release workflow. Use `--template` to override detection or `--no-workflow` to skip the workflow. Use `--force` to regenerate the selected entry and its local settings and workflow. Other games keep their entries. For an old flat manifest, `couchmix init --force` replaces the file from scratch. Save any custom settings you want to keep first.

### Web games

Put the static HTML, JavaScript and assets in one folder. From that folder, run the following commands.

```sh
couchmix init --template web
couchmix check --arch web
couchmix dev
```

The generated `couchmix.json` selects `index.html`. Every game needs a manifest, including for local play. To start on a different page, change `entry` under the game's key, for example `"entry": "play/start.html"`. Web games omit `exec` and `env`.

Press `q` to end the session. Run `couchmix push --launch` to keep the game on the TV or `couchmix pack --arch web` to create `build/<slug>-web.tar.gz` for both CPU architectures. See the [web game guide](https://developer.couchmix.gg/docs/build/web/) for controller input, saves, media and browser limits.

For npm projects with a build script, the generated release workflow builds once and packages `dist/`. To pack an existing build locally, run `couchmix pack --arch web --dir dist --no-build`. Set `entry` relative to the contents of `dist/`. Local Dev follows Git's ignore rules and syncs the selected game folder. To playtest an ignored build, copy the contents of `dist/` into a separate folder outside the repository and run the three commands above there.

With game development access, the console downloads the shared runtime on first launch if needed. With full console access, `dev`, `run` and `push` can install it over SSH even when only the laptop has internet access. The kit verifies the size and SHA-256 specified by the console on both download and cache reuse. If both devices are offline, the console needs the runtime installed or the laptop needs the matching bundle cached. Syncing to a console that already has the runtime skips the download. A new OS release can require a different bundle.

The cache lives under `$XDG_CACHE_HOME/couchmix/runtimes/web/` on macOS and Linux (default `~/.cache/couchmix/runtimes/web/`) or `%LOCALAPPDATA%\couchmix\runtimes\web` on Windows. Each SHA-256 has its own directory.

### Native games

```sh
couchmix new my-game
cd my-game
couchmix check
couchmix dev
```

The starter builds its SDL3 game for the connected console. `couchmix dev` passes the target to the build as `COUCHMIX_ARCH`. Each player can move with the left stick or D-pad, hop with A, and change color with B. Editing `src/main.c` triggers a rebuild on the laptop. To publish it, push the project to a public GitHub repository and run `couchmix release v0.1.0`. The included workflow builds the game and publishes `<slug>-linux-arm64.tar.gz` and `<slug>-linux-amd64.tar.gz` on the same release. After publication, share `owner/repo/slug` or [submit the game to Discover](#submit-to-discover).

Every native game requires an `exec` array in `couchmix.json`, including for local playtests. Check the program path generated by `init` against your build. Its first element names a Linux executable or a script with a shebang, relative to the built game folder. Remaining elements are arguments. A single-game repository can use this manifest.

```json
{
  "games": {
    "pong": {
      "title": "Couch Pong",
      "exec": ["bin/pong", "--fullscreen"],
      "players": 2
    }
  }
}
```

### Project configuration

The game key (here `pong`) is its slug. It defaults to the folder name in lowercase. Keep it stable across versions. Local Dev uses `dev:pong`, even if the folder has a different name. Place `cover.png`, `cover.jpg` or `cover.jpeg` in the game folder. Optional laptop configuration goes there too, in `couchmix-dev.json`.

```json
{
  "build": "python3 build.py",
  "watch": ["src/**/*", "assets/**/*", "couchmix.json"],
  "console": "couchmix@couchmix.local"
}
```

The build runs on your laptop. Include its output in the game folder and keep the launch files visible to Git’s ignore rules. Each sync sends changed files and atomically publishes a complete directory to the console. Saves persist across updates.

## Develop several games in one repository

Run `couchmix init` in each game subfolder of a Git checkout, or use `couchmix new games/pong` to create a starter there. Each command adds a game to the same root `couchmix.json`. The optional `path` is relative to the repository root and defaults to `.` for a game at the top level.

```json
{
  "games": {
    "pong": {"path": "games/pong", "exec": ["bin/pong"]},
    "racer": {"path": "games/karts", "entry": "index.html"}
  }
}
```

Use `--game` with `dev`, `run`, `push`, `check`, `rate`, `pack`, `publish-target`, `release` or `submit`. If omitted, the CLI selects the only game or the closest game folder at or above the current directory. Pass the slug explicitly when games share a folder. A build runs in the selected game’s folder. Relative `--dir` and `-o` paths are relative to where you run the command.

With [`couchmix submit`](#submit-to-discover), repeat `--game` to list several games from the same repository.

```sh
couchmix check --game pong
couchmix dev --game racer
couchmix pack --game pong --dir games/pong/dist
cd games/karts
couchmix push --launch
```

Each sync or archive contains a root `couchmix.json` with just the selected entry. The kit omits the repository-relative `path` so the copy works as a standalone game. It ignores any manifest in `--dir`. A cover already in the built folder takes precedence over the game folder’s cover.

The kit skips nested game directories when watching, syncing or packing a game's source tree. Two entries pointing at the same directory share its files. In this example, `couchmix pack --game racer --arch web` packages `games/karts/index.html` and its assets in `racer-web.tar.gz`.

## Playtest and deploy

| Command | Result |
| --- | --- |
| `couchmix dev` | Play on the TV, follow logs and performance, print a post-playtest hardware summary on clean ≥10 s exits, and restart on edits. Supports `--gpu-tier`, `--cpu-tier`, and `--memory-max`. |
| `couchmix run` | Sync and launch once. Add `--wait` to keep the console from dimming or pausing the game without input and print the post-playtest hardware summary on exit, `--gpu-tier` / `--cpu-tier` / `--memory-max` to test lower hardware profiles, or `--reset-save` to start with a fresh save. |
| `couchmix prepare-shaders` | Sync and run the game's `prepare_shaders` hook in the prepare jail, printing logs and Mesa shader cache stats. |
| `couchmix push` | Keep the game in the library. Add `--launch` to play immediately. |
| `couchmix rate` | Describe the selected game's [content and interactive features](../sites/developer.couchmix.gg/src/content/docs/reference/manifest.md#content-and-interactive-features) for families. |
| `couchmix check --json` | Validate hardware (`gpu_tier` / `cpu_tier`) and content declarations, build and check the selected launch target locally. |
| `couchmix input --pad 1 a right:500ms` | Send controller input to the console. |
| `couchmix screenshot -o frame.png` | Capture the TV output. |
| `couchmix logs --no-follow` | Print the latest run’s log. The default follows new output. |
| `couchmix stats --once --json` | Report CPU time, memory and GPU memory when available. |

Use `couchmix use` to choose among paired TVs and `couchmix forget` to remove a local pairing. `couchmix upgrade` (or `couchmix update`) updates the installed kit and `couchmix uninstall` removes it.

### Playtest with an AI agent

[Couchmix Playtest](https://github.com/couchmix/couchmix-playtest) runs a native or web build on Linux without a paired console. Use the [starter prompt](../sites/developer.couchmix.gg/src/content/docs/develop/ai-playtest.md#start-a-playtest) to have an agent play the game and report issues with screenshots and clips.

### Playtest with family profiles

Set `"multi_profile": true` and `"players": 2` or higher in the game entry.
After creating the profiles on the console, try two players and then a
solo run with the second player.

```sh
couchmix run --players 1:Chris,2:Leo
couchmix run --players 1:Leo
couchmix dev --players 1:Leo,2:guest --reset-shared-save
```

Use controller numbers 1–4 and a profile name or ID. The console resolves
names without sending the roster to a development laptop. The special
name `guest` selects a temporary player. Each controller number and
non-Guest profile can appear only once. Without `--players`, the first
connected controller uses the active profile (or Guest) and the others play as Guests
up to the game’s limit.

`--reset-shared-save` needs full console access. It clears only this
Local Dev game's shared records before the first launch. Edits in a watch
session keep new records. `--reset-save` still clears only the active
console profile's save. See the [multiplayer guide](../sites/developer.couchmix.gg/src/content/docs/build/multi-profile.md)
for live joins and personal saves.

## Publish on itch.io

[Publish from a private checkout](https://developer.couchmix.gg/docs/publish/itch/) with a preview kit that includes `publish-target`. A local release uses Butler 15.32.0 or newer and needs no GitHub account. Public Search works on itch.io preview consoles without sign-in. Linking and online installs need an [OAuth client approved for device authorization](../console/ITCH-ROLLOUT.md). New paid checkouts require separate activation.

```sh
butler login
couchmix publish-target --game star-hop itch:alice/star-hop --mode local \
  --arch arm64 --arch amd64 --full-dir 'dist/{arch}/full'
couchmix release --game star-hop v1.0.0 --dry-run
couchmix release --game star-hop v1.0.0
```

Use `--arch web` alone for HTML. Confirm the numeric project ID from **Edit game**. For drafts use `--game-id`. Inspect settings with `couchmix publish-target --game star-hop`. Add `--remove` to restore the default GitHub destination and review remaining workflows manually.

The selected game’s `couchmix-dev.json` stores non-secret settings by slug. The exporter receives `COUCHMIX_BUILD_PROFILE=release`, `COUCHMIX_ARCH` and `COUCHMIX_EDITION`. Provide separate runtime-only exports for each CPU and edition. Add `--demo-dir 'dist/{arch}/demo'` only with a real demo exporter. Check the file inventory for private material, including files ignored by Git. A buyer can inspect the installed game.

The current SDL3 starter creates `dist/{arch}/full` when `COUCHMIX_EDITION=full`. Ordinary builds omit the edition. Use `pack` for a general archive inspection. An itch.io release applies stricter checks to the clean export and adds a separate release descriptor.

For a private, non-fork GitHub repository, `--mode actions` generates a workflow pinned to a released kit or a public launcher source commit. Native builds use the SDK. HTML builds use the runner's Node.js toolchain outside the SDK. Protect `star-hop/v*` tags, set the Actions secret `BUTLER_API_KEY` and commit the configuration, manifest and workflow. Use `gh auth login` before tagging. An unprotected tag fails the workflow. Choose `--mode local` if you cannot protect tags or pin the kit. The workflow validates the matrix and hands the verified packages to a separate publisher. Only the Butler step receives the secret.

New channels start hidden. Use the report’s **Edit game** link to keep the full files at the project price and mark **only demo files** as free demos. Unhide the intended uploads and [test access as another player](https://developer.couchmix.gg/docs/publish/itch-play/). Repeat for new CPUs and demos. Players can enter `itch:alice/star-hop` directly in Search.

Preview an optional listing with `couchmix submit --game star-hop --dry-run` even if `gh` is missing or signed out. Check the [public approval fields](https://developer.couchmix.gg/docs/publish/discovery/#submit-an-itch-game). Wait until the catalog pins an itch.io-capable launcher and publishes `itch-v1.json` before opening one PR per game.

## Publish a release

Without an itch.io target, the CLI publishes to GitHub.

| Command | Result |
| --- | --- |
| `couchmix release v0.1.0` | Tag the committed project and push the tag. The release workflow builds the game and publishes it. |
| `couchmix release v0.2.0-beta.1` | The same, as a pre-release. Only players who opt in to pre-releases get it. |
| `couchmix release v0.1.0 --upload` | Build, pack, and publish from this computer with the GitHub CLI (`gh`). This is the default without a release workflow. |
| `couchmix pack --json` | Build, validate, and write the release asset locally in `build/`. Add `--dir dist` for a build output folder. |

`pack` produces `<slug>-web.tar.gz` or `<slug>-linux-<arch>.tar.gz` in the game folder’s `build/` directory. Use `-o` with an existing directory or the exact archive filename. For each subfolder, `init` generates a scoped workflow such as `.github/workflows/release-pong.yml`. With that workflow, `couchmix release --game pong v0.1.0` pushes `pong/v0.1.0`. A dash in the version, such as `pong/v0.2.0-beta.1`, marks a pre-release. Dashes in the game key have no effect.

For a shared release, upload each game with the same version (for example, `couchmix release --game racer v1.0.0 --upload`). Uploads keep the tag exactly as given. Keep version numbers increasing when switching between shared and scoped tags. The console compares the version after removing the game prefix.

`release` requires the selected game in the root manifest. It warns if the repository is private or the game folder lacks a cover. Use `--add-topic` to add `couchmix-game` for older consoles that search by topic. `--dry-run` shows the plan without changing anything. `--notes` and `--notes-file` replace GitHub's generated release notes. See the guides to [release workflows and the SDK](https://developer.couchmix.gg/docs/publish/workflows/) and [updates and pre-releases](https://developer.couchmix.gg/docs/publish/updates/).

### Maintaining the release action

Game repositories release with [`couchmix/release-action`](https://github.com/couchmix/release-action), a separate repository holding one Docker action. It runs `couchmix github-action` (hidden from the help) in `ghcr.io/couchmix/sdk:v1`. `dev/kit/action.py` turns the action's inputs into `couchmix release --upload` flags and writes its outputs. The logic lives here, and the action repository holds little more than `action.yml`, so a change to the CLI reaches game repositories when the SDK image is rebuilt.

`.github/workflows/sdk-image.yml` builds the SDK image for both architectures, smoke-tests it (including `couchmix github-action` against a stand-in `gh`), and publishes it from `main`. The GHCR package must be public so other repositories' workflows can pull it. The action’s optional `game` input selects a key in `couchmix.json`. Its `dir` input identifies a built folder relative to the repository root. Omit it to pack the selected game folder. GitHub passes these as `INPUT_GAME` and `INPUT_DIR`. The optional `arch` input (`INPUT_ARCH`) accepts `auto` (the default), `arm64`, `amd64` and `web`. A scoped tag does not select a game. Coordinate updates to the action’s inputs and its `v1` tag with publication of the matching SDK image.

## Submit to Discover

For GitHub, after the release is available, enter `owner/repo` on the console to find all the games in that public repository or `owner/repo/slug` for one. To request a listing in Discover and keyword search, sign in with `gh auth login`, then run `couchmix submit` in the checkout. Choose the games and confirm the diff to open a pull request in [`couchmix/catalog`](https://github.com/couchmix/catalog). New listings default to support off.

For example, preview a submission for Pong and Racer with support for Pong only.

```sh
couchmix submit --game pong --game racer --support pong --dry-run
```

Remove `--dry-run` to submit. After review, both games can appear in Discover. Players can use **Support developer** on Pong's page to scan a funding link on their phone. Set your funding options in `.github/FUNDING.yml`. See the [submission guide](https://developer.couchmix.gg/docs/publish/discovery/) for supported links, manual submissions and older kits.

## Verify the kit

```sh
./scripts/test.py dev
python3 dev/build-zipapp.py -o /tmp/couchmix.pyz
python3 /tmp/couchmix.pyz new /tmp/my-game
python3 /tmp/couchmix.pyz -C /tmp/my-game check
```
