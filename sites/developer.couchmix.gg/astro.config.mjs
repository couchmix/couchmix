import { defineConfig } from 'astro/config';
import sitemap from '@astrojs/sitemap';
import starlight from '@astrojs/starlight';
import { sidebar } from './src/navigation.mjs';
import { pageDates } from './src/dates.mjs';
import { writeResources } from './resources.mjs';

const site = 'https://developer.couchmix.gg';
const socialImage = new URL('/og-card.png', site).href;

export default defineConfig({
  site,
  vite: {
    server: {
      fs: { allow: ['.', '../couchmix.gg/public/assets'] },
    },
  },
  devToolbar: { enabled: false },
  integrations: [
    sitemap({
      serialize(item) {
        const { dateModified } = pageDates(new URL(item.url).pathname);
        return { ...item, lastmod: dateModified };
      },
    }),
    { name: 'couchmix-resources', hooks: { 'astro:build:done': ({ dir }) => writeResources(dir, new URL(site)) } },
    starlight({
      title: 'Couchmix Docs',
      favicon: '/favicon.svg',
      head: [
        { tag: 'link', attrs: { rel: 'icon', type: 'image/png', sizes: '48x48', href: '/favicon.png' } },
        { tag: 'link', attrs: { rel: 'apple-touch-icon', href: '/apple-touch-icon.png' } },
        { tag: 'meta', attrs: { property: 'og:image', content: socialImage } },
        { tag: 'meta', attrs: { property: 'og:image:width', content: '1200' } },
        { tag: 'meta', attrs: { property: 'og:image:height', content: '630' } },
        { tag: 'meta', attrs: { property: 'og:image:alt', content: 'Couchmix. A modern, open console for players and builders.' } },
      ],
      social: [
        { icon: 'github', label: 'GitHub', href: 'https://github.com/couchmix/couchmix' },
        { icon: 'discord', label: 'Discord', href: 'https://couchmix.gg/discord/' },
      ],
      customCss: ['./src/styles/docs.css', './src/styles/code.css'],
      components: {
        Head: './src/components/Head.astro',
        Footer: './src/components/Footer.astro',
        SiteTitle: './src/components/SiteTitle.astro',
        SocialIcons: './src/components/SocialIcons.astro',
      },
      expressiveCode: {
        // Keep the first code block from pausing rendering halfway through the page.
        emitExternalStylesheet: false,
        themes: ['github-dark'],
        customizeTheme(theme) {
          theme.settings.push(
            {
              scope: ['entity.name.command.shell', 'support.function.builtin.shell', 'support.function.powershell'],
              settings: { foreground: '#72e6be' },
            },
            { scope: ['constant.other.option', 'keyword.operator.pipe.shell'], settings: { foreground: '#ff956e' } },
            { scope: ['string.unquoted.argument.shell'], settings: { foreground: '#edf0fa' } },
          );
        },
        plugins: [{
          name: 'Shell prompts',
          hooks: {
            postprocessRenderedLine({ codeBlock, line, lineIndex, renderData }) {
              if (codeBlock.props.title || !['sh', 'powershell'].includes(codeBlock.language)) return;
              // Keep prompts out of scripts, comments, continued lines and the clipboard.
              if (!line.text || /^[\s#]/.test(line.text)) return;
              const isShell = codeBlock.language === 'sh';
              const previous = lineIndex > 0 ? codeBlock.getLine(lineIndex - 1).text : '';
              if (previous.endsWith(isShell ? '\\' : '`')) return;
              renderData.lineAst.properties['data-prompt'] = isShell ? '$' : '>';
            },
          },
        }],
        styleOverrides: {
          borderRadius: '0.65rem',
          borderColor: '#30313f',
          codeBackground: '#161720',
          codePaddingBlock: '0.95rem',
          frames: {
            frameBoxShadowCssValue: 'none',
            inlineButtonForeground: '#e6e9f7',
            tooltipSuccessBackground: '#72e6be',
            tooltipSuccessForeground: '#161720',
          },
        },
        defaultProps: { frame: 'none', wrap: true },
      },
      sidebar,
    }),
  ],
});
