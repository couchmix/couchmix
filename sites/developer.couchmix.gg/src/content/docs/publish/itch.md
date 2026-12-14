---
title: Publish on itch.io
description: The itch.io preview lets you publish a free game, paid game or demo while keeping the source private. Use Butler locally or a protected GitHub Actions workflow.
---

Keep your source private and ship a downloadable Couchmix build through itch.io.
You can publish locally without Git or GitHub, or build from a private GitHub
repository. Each game gets its own itch.io project. A demo and the full game
share a project, a manifest slug and a save format.

:::caution[Preview]
Use a kit that includes `couchmix publish-target`. Pilot distribution
depends on live tests of local Butler uploads and protected GitHub Actions
releases. Use a controlled project and keep uploads hidden while checking
their access settings. Preview consoles support public Search. Linking
and installs require a console with itch.io device authorization enabled.
New paid checkouts require separate activation.
:::

## Set up the project

1. [Create a downloadable project](https://itch.io/docs/creators/getting-started)
   on itch.io. Even a Couchmix web game needs a downloadable package. An
   embedded browser game alone won't work.
2. Choose a free game, pay what you want, or a [minimum price](https://itch.io/docs/creators/pricing)
   for the full game. Leave individually priced files and preorders out of
   this release. For sales, read the [payment options](https://itch.io/docs/creators/payments).
   Choose **Collected by itch.io** if you want itch.io to act as merchant of
   record. With direct payments, you take that role.
3. Copy the creator and project names from the public address. For example,
   `https://alice.itch.io/star-hop` becomes `itch:alice/star-hop`. Replace
   these examples with your own project. For a draft, pass `--game-id` with
   the number from **Edit game**. Never copy the secret draft link.
4. Keep one [couchmix.json](/docs/reference/manifest/) at your repository
   root. Try the game with `couchmix dev --game star-hop` before publishing.

## Make a clean export

The current [SDL3 starter](/docs/build/sdl3/) exports `bin/game` and the
contents of `assets/` to `dist/{arch}/full` when `COUCHMIX_EDITION=full`.
An itch.io release sets this automatically. A normal build leaves the
edition unset and skips the export.
For another engine, have your [build command](/docs/reference/config/#publish)
write the runnable files into an empty folder for each target and edition.
The paths inside each folder must match `exec` or `entry` in the manifest.
The kit adds the selected game’s manifest and can pick up your cover.

An optional demo needs a **separate export** that leaves out paid levels,
assets and code. Use `--demo-dir 'dist/{arch}/demo'` only after implementing
that build. The stock starter refuses to publish a demo until you provide one.
[Inspect each export](/docs/publish/package/#inspect-an-itch-export)
before releasing it. Anyone who can download the package can inspect or
copy it, including the JavaScript in a web game.

## Publish locally

[Install Butler](https://itch.io/docs/butler/installing.html) 15.32.0 or newer,
add it to your PATH and sign in to the creator account. This example builds
for both native targets. Select only CPUs your exporter supports. For HTML,
replace both `--arch` options with `--arch web`.

```sh
butler login
couchmix publish-target --game star-hop itch:alice/star-hop --mode local \
  --arch arm64 --arch amd64 --full-dir 'dist/{arch}/full'
couchmix release --game star-hop v1.0.0 --dry-run
couchmix release --game star-hop v1.0.0
```

The first command after login previews the changes before saving them to the
game folder’s `couchmix-dev.json`. The release dry run shows the plan and
prerequisites. The actual release builds each export, validates it and
prints its inventory. Butler pushes to the **numeric game ID** to keep an
address change from redirecting an upload.

For an existing export, run from the repository root and identify exactly
one CPU and edition. This also works for a local retry of an Actions build.

```sh
couchmix release --game star-hop v1.1.0 --upload --no-build \
  --arch arm64 --edition full --dir games/star-hop/dist/arm64/full
```

## Build with GitHub Actions

For the current native starter, the short setup command selects both CPUs
and Actions by default. For another game, supply `--mode actions`, the
target options and export paths as in the local example.

To generate the workflow, use a released kit or run `dev/couchmix-dev`
from a launcher source checkout at a publicly available commit. The
workflow pins the kit's version and SHA-256 or the exact source commit.
An unversioned development zipapp cannot supply this pin. Use
[`--mode local`](#publish-locally) if you cannot pin the kit or protect
release tags.

```sh
couchmix publish-target --game star-hop itch:alice/star-hop --dry-run
couchmix publish-target --game star-hop itch:alice/star-hop
```

- Use a private, non-fork repository. Protect tags matching `star-hop/v*`
  with a ruleset that limits creation and updates to trusted maintainers.
  An unprotected tag fails the workflow before publication. For native
  games, check that your account can use the
  [hosted runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
  for both CPUs. Native builds run in the SDK. HTML games build once on
  the Ubuntu runner using its Node.js toolchain outside the SDK.
- Add the [Butler credential](https://itch.io/docs/butler/login.html) as
  the Actions secret `BUTLER_API_KEY`. Keep it out of the checkout, workflow
  text, build scripts and game files.
- Review and commit `couchmix.json`, the selected `couchmix-dev.json`,
  `.github/workflows/release-star-hop.yml` and the inputs needed to build.
  If the workflow path already holds different content, the kit shows a
  diff and stops. Review the old workflow and move it aside yourself if
  appropriate. Review any other workflows that can publish from the same tag.
- Run `gh auth login` to let the kit check repository privacy before it
  pushes a tag. Run `couchmix release --game star-hop v1.0.0 --dry-run`
  to inspect the plan. Remove `--dry-run` to push `star-hop/v1.0.0`.
  If the kit cannot rule out a second publisher, review the triggers before
  tagging manually.

The [workflow](/docs/publish/workflows/#private-itch-builds) builds the tagged
commit. Open the Actions summary after the run, including after partial
failures. The same checklist appears in the terminal for local releases.

## Make new uploads available

**Every new channel starts hidden.** Adding an architecture or demo later
creates another channel. Pushing an update to an existing channel preserves
its visibility.

| Target | Full channel | Demo channel |
| --- | --- | --- |
| ARM64 | `couchmix-linux-arm64` | `couchmix-linux-arm64-demo` |
| AMD64 | `couchmix-linux-amd64` | `couchmix-linux-amd64-demo` |
| Web | `couchmix-web` | `couchmix-web-demo` |

1. Open the **Edit game** link in the report, or find the project on your
   [creator dashboard](https://itch.io/dashboard). Match each new channel
   to the report’s edition.
2. Keep full uploads at the project price. Mark **only demos** as free
   demos on itch.io. The channel name cannot set access rights.
3. Check the files and visibility before unhiding the intended uploads.
   Publish the project page when ready. Test [as a separate player](/docs/publish/itch-play/)
   who does not own the game. Confirm the demo works and the paid bytes
   remain unavailable to that account. Check a buyer separately.

Share `itch:alice/star-hop` for direct Search. A public listing in **Discover**
is optional. Preview it with `couchmix submit --game star-hop --dry-run`.
[Review the exact public fields](/docs/publish/discovery/#submit-an-itch-game)
before submitting.

## Troubleshooting and withdrawal

- **Draft or identity check failed.** Check the ID, URL and creator login.
  If the creator API cannot verify a draft, publish the page with all uploads
  hidden before retrying. Reconfigure a changed project explicitly.
- **Build failed.** Check the requested CPU and edition. For the native
  starter, install the native or cross compiler, Docker or Podman. Other
  engines need their own exporters. Ensure the build outputs the executable
  or HTML entry under the exact configured folder.
- **Partial release.** A channel may already be live even if another failed.
  Check completed, pending, failed and unattempted channels on the dashboard.
  Let pending work finish. On retry the kit compares the files with the remote
  build signature before skipping a channel at the same version. Use a
  [new stable version](/docs/publish/updates/#itch-updates) for changed bytes.
- **Wrong build or file visibility.** Hide the affected upload immediately
  in **Edit game** and correct the access settings. Replace bad bytes with a
  new version. To withdraw a listing, request deletion of its file in
  `couchmix/catalog`. Listing removal and upload visibility are independent.
  Existing local copies can still play offline.
