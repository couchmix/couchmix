# Catalog operations

Run from a reviewed launcher checkout with Python 3.11+ and a separate
checkout of `couchmix/catalog`. Keep `GH_TOKEN` in the environment for live
checks. The publisher reads GitHub metadata and raw manifests. It never
runs submitted code or follows a payment link.

```sh
export PYTHONPATH="$PWD/console"
python3 dev/catalog/publish.py ../catalog/repos
python3 dev/catalog/publish.py ../catalog/repos --review-against ../base/repos
python3 dev/catalog/publish.py ../catalog/repos --output /tmp/catalog-v1.json
python3 dev/catalog/check_freshness.py
python3 -m unittest discover -s dev/tests -p test_catalog.py
```

The first command validates all approval files offline. Review compares
against the base checkout and checks live provenance, listings and assets
for additions. Generation checks the live repository and manifest again.
An unavailable repository is omitted until a healthy rebuild. Inspect
the exclusions in the build log before diagnosing a missing game.

For approved games, the publisher uses only GitHub’s `fundingLinks` for
the repository, including inherited funding defaults. An explicit
`github: alice` becomes `https://github.com/sponsors/alice`. Check that
the destination works during review. The publisher never verifies a
Sponsors listing or falls back to the owner. An empty list leaves support
hidden. The built-in Actions token is sufficient.

## Publication checks

The catalog uses GitHub Actions failure notifications. If a scheduled run
never starts, there may be no notification. Run `check_freshness.py`
manually to inspect the anonymous endpoint and snapshot age. It reports
invalid data, future timestamps, network errors and expired support.

Inspect the catalog's **Publish** run and scheduled triggers. Fix access
or validation errors, then dispatch **Publish** from the current reviewed
main branch and rerun the check. Never refresh the timestamp on stale
links. At seven days the console hides support while retaining cached
discovery and play.

## Compatibility

Keep publishing `published/catalog-v1.json` with integer version 1 for
supported v1 clients. They ignore additive fields. A new eligibility rule
must also withdraw support in v1 where necessary. Breaking changes require
a separate filename and version. Test both against the same withdrawals.

## itch.io listings

Run the sibling publisher against the reviewed `itch/` approvals and a local
launcher checkout. It uses public itch.io project metadata and channel hints.
No login, GitHub credential or private game checkout is needed.

```sh
export PYTHONPATH="$PWD/console"
python3 dev/catalog/publish_itch.py ../catalog/itch
python3 dev/catalog/publish_itch.py ../catalog/itch --review-against ../base/itch
python3 dev/catalog/publish_itch.py ../catalog/itch --output /tmp/itch-v1.json
python3 -m unittest discover -s dev/tests -p test_itch_catalog.py
python3 -m unittest discover -s console/tests -p test_itch_directory.py
```

Validation alone is offline. Review checks only changed or added listings.
Publication rechecks each address, numeric game ID and compatible full
channel. It never downloads game files or copies prices, tokens or private
manifest fields into the snapshot. Check the logs for omissions.

Both snapshots are capped at 2 MiB. Each provider has its own publication
and freshness clock. At seven days the console disables checkout from an
itch.io listing while retaining cached browsing and installed games.
A failed itch.io publication leaves GitHub withdrawals free to proceed.
