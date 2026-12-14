# couchmix.gg

Python 3.11+ and Jinja build the marketing site, device guides, and shop.
Edit the pages in `templates/` and the CSS, JavaScript, images, and installers
in `public/`. The build combines both in `dist/`, which Git ignores.

## Local preview

Run these commands from the repository root.

```sh
python3 -m venv ~/.local/share/venvs/couchmix-website
source ~/.local/share/venvs/couchmix-website/bin/activate
python -m pip install -r sites/couchmix.gg/requirements.txt
python sites/couchmix.gg/build.py --serve
```

Open http://127.0.0.1:8080/ and refresh after saving. To preview on a phone
on the same network, pass `--bind` with the computer’s LAN address.
The preview rebuilds when templates, catalog data, or static files change.
Preview mode also serves the design studies in `concepts/`.

## Console report follow-up

Serve `/report/` on HTTPS. The console puts its event ID in the URL fragment.
The page clears the fragment, shows the matching short reference, and sends
details directly to Sentry when the player submits. Keep this page free of
analytics, third-party assets, service workers and redirects. The player can
read [the disclosure](templates/privacy.html.j2) at `/privacy/`.

Set the GitHub Actions repository variable `COUCHMIX_SENTRY_WEB_DSN` to the
public web client DSN for the same Sentry project as the console. The official
Pages workflow supplies it to [the build](build.py), which validates the DSN
and derives both the envelope URL and the allowed connection origin. Leave it
empty to disable submissions. The production project accepts browser requests
from `couchmix.gg`. Keep IP and location scrubbing and the retention policy in
sync with the disclosure.

To run [the phone report form checks](pairing-tests/report.cjs), use Linux
with Node 24, OpenSSL, `libnss3-tools`, `iproute2` and user, network and mount
namespaces. After building the site, run these commands from the repository root.

```sh
cd sites/couchmix.gg/pairing-tests
npm ci --ignore-scripts
./node_modules/.bin/playwright install --with-deps chromium webkit
./run.sh
```

The script runs Chromium and WebKit in an isolated network with a temporary
browser home and certificate authority. Two local HTTPS origins serve the
built form and simulate Sentry. The tests cover QR links, validation, photo
conversion, feedback attachments and failed delivery.

## Editing pages

- Edit the head, navigation and footer in `templates/base.html.j2`.
- The Developers link opens `developer.couchmix.gg`. The old `/developers/`
  page redirects to `/docs/` on that site. Edit the [developer site](../developer.couchmix.gg/README.md)
  to change the guides.
- `public/install.sh` and `public/install.ps1` download and run the installers
  from the latest stable GitHub release. Change the installation steps in
  [install.sh](../../dev/install.sh) and [install.ps1](../../dev/install.ps1)
  in the development kit. The release build fills in the
  version and SHA-256 checksum in those templates.
- Edit the homepage in `templates/home.html.j2`. The Devices page in
  `templates/devices.html.j2` links to the shop and the setup guide directory
  in `templates/directory.html.j2`.
- Edit shared device facts in `devices.toml`. The table key is the device’s URL slug.
  Every device keeps its hardware specs under `<slug>.specs` (CPU, GPU, memory,
  bandwidth and fallback comparison price), which both the homepage comparison
  and the shop Info panel read. A `guide` entry publishes a guide at
  `devices/<slug>/` and adds its links to the homepage and directory. For a
  model that uses an existing guide, set `guide_slug` on the device instead.
  For example, the wo-we H7 and MINISFORUM UM780L Slim both use `"x86-64"`. A
  `comparison` entry adds the device to the homepage chart and table, and can
  name a `reference_offer` (`{ retailer, variant }`) so the BYOH price tracks a
  specific configuration in `offers.json` without being skewed by other SKUs.
  Guide `setup_cost` includes the accessories in the guide.
