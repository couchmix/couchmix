# itch.io pilot and verification

Keep `CLIENT_ID` empty and `BUY_INSTALL` off in public images until the
corresponding live checks below pass. Couchmix uses itch.io's
[device authorization grant with PKCE](https://itch.io/docs/api/oauth#qr-code-login-device-authorization-grant).
The phone opens itch.io directly. The console polls for approval and
exchanges the authorization code for a token. This works across networks
without a console listener, hosted callback, client secret or publisher key.
[Player instructions](../sites/developer.couchmix.gg/src/content/docs/publish/itch-play.md)
and [creator instructions](../sites/developer.couchmix.gg/src/content/docs/publish/itch.md)
cover the two sides of the pilot.

## What the offline tests establish

| Path | Evidence and limits |
| --- | --- |
| Publishing | The private workflow and local release tests stage two files per edition, exercise a fake Butler and verify the proposed catalog diff. The SDK smoke checks compile locally and cross-compile. Real Butler 15.32.0 was also checked against a local mock API for numeric project ID status, channel selection, `push-preview` and `push --dry-run`. No live upload took place. |
| Linking | The supervisor socket tests use a simulated itch.io API to check S256 PKCE, poll timing, rate limits, network interruptions, denial, expiry, cancellation and account replacement. Offscreen Qt tests decode the QR at 720p and 1080p and check that the comparison code fits. Real phones and the live API still need verification. |
| File access | The socket fixture uses game `123456`, demo build `8203` and full build `8202`, both marked `v1.0.0`. A second full build `8204` exercises unchanged labels. The non-owner can install a demo. The full download waits through key visibility and file denial, then transfers once when authorized. |
| Persistence | A failed replacement leaves the old grant and demo intact. After a successful upgrade the save survives, a fresh approval is needed and the installed game can be opened without a credential. Two successive library initializations check recovery. |
| Platform | Fixtures cover native arm64, amd64 and web packages. Real ARM, phone, storage service, protected tag publishing and A/B hardware checks remain outstanding. |

These identities are synthetic. Never use them in a live test. Run the
following from the launcher checkout with PySide6, zxing-cpp and
the website dependencies installed. The browser tests cover the console
report form. See the [browser setup](../sites/couchmix.gg/README.md) and
[companion validation](../dev/catalog/README.md) for prerequisites.

```sh
./scripts/test.py
python3 dev/build-zipapp.py -o /tmp/couchmix-itch.pyz
python3 -I /tmp/couchmix-itch.pyz publish-target --help
python3 -I /tmp/couchmix-itch.pyz release --help
python3 -I /tmp/couchmix-itch.pyz submit --help
python3 -m unittest discover -s sites/couchmix.gg -p 'test_*.py'
python3 sites/couchmix.gg/build.py
python3 sites/couchmix.gg/build.py --check
sites/couchmix.gg/pairing-tests/run.sh
(cd sites/developer.couchmix.gg && npm ci && npm run build && python3 check_site.py)
```

Run the companion checks from the same launcher checkout, setting
`CATALOG` to the corresponding [catalog checkout](https://github.com/couchmix/catalog).

```sh
export LAUNCHER="$PWD"
export CATALOG="$HOME/Code/catalog"
(
  set -e
  cd "$CATALOG"
  export PYTHONPATH="$LAUNCHER/console:$LAUNCHER/dev/catalog"
  python3 "$LAUNCHER/dev/catalog/publish.py" repos
  python3 "$LAUNCHER/dev/catalog/publish_itch.py" itch
  python3 -m unittest discover -s .github/scripts
  python3 -m unittest discover -s "$LAUNCHER/dev/tests" -p test_catalog.py
  python3 -m unittest discover -s "$LAUNCHER/dev/tests" -p test_itch_catalog.py
  python3 -m unittest discover -s "$LAUNCHER/console/tests" -p test_itch_directory.py
)
```

## Release sequence

1. Land the launcher changes. Pin the companion catalog's
   `.github/launcher-revision` to the permanent 40-character launcher
   commit in the infrastructure change. Recheck both providers with that
   checkout before merging. Publish separate `catalog-v1.json` and
   `itch-v1.json` files. Confirm each advances independently, including
   withdrawals, and check GitHub from a previous console. Add real listings
   in separate reviewed changes after the first successful publication.
   Direct public Search by address works independently of this catalog
   and the OAuth app.
2. **Before distributing the kit to pilot creators**, pass the two creator
   gates below with the candidate CLI and SDK. Use a controlled project with
   the creator's permission, owned by someone other than the OAuth app
   owner. Keep initial uploads hidden. Verify the demo and full settings in
   the dashboard before exposing any files for player testing.
3. In [itch.io OAuth settings](https://itch.io/user/settings/oauth-apps),
   set Couchmix Launcher's redirect URI to `urn:itchio:poll`. Confirm
   itch.io has deployed device authorization for the approved public client
   `52aefcf0ac545f58f5906298b2ce0a0c`. Set that `CLIENT_ID` in
   [itch_config.py](supervisor/itch_config.py) for a controlled test image.
   No website deployment is required. Request only
   `profile:me profile:owned game:view:uploads`. Keep `BUY_INSTALL = False`
   while testing linking, demos, free installs, existing purchase recovery
   and authorized downloads.
4. Once linking and file access pass, enable the public client ID in a
   separate change. Set `BUY_INSTALL = True` in a controlled pilot image
   for the checkout gate. Keep it off in public builds until all gates pass.
5. Record the following evidence in a restricted release test report using
   build IDs, results and timings. Exclude account identifiers, tokens, QR
   codes, verification URLs, OAuth codes, PKCE verifiers, HTTP request
   targets and signed links. Keep payment, publication and account changes
   under the respective owner's control. Use the hardware claim procedure
   in the [console guide](README.md)
   on shared systems.

## Live gates

All rows start **unverified**. Mark each passed or failed against the pilot
revision. Do not count a claimed key as a completed checkout.

| Check | Required result |
| --- | --- |
| Creator, local Butler | Use the real service and Butler 15.32.0 to verify the numeric destination, upload full and demo builds, and match the returned channels and build IDs to the dashboard. Confirm new channels are hidden and existing visibility survives an update. Test pending builds, retry after partial publication and unchanged files. |
| Creator, private Actions | Generate the workflow from a released kit or a public launcher commit. In a private non-fork repository, confirm an unprotected tag fails before publication. Push a protected game tag and verify native builds in the SDK and a separate HTML release on the host runner. Check the matrix, artifacts, uploads and report. Only the publisher's Butler step should receive `BUTLER_API_KEY`. Check logs and packages for leaks. |
| Device authorization | Confirm `/oauth/device` and `/oauth/device/poll` accept `Accept: application/vnd.itch.v2` and return snake_case fields. Use an ordinary third-party account. Check the requested scopes, S256 exchange with `urn:itchio:poll` and linked identity. Verify denial, expiry and cancel preserve the previous link and a fresh scan works. Confirm device codes, verification URLs, authorization codes, verifiers and tokens stay out of logs. |
| Physical Safari and Chrome | Scan at TV distance on iPhone and Android at 720p and 1080p over Wi-Fi, cellular and a VPN. Confirm the QR opens itch.io and the displayed `user_code` matches the TV before approving. Exercise cold and warm login, GitHub sign-in and 2FA. The first link and a reconnect finish automatically. A different account requires one TV confirmation. |
| Network interruptions | Try isolated guest Wi-Fi and a phone on a separate network. Verify the phone needs no access to the console. Interrupt the console connection briefly during polling and confirm the same QR still works until expiry. |
| Checkout | Record two scans for first-time buyers, one for connected buyers, one for an unlinked owner and none for a connected owner. Test cellular checkout behind NAT, a guest receipt, account mismatch, delay after payment and cancel. Never prompt a second payment during recovery. |
| Buyer and non-owner | Verify the granted scopes, filtered keys, uploads, session, probe, redirects and file access for a normal third-party buyer. Compare with the creator, a linked non-owner and anonymous requests. A non-owner cannot fetch paid bytes. Verify free and pay-what-you-want games, demos, bundles, tier restrictions, processing, 401, 403, refunds and disconnect. |
| Download format | Verify the actual storage host against the narrow allowlist in [itch_player.py](library/itch_player.py). Check wire casing, demo flags, ready build identity, the two-file ZIP and archive SHA-256 on both CPUs and web. Repeat with a replacement push during transfer. Record how long access and builds take to appear. |
| Console recovery | On real ARM and amd64 consoles, launch demo, full and web games. Retain per-profile saves. Test a full disk, interrupted update, offline restart, PIN reset, child restrictions, game network isolation, image upgrade and rollback between itch-capable images. Review logs and credential file permissions. |

The direct adapter keeps the existing installer and runtime in charge. If
the provider's file contract or credential scopes differ, leave purchases
disabled. Record the observed non-sensitive response shape and update the
fixture and implementation together. Evaluate a pinned local Butler worker
only if the direct client cannot select and download the exact build.
Keep execution, validation and staging under Couchmix control.

## Rollback

Turn off `BUY_INSTALL` in the next image to stop new paid checkouts.
With the public client ID configured, linking, authorized downloads,
updates and purchase recovery remain available. To also disable new links
and online installs, clear `CLIENT_ID` and rebuild the console image.
Public Search and installed play work without a client ID. Withdraw a
listing through catalog review or hide the affected upload on itch.io.
Delisting stops discovery. It cannot recall a download or remove installed
games. A console offline for seven days loses catalog checkout until it
has a trusted clock and fresh directory. Offline play and local disconnect
remain available. There is no instant remote shutdown for offline devices.

Prefer a previous itch-capable image. A pre-itch OS can delete the installed
row and parental approval during startup. On return, reinstall the game
and review it again. Keep saves independent from the installation and
never recover old links by reattaching orphaned credential files.
