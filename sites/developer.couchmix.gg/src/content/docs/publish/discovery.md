---
title: Get your game into Discover
description: Players can find a game by its GitHub address or, on preview consoles, its itch.io address. Submit the game to the Couchmix catalog for review to appear in Discover.
---

Players can look up a published [GitHub](/docs/publish/release/) or
[itch.io](/docs/publish/itch/) game by its address. To reach more people,
submit the game to the [Couchmix catalog](https://github.com/couchmix/catalog).
Couchmix reviews each game individually, including free games.

:::caution[itch.io preview]
Direct Search by itch.io address works on preview consoles without
signing in or waiting for a catalog listing. Connecting a profile and
installing games require a console with the itch.io OAuth client enabled.
Starting a new paid checkout requires separate activation.
:::

## Find a game on your console

Open **Discover** to browse the catalog. In **Search**, type a few words
from the game's title, slug, description or repository name. Each word
must match the same game.

If someone sent you a game address, enter it directly in **Search**.
This also works for games outside the catalog.

| Enter | What you'll see |
| --- | --- |
| `alice/arcade` | Every game in Alice's public repository |
| `alice/arcade/pong` | Only the game with the slug `pong` |
| `itch:alice/star-hop` | A single public itch.io project |

For itch.io, follow [Play an itch.io game](/docs/publish/itch-play/) to
connect a profile, install a demo or buy a game.

For GitHub, open the game and choose **Install**, then **Play**. **View on GitHub**
shows the repository QR code. If the game offers **Support developer**,
select it to see a separate QR code and the destination domain. Check the
domain before opening the link on your phone. Support is optional.

Discover and Search evaluate each game's declared [hardware requirements](/docs/reference/hardware/#declare-requirements)
before download: consoles below a declared `memory_mb` or missing a required
`graphics` API disable Install with the exact reason, while `gpu_tier` and
`cpu_tier` minimums show a calm warning and still let players install and play.
Games without a `hardware` declaration show `Requirements: Not specified`.

## Submit an itch game

First [publish and check the uploads](/docs/publish/itch/#make-new-uploads-available).
You need a public project with at least one full Couchmix channel and a
kit with `publish-target`. You can preview the listing now. Before opening
a PR, check that [couchmix/catalog](https://github.com/couchmix/catalog)
has pinned a launcher commit with itch.io support in `.github/launcher-revision`
and published its first `itch-v1.json`.

```sh
couchmix submit --game star-hop --dry-run
couchmix submit --game star-hop
```

Check the URL, ID, channels and public fields in the preview. Review text
for private details. The kit reads the selected local manifest and public
itch.io data. Your private Git remote and launch command stay out of the
submission. With `gh auth login`, confirming opens a one-file pull request
in [couchmix/catalog](https://github.com/couchmix/catalog). Select multiple
itch.io games with repeated `--game` options for separate PRs. Submit
GitHub games separately. Funding flags apply only to GitHub.

If `gh` is missing or signed out, `--dry-run` still shows the proposed JSON.
Compare it manually with `itch/<game_id>.json` in the catalog. To submit
by hand, add or update that file in a catalog fork and open a PR.
Here is an example for game ID 123456.

```json title="itch/123456.json"
{
  "game_id": 123456,
  "project": "alice/star-hop",
  "slug": "star-hop",
  "description": "A two-player planetary platformer.",
  "players": 2,
  "hardware": {"memory_mb": 512},
  "content_rating": {"oars-1.1": {"violence-cartoon": "mild"}},
  "internet": false
}
```

The first five fields are required. Omit optional hardware, content rating
or networking fields when undeclared. An omitted rating and an explicitly
empty declaration have different meanings. Never include credentials,
private paths, checkout links, executable instructions or the full manifest.
Maintainers review creator authorization and public metadata. They may ask
you to link the PR from the public project page to establish control.

For a listing correction, submit the changed metadata. To delist, request
deletion of the game's JSON in a PR. Direct Search still works while the
project and compatible uploads remain public.

## Prepare your game

For GitHub, commit [couchmix.json](/docs/reference/manifest/) at the root of your
repository on the default branch. The catalog uses the title, description
and cover from this branch. When players open a game, the console uses
the release tag's details and artwork when available.

For example, Alice keeps two games in one repository.

```json title="couchmix.json"
{
  "games": {
    "pong": {
      "title": "Pong",
      "description": "Two players",
      "players": 2,
      "path": "games/pong",
      "exec": ["bin/play"]
    },
    "snake": {
      "title": "Snake",
      "description": "A shared maze",
      "players": 1,
      "path": "games/maze",
      "entry": "index.html"
    }
  }
}
```

Put covers in `games/pong/cover.png` and `games/maze/cover.png`. For a game
at the repository root, omit `path` and put `cover.png` next to `couchmix.json`.
Couchmix also accepts `cover.jpg` and `cover.jpeg`. Keep each image at or
below 2 MiB.

[Publish a build](/docs/publish/release/) for each game you want listed.
Test the direct lookup and installation before submitting. Snake's search
term is `alice/arcade/snake` because the slug comes from the key under
`games`, even when the folder has a different name.

## Submit a game

Sign in to the [GitHub CLI](https://cli.github.com/) with `gh auth login`.
Run this in your game checkout.

```sh
couchmix submit
```

Choose the games, decide whether to offer developer support, and check the
diff. When you confirm, the kit opens one pull request in `couchmix/catalog`.
New games default to support off. The kit leaves your game files and
releases alone.

For example, preview a submission for Pong and Snake with support enabled
only for Pong.

```sh
couchmix submit --game pong --game snake --support pong --dry-run
```

Remove `--dry-run` to submit. The reviewers check the project's origin and
release files. For support, explain how you're connected to the original
author or authorized publisher. Once approved, each game gets its own
tile after the catalog refreshes. Publish future versions as usual.
Run [`couchmix submit`](/docs/reference/cli/#couchmix-submit) again to add
another game or change support for a listed game.

If your kit doesn't recognize `submit`, [check its version](/docs/start/install/#check-your-kit-version)
or [submit by hand](#submit-by-hand). The `couchmix-game` GitHub topic is
only for older consoles that search by topic.

## Offer developer support

Put your funding options in `.github/FUNDING.yml` on the default branch
of the game repository. You can use a [GitHub funding platform](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/displaying-a-sponsor-button-in-your-repository).

```yaml title=".github/FUNDING.yml"
ko_fi: alice
```

You can also link directly to your own site. Replace the example URL with
your public HTTPS link. The entire URL must fit in the QR code (458 UTF-8
bytes). Use the ASCII form of the domain (Punycode for an internationalized
domain) so phones and the TV agree on the destination.

```yaml title=".github/FUNDING.yml"
custom: ["https://support.alice.example/arcade?from=couchmix#tip"]
```

Enable support for each game you choose with `couchmix submit`. The
publisher picks one eligible link for all supported games in the repository.
It checks Polar, Ko-fi, Buy Me a Coffee, custom links, Patreon, Open
Collective, Liberapay and GitHub Sponsors in that order. Other platforms
rank alongside custom links. Ties go to the first URL in alphabetical
order. Check the destination in the submission preview.

For GitHub Sponsors, set `github: alice` to send players to
`https://github.com/sponsors/alice`. Couchmix uses the account named in
the funding link, which can differ from the repository owner. It doesn't
verify that the page accepts sponsorships, so open it before submitting.
Custom HTTPS links stay exactly as written, even on `github.com`.

To change the link, edit `FUNDING.yml`. It updates on the next successful
catalog publication and console refresh, without another review or game
release. No changes to game code, game permissions or `couchmix.json` are
needed.

Couchmix uses only the funding links GitHub reports for the repository.
Deleting `FUNDING.yml` may restore your account's default links. If you
remove the last eligible link and have no defaults, the support button
disappears after the catalog refreshes, even if the owner has a public
GitHub Sponsors page.

To turn off support for just Pong and keep its listing, submit this
change for review.

```sh
couchmix submit --no-support pong
```

## Submit by hand

Without the GitHub CLI, open a pull request to
[`couchmix/catalog`](https://github.com/couchmix/catalog) in your browser.
Add or edit one file under `repos/` using the lowercase owner and repository
name separated by `--`. Read `id` and `owner.id` from
`https://api.github.com/repos/OWNER/REPO` and replace the example numbers
with those IDs.

```json title="repos/alice--arcade.json"
{
  "repo": "alice/arcade",
  "repo_id": 918273645,
  "owner_id": 123456,
  "games": {
    "pong": { "support": true },
    "snake": {}
  }
}
```

Keep the other games in an existing file. Use `{}` for a listing without
support. Keep payment links in the game repository's `FUNDING.yml`.

## Troubleshooting

**Direct search returns nothing.** Check the repository name, public
visibility and root manifest on the default branch.

**Direct search works, but keywords don't.** Check that the catalog
pull request has merged and includes the exact slug. Give the console
time to refresh. Games in the same repository need separate approvals.

**The tile appears without an Install button.** Check the
[archive filenames](/docs/publish/package/) on the published release. If
you've only published a beta, choose **Release channel → Pre-releases**
on the game's page. See [updates and pre-releases](/docs/publish/updates/).

**The support button is missing.** Check the game's approval and funding
link. Local Dev copies never show support. Older installations may need
an update or reinstall to record GitHub's repository and owner IDs.
Couchmix hides support when the console can't verify its clock or when
the catalog is seven days old. Cached browsing and installed games still
work.
