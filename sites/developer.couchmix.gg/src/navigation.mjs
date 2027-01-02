export const sidebar = [
  {
    label: 'Get started',
    items: [
      { label: 'Quickstart', slug: 'docs' },
      { label: 'Install the dev kit', slug: 'docs/start/install' },
      'docs/start/pair',
      'docs/start/first-game',
    ],
  },
  {
    label: 'Build a game',
    items: [
      'docs/build/existing',
      { label: 'Engine compatibility', slug: 'docs/build/engines' },
      'docs/build/sdl3',
      'docs/build/godot',
      'docs/build/defold',
      'docs/build/rust',
      'docs/build/dotnet',
      'docs/build/native',
      'docs/build/web',
      'docs/build/multi-profile',
      { label: 'Multiple games in one repo', slug: 'docs/build/multiple-games' },
    ],
  },
  {
    label: 'Playtest',
    items: [
      'docs/develop/playtest',
      'docs/develop/ai-playtest',
      'docs/develop/debug',
      { label: 'Troubleshooting', slug: 'docs/develop/troubleshooting' },
    ],
  },
  {
    label: 'Publish',
    items: [
      'docs/publish/package',
      'docs/publish/release',
      'docs/publish/itch',
      'docs/publish/itch-play',
      'docs/publish/workflows',
      'docs/publish/discovery',
      'docs/publish/updates',
    ],
  },
  {
    label: 'Reference',
    items: [
      'docs/reference/cli',
      'docs/reference/manifest',
      'docs/reference/config',
      'docs/reference/runtime',
      'docs/reference/controllers',
      'docs/reference/storage',
      'docs/reference/hardware',
    ],
  },
];

export const groups = [
  { label: 'Overview', slugs: [''] },
  ...sidebar.map(({ label, items }) => ({
    label,
    slugs: items.map((item) => typeof item === 'string' ? item : item.slug),
  })),
];

export const markdownPath = (slug) => `/${slug || 'index'}.md`;
