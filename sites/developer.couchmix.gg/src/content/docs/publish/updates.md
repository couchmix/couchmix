---
title: Updates and pre-releases
description: A GitHub pre-release lets players opt into a public beta. Test the upgrade with existing saves before publishing a stable version.
---

For itch.io, skip to [stable channel updates](#itch-updates).

To test a new GitHub version with a smaller group, publish a pre-release. A
hyphen in the version marks it as a pre-release by default. A hyphen in
the game slug has no effect.

```sh
couchmix release v0.2.0-beta.1
```

Players on **Stable** can see that there's a beta on the game's page.
They keep getting stable updates until they opt in. The beta is still
public on GitHub. When you [upload from your computer](/docs/publish/release/#upload-from-your-computer),
you can override the tag's default with `--prerelease` or `--no-prerelease`.

## Try an update with an existing save

1. On the console, install your last stable release from GitHub. Play
   until you reach a save point, then close the game. A **Local Dev**
   build uses a different save.
2. Open **Game info → Details → Release channel → Pre-releases**.
   Choose **Update** when the beta appears.
3. Start the game. Check that you can load the old save and make more
   progress. Close and reopen the game to verify that it saved.
4. Switch back to **Stable**. If the stable version is older, choose
   **Install stable release**. Check what happens when that version
   opens a save from the beta.

The console keeps one installed version per game. All versions share the
same [saves and downloaded data](/docs/reference/storage/). If you change
the save format, keep a copy of the old save before converting it. If
your game finds a newer format it can't read, leave that save intact.

**Game info → Details → Switch version** lets a player choose a specific release. Installing
a pre-release this way also opts that game into pre-releases. To change
the default for all games, open **Settings → Updates → Pre-releases**.

## Publish the stable version

Commit and push your final changes. Give the stable version a new tag.

```sh
couchmix release v0.2.0
```

On the console, open **Game info → Details** and select **Check for update**
or **Update**. The console keeps the installed version until the new copy is
ready. Allow space for the download and the unpacked game, plus 256 MiB
of free space. The first [web game](/docs/build/web/) on a console also
needs room for the shared runtime. Other web games reuse it.

## How versions sort

Use tags such as `v0.2.0-beta.1`, `v0.2.0`, and `v0.2.1`. Couchmix sorts
by semantic version when all matching tags follow that format. Otherwise
the list uses publication dates.

For [games that share a repository](/docs/build/multiple-games/), the
console ignores the slug prefix when comparing tags. For example,
`pong/v1.0.0` is older than `v2.0.0`, even if you published it yesterday.
Keep increasing version numbers when you change how you tag releases.

Couchmix normally checks the latest 100 releases across the repository.
**Switch version** lists up to 20 compatible releases for one game. If
another game publishes often, an older game's last release can drop out
of that search.

## Itch updates

Use stable versions such as `v1.1.0`. If you push `star-hop/v1.1.0`,
Butler receives `v1.1.0`. A hyphen in the version is rejected. The console
checks the current build for the installed edition and target. GitHub
prerelease controls and the historical release picker don't apply.

1. Play the prior build on a test console and save progress.
2. Run `couchmix release --game star-hop v1.1.0 --dry-run`. Review the
   channels and remove `--dry-run` to publish. Check the report, especially
   for [new hidden uploads](/docs/publish/itch/#make-new-uploads-available).
3. Update with an authorized account. Verify saves on two profiles and
   test upgrading from a demo to the full game, including at the same
   version. Disconnect the network and check that the installed game still
   starts. A replacement build needs a fresh parental approval.

A routine version update needs no catalog PR. Run `couchmix submit --game star-hop --dry-run`
when listing fields change. Keep the numeric project ID and manifest slug
stable across updates and reinstalls.
