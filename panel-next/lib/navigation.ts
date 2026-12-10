export const categories: Record<string, string> = {
  minion: 'Существа',
  spell: 'Заклинания',
  hero: 'Герои',
  hero_skin: 'Скины героев',
  pet: 'Питомцы',
  coin: 'Монетки',
  timewarped: 'Хрономальные карты',
  constructed: 'Стандарт / Вольный',
  anomaly: 'Аномалии',
  quest: 'Квесты',
  reward: 'Награды',
  darkmoon_prize: 'Призы',
  trinket: 'Аксессуары',
};

// Where a panel address leads. Pure functions, no React, so tests run as-is (see tests/navigation.test.ts).

/** Query parameters that only the card catalogue reads: `/` with one of them (and no `action`) is the catalogue. */
export const catalogParams = [
  'card_type',
  'q',
  'card',
  'view',
  'page',
  'per_page',
  'tier',
  'creature_type',
  'pool',
  'duos',
  'constructed_format',
  'rarity',
  'media',
] as const;

/** The overview: `/` without `action` and without catalogue parameters. */
export const homeHref = '/';
/** The canonical catalogue address; the bare `/` belongs to the overview. */
export const catalogHome = '/?action=list';
export const sourcesHref = '/?action=sources';

type Query = { get(name: string): string | null; has(name: string): boolean };

/** `home` for an empty `/`; otherwise the `action` of the address, and `list` for a bare catalogue link. */
export function panelAction(query: Query): string {
  const action = query.get('action');
  if (action) return action;
  return catalogParams.some(name => query.has(name)) ? 'list' : 'home';
}

/** The address of the catalogue for this query (without `card`); an empty query is `/?action=list`, never `/`. */
export const catalogLocation = (query: string): string => '/?' + (query || 'action=list');

/** Label of the Battlegrounds creature catalogue in the menu and crumbs: «Поля сражений» is taken by the statistics. */
export const bgCatalogLabel = 'Карты БГ (редактор)';
/** Label of the Battlegrounds statistics group. */
export const bgStatsLabel = 'Статистика БГ';

/**
 * `label` is the tab and the crumb (the page is already «Источники данных», so the list is «Список»);
 * `title` is the page heading, which the sources-page issue (S3) renames.
 */
export const sourceTabs = [
  { key: 'list', label: 'Список', title: 'Все источники' },
  { key: 'costs', label: 'Расходы', title: 'Расходы' },
  { key: 'runs', label: 'Запуски', title: 'Запуски' },
] as const;
export type SourceTab = (typeof sourceTabs)[number]['key'];
/** The tab of `/?action=sources`: an unknown or missing `tab` opens the list. */
export const sourceTab = (value: string | null | undefined): SourceTab =>
  sourceTabs.find(tab => tab.key === value)?.key ?? 'list';
/** The heading of the tab's page. */
export const sourceTabLabel = (value: string | null | undefined): string =>
  sourceTabs.find(tab => tab.key === sourceTab(value))?.title ?? sourceTabs[0].title;
/** The tab's own name: the tab and the crumb after «Источники данных». */
export const sourceTabName = (value: string | null | undefined): string =>
  sourceTabs.find(tab => tab.key === sourceTab(value))?.label ?? sourceTabs[0].label;
/** Address of a tab; `list` is the page itself. Parameters of another tab are not carried over. */
export const sourceTabHref = (tab: SourceTab): string =>
  tab === 'list' ? sourcesHref : sourcesHref + '&tab=' + tab;

/**
 * The three old addresses of the source pages and where they live now (every other parameter stays):
 * `action=parsers` → `sources&tab=runs`; `analytics&stats=overview` and `analytics&stats=sources` → `sources`;
 * `analytics&stats=providers` → `sources&tab=costs`. Anything else: `null`, the address is current.
 */
export function legacySourcesRedirect(query: URLSearchParams): string | null {
  const action = query.get('action');
  const next = new URLSearchParams(query);
  if (action === 'parsers') next.set('tab', 'runs');
  else if (action === 'analytics' && ['overview', 'sources'].includes(query.get('stats') ?? ''))
    next.delete('tab');
  else if (action === 'analytics' && query.get('stats') === 'providers') next.set('tab', 'costs');
  else return null;
  next.delete('stats');
  next.set('action', 'sources');
  return '/?' + next.toString();
}
