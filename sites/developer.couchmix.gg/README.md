# developer.couchmix.gg

Astro builds the developer landing page at `/` and Starlight builds the
guides at `/docs/`. The build uses the [Couchmix logos](../couchmix.gg/public/assets/)
and copies `public/` into `dist/`.

## Edit the site

Use Node.js 22.23.4 or later. From the repository root, run these commands.

```sh
cd sites/developer.couchmix.gg
npm ci
npm run dev -- --host 127.0.0.1 --port 4321
```

Open <http://127.0.0.1:4321/>. The browser reloads when you save.
Run `npm run dev -- stop` when you're done.

- Edit the home page and starter prompt in `src/pages/index.astro`. The
  home page and quickstart share `src/assets/developer-sofa.webp`.
- Edit Markdown or MDX files in `src/content/docs/`. For example,
  `start/pair.md` appears at `/docs/start/pair/`.
- Add new pages to the sidebar in `src/navigation.mjs`. Use two short
  sentences in the frontmatter description to summarize the answer.
- Edit the shared installation tabs in `src/components/Install.mdx`. The [marketing
  site](../couchmix.gg/README.md) hosts the install scripts.

## Check the site and preview search

Pagefind builds the search index during the static build. Run these commands
from `sites/developer.couchmix.gg/` to check the links and open the built site.

```sh
npm run build
python3 check_site.py
npm run preview -- --host 127.0.0.1 --port 4321
```

To preview on your phone, replace `127.0.0.1` in the preview command and URL
with your computer's Wi-Fi or Ethernet address. Connect both devices to the
same network. Rebuild to see changes. Run `npm run preview -- stop` to stop
the server.

## Markdown and automated clients

Use the static build to test these files. The build hook in `resources.mjs`
reads the guides and the rendered installer tabs after Astro finishes.

- `/llms.txt` lists the guides by sidebar section, with links to the skill,
  schemas and hardware guides. `/llms-full.txt` combines the landing page
  and all the guides in one file.
- `/index.md`, `/docs.md` and paths like `/docs/build/godot.md` mirror
  the corresponding HTML pages. Each page advertises its Markdown URL with
  an alternate link in the head. The Markdown links point to canonical
  pages so links to individual sections work outside this site.
- Open `/markdown/` to view or copy individual pages in Markdown. The
  engine compatibility matrix and troubleshooting guide appear in the
  sidebar, Pagefind search index and Markdown index.
- `/skill.md` copies `skills/couchmix/SKILL.md`. Edit the JSON schemas under
  `public/schemas/`. The build publishes each at a stable URL and at its
  versioned `/schemas/v1/` ID. Preserve previous IDs when adding a new version.

`python3 check_site.py` verifies Markdown and HTML links, installer commands,
schema aliases, structured data, sitemap dates and the complete manual's
size. From the repository root, run `python3 dev/tests/check_schemas.py`
with `jsonschema>=4.18,<5` installed to check the schema examples against
the kit and runner.

See [discovery checks](../discovery.md) for Context7, links between sites and
a monthly set of evaluation prompts.

## Publishing

Edit the sources here. The [Pages workflow](https://github.com/couchmix/developer/actions/workflows/pages.yml)
in `couchmix/developer` checks this repository's `main` branch hourly.
It builds the site, checks the links and publishes the contents of `dist/`
at the root of `developer.couchmix.gg`. The build includes the `docs/`
directory, the landing page and the custom domain.

Use a full Git checkout (`fetch-depth: 0` in Actions) for per-page
publication and modification dates. The build omits publication dates
when history is shallow and falls back to file modification times for
untracked files and source archives.

To publish a change immediately after it lands on `main`, choose **Run workflow**
on that page or run `gh workflow run pages.yml --repo couchmix/developer`.
