import { execFileSync } from 'node:child_process';
import { existsSync, statSync } from 'node:fs';

// Keep sitemap, article metadata and Markdown in sync. Read one log for the
// whole site. A shallow clone has no reliable publication dates.
function history() {
  const dates = new Map();
  const git = (...args) => execFileSync('git', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
  try {
    const shallow = git('rev-parse', '--is-shallow-repository').trim() === 'true';
    const log = git('log', '--relative', '--no-renames', '--format=@%ct', '--name-only', '--',
      'src/pages', 'src/content/docs', 'src/components/Install.mdx', 'src/navigation.mjs');
    let date;
    for (const line of log.split('\n')) {
      if (line.startsWith('@')) date = new Date(Number(line.slice(1)) * 1000).toISOString();
      else if (line) dates.set(line, {
        datePublished: shallow ? undefined : date,
        dateModified: dates.get(line)?.dateModified ?? date,
      });
    }
  } catch {
    // Source archives and new pages only have a filesystem modification time.
  }
  return dates;
}

const dates = history();

export function sourcePath(path) {
  if (path === '/') return 'src/pages/index.astro';
  const page = 'src/pages' + path.slice(0, -1) + '.astro';
  if (existsSync(page)) return page;
  const base = 'src/content' + (path === '/docs/' ? '/docs/index' : path.slice(0, -1));
  return existsSync(base + '.md') ? base + '.md' : base + '.mdx';
}

export function pageDates(path) {
  const source = sourcePath(path);
  const { datePublished, dateModified } = dates.get(source) ?? { dateModified: statSync(source).mtime.toISOString() };
  const dependencies = [];
  if (['/', '/docs/', '/docs/start/install/'].includes(path)) dependencies.push('src/components/Install.mdx');
  if (path === '/markdown/') dependencies.push('src/navigation.mjs');
  const changes = dependencies.map((file) => dates.get(file)?.dateModified).filter(Boolean);
  return { datePublished, dateModified: [dateModified, ...changes].sort().at(-1) };
}