- The shop at `devices/shop/` lists devices with a `shop` entry. Each listing
  uses the setup difficulty and photo from its own or shared guide. Set
  `shop.photo` to show a model-specific image. Record the tested
  configuration, fallback `price_usd`, `primary_variant` and retailer listings
  there. Plain URL strings stay untracked "Where to buy" links (good for category
  or search pages); structured `{ url, variant, variant_id }` entries (or a list
  of variants for one store) are tracked in `offers.json`. Set `track = false`
  to label a variant when the retailer blocks automated price checks. Tracked
  `https://www.amazon.com/dp/<ASIN>` links use Starry Hope’s new-item price and
  observation time. Stock stays unknown because that feed only reports prices.
  Store countries and compatible accessories live in `shop.toml`. An accessory’s
  name doubles as its Google Shopping query. Add `search` if it needs a specific
  connector, model or capacity. Its `price_usd` is a catalog estimate used by
  the slider.
  Run `python sites/couchmix.gg/refresh_offers.py`
  to refresh tracked prices and stock from structured vendor data (Shopify JSON,
  Schema.org JSON-LD and OpenGraph) without wiping prior results on transient
  errors.
- Set each guide’s `difficulty` in `devices.toml`. Use a list such as
  `[{ level = "Beginner" }]`. Choose Beginner, Intermediate or Advanced and
  explain the key step in the intro. If setup options differ, give each a
  `method` and a `level` as in the ROCK 5C entry. Put the default option
  first. The directory and shop show that rating, and the guide shows them all.
- For a new guide, add its intro, setup time and product photo to the catalog
  entry and create `templates/guides/<slug>.html.j2`. The shop's accessory list
  shows a transparent thumbnail of each photo. Make it with
  `python sites/couchmix.gg/cutout_photo.py sites/couchmix.gg/public/assets/<photo>.webp`,
  which needs Pillow and writes `<photo>-cutout.webp`. The Raspberry Pi 5
  cutout uses `--threshold 220` to drop the photo's shadow. Extend `guide.html.j2`
  and fill its `accessories`, `setup`, `troubleshooting` and `tested`
  blocks. The layout supplies the headings, page navigation and tested-hardware
  disclosure. End the device instructions when Couchmix boots. The layout links
  to `templates/first-time-setup.html.j2` for pairing, TV setup and the first game.

## Markdown and data

The public index is `/llms.txt`. Each canonical page has an `index.md` in
the same directory, and `/llms-full.txt` combines the mirrors. The build
reads the rendered page once for both JSON-LD and Markdown, including
closed disclosures, platform tabs, shell commands and tested hardware.
Redirects and problem reports stay out of these files.

Edit the FAQ, comparison and x86-64 model profiles in `templates/faq.html.j2`,
`templates/compare.html.j2` and `templates/device.html.j2`. The profiles link to
the shared PC guide. New pages are listed in the sitemap and Markdown index.

- `/data/devices.json` separates devices with guides from comparison-only
  hardware. It includes setup requirements, test results, shop estimates
  and accessories. Hardware comparison metrics include estimates.
- `/data/offers.json` lists storefronts, variants, markets, prices and stock.
  Missing quotes have null prices. Use each listing's `checked_at` for its
  age because a failed refresh can keep an older quote.
- Use a full Git checkout for publication and modification dates and
  stable release tags. Source archives fall back to file timestamps.

See [discovery checks](../discovery.md) for cross-site checks and the monthly review.

## Build and test

Run these commands from the repository root with the preview environment active.

```sh
python -m unittest discover -s sites/couchmix.gg -p 'test_*.py'
python sites/couchmix.gg/build.py
python sites/couchmix.gg/build.py --check
```

The build writes a deployable site to `sites/couchmix.gg/dist/` and removes
old output, including preview-only design studies. The check compares that
directory with the current sources. Pass the same `--site-url` to both commands
to override the base URL for metadata, `sitemap.xml`, and `robots.txt`.

## Deployment

The [Pages workflow](../../.github/workflows/pages.yml) builds and deploys
`dist/` when changes to this site land on `main`. The nightly run also
refreshes prices and commits changes to `offers.json`. In GitHub repository settings, set
**Pages → Build and deployment → Source** to **GitHub Actions**. The workflow
passes your configured Pages base URL to `build.py --site-url`, so attaching a
custom domain updates canonical, Open Graph and sitemap URLs automatically.
