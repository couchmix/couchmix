// Generate the text formats after Astro renders MDX so installer commands,
// platform names and the home page prompt have a single source of truth.
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { fromHtml } from 'hast-util-from-html';
import { select, selectAll } from 'hast-util-select';
import { toString } from 'hast-util-to-string';
import { pageDates, sourcePath } from './src/dates.mjs';
import { groups, markdownPath } from './src/navigation.mjs';

function installMarkdown(document) {
  return selectAll('starlight-tabs [role=tab]', document).map((tab) => {
    const panel = select(tab.properties.href, document);
    const pre = select('pre', panel);
    const lines = selectAll('.ec-line .code', pre).map(toString);
    if (!lines.length) throw new Error(`Missing command for ${toString(tab)}`);
    return [
      '### ' + toString(tab),
      ...selectAll('p', panel).map(toString),
      ['```' + pre.properties.dataLanguage, ...lines, '```'].join('\n'),
    ].join('\n\n');
  }).join('\n\n');
}

function homeMarkdown(document, site) {
  const links = (query) => selectAll(query, document).map((link) =>
    `- [${toString(link).trim()}](${new URL(link.properties.href, site)})`).join('\n');
  const prompt = toString(select('#prompt', document)).trim().replace(/\s+/g, ' ');
  return [
    toString(select('.intro p', document)),
    links('.actions a'),
    '## Install the dev kit',
    installMarkdown(document),
    links('.install a.guide'),
    '## Start with AI',
    '> ' + prompt,
    '## Developer guides',
    links('.guides a'),
  ].join('\n\n');
}

function guideMarkdown(document, path, url) {
  // Preserve code, tables and lists from source. Only expand the MDX component
  // and Starlight asides, and make links portable outside their page.
  const body = readFileSync(sourcePath(path), 'utf8').replaceAll('\r\n', '\n')
    .replace(/^---\n[\s\S]*?\n---\n/, '')
    .replace(/^import Install from '[^']+';$/m, '')
    .replace(/^<Install \/>$/m, () => installMarkdown(document))
    .replace(/^:::\w+\[([^\]]+)\]\n([\s\S]*?)\n:::$/gm, (_, label, text) =>
      `> **${label}**\n>\n> ${text.replaceAll('\n', '\n> ')}`);
  return body.split(/(^```[^\n]*\n[\s\S]*?^```$)/gm).map((part, i) => i % 2 ? part :
    part.replace(/\]\(([^\s)]+)\)/g, (_, target) => `](${new URL(target, url)})`)).join('').trim();
}

function references(slug, site) {
  const schema = {
    'docs/reference/manifest': 'couchmix.schema.json',
    'docs/reference/config': 'couchmix-dev.schema.json',
  }[slug];
  if (schema) return `\n\n[JSON Schema](${site}schemas/${schema})`;
  if (slug === 'docs/build/existing') return `\n\n[Engine export matrix](${site}docs/build/engines.md)`;
  if (['docs/reference/runtime', 'docs/develop/debug', 'docs/publish/package'].includes(slug)) {
    return `\n\n[Common errors and fixes](${site}docs/develop/troubleshooting.md)`;
  }
  return '';
}

export function writeResources(dir, site) {
  const write = (path, contents) => writeFileSync(new URL(path.slice(1), dir), contents);
  const index = [
    '# Couchmix Developers',
    '> Build, test and publish native Linux and web games for Couchmix. These guides follow the main branch. Check the installed kit version before using web or multi-game examples.',
    [
      `- [Complete manual](${site}llms-full.txt)`,
      `- [View or copy Markdown](${site}markdown/)`,
      `- [Couchmix agent skill](${site}skill.md)`,
      `- [Game manifest schema](${site}schemas/couchmix.schema.json)`,
      `- [Dev kit configuration schema](${site}schemas/couchmix-dev.schema.json)`,
      '- [Console setup and hardware](https://couchmix.gg/llms.txt)',
      '- [Source code](https://github.com/couchmix/couchmix)',
    ].join('\n'),
  ];
  const manual = [];
  for (const { label, slugs } of groups) {
    index.push('## ' + label);
    const entries = [];
    for (const slug of slugs) {
      const path = slug ? `/${slug}/` : '/';
      const url = new URL(path, site);
      const document = fromHtml(readFileSync(new URL(path.slice(1) + 'index.html', dir), 'utf8'));
      const title = select('meta[property="og:title"]', document).properties.content;
      const description = select('meta[name="description"]', document).properties.content;
      const body = slug ? guideMarkdown(document, path, url) : homeMarkdown(document, site);
      const modified = pageDates(path).dateModified.slice(0, 10);
      const markdown = `# ${title}\n\n> ${description}\n\n[Source](${url}) · Updated ${modified}${references(slug, site)}\n\n${body}\n`;
      write(markdownPath(slug), markdown);
      manual.push(markdown);
      entries.push(`- [${title}](${new URL(markdownPath(slug), site)}): ${description}`);
    }
    index.push(entries.join('\n'));
  }
  const contents = index.join('\n\n') + '\n';
  write('/llms.txt', contents);
  write('/markdown.md', `# Couchmix documentation in Markdown\n\n[Source](${site}markdown/)\n\n` + index.slice(1).join('\n\n') + '\n');
  write('/llms-full.txt', manual.join('\n---\n\n'));

  copyFileSync('skills/couchmix/SKILL.md', new URL('skill.md', dir));
  mkdirSync(new URL('schemas/v1/', dir), { recursive: true });
  for (const name of ['couchmix.schema.json', 'couchmix-dev.schema.json']) {
    copyFileSync(new URL('schemas/' + name, dir), new URL('schemas/v1/' + name, dir));
  }
}
