// Where each statistics module lives in the menu: five statistics groups, the source modules (they have
// their own page «Источники данных») and «Прочее» for whatever the backend registry adds later. Pure functions, no React, so tests run as-is.
import { bgStatsLabel } from './navigation.ts';

export type StatsModuleEntry = { key: string; label?: string };
export type StatsGroup = { key: string; label: string; modules: StatsModuleEntry[] };

/** The module a link with an unknown `stats` value falls back to. */
export const defaultStatsModule = 'meta';
/** `/?action=analytics` without `stats` (or with this value) opens the overview, not a module. */
export const statsHomeKey = 'summary';
/** The overview lives at `/`; `/?action=analytics` still opens it. */
export const statsHomeHref = '/';
export const statsHomeMenuId = 'stats:home';
/** Menu id of the single item «Источники данных». */
export const sourcesMenuId = 'sources';
export const isStatsHome = (candidate: string | null | undefined): boolean =>
  !candidate || candidate === statsHomeKey;
/** Key of the group collecting registry modules that this map does not know. */
export const otherGroupKey = 'other';

export const statsGroups: StatsGroup[] = [
  {
    key: 'standard',
    label: 'Стандарт и Вольный',
    modules: [
      { key: 'meta', label: 'Мета' },
      { key: 'hsguru_archetypes', label: 'Архетипы HSGuru' },
      { key: 'archetypes', label: 'Архетипы HSReplay' },
      { key: 'decks', label: 'Колоды' },
      { key: 'constructed_cards', label: 'Карты' },
    ],
  },
  {
    key: 'battlegrounds',
    label: bgStatsLabel,
    modules: [
      { key: 'bg_heroes', label: 'Герои' },
      { key: 'bg_minions', label: 'Существа' },
    ],
  },
  {
    key: 'arena',
    label: 'Арена',
    modules: [
      { key: 'arena', label: 'Классы' },
      { key: 'arena_cards', label: 'Карты' },
    ],
  },
  { key: 'cards', label: 'Карты', modules: [{ key: 'card', label: 'Статистика карты' }] },
  { key: 'patches', label: 'Патчи', modules: [{ key: 'patches' }] },
];

/**
 * Modules of the page «Источники данных» (tabs «Список», «Расходы»; `sources` is the registry key
 * of the future source table): they are in no statistics group and never in «Прочее».
 */
export const sourceModules: StatsModuleEntry[] = [
  { key: 'overview', label: 'Список' },
  { key: 'providers', label: 'Расходы' },
  { key: 'sources', label: 'Список' },
];
/** Where a source module opens: the tab of `/?action=sources`. */
const sourceModuleHref: Record<string, string> = {
  overview: '/?action=sources',
  sources: '/?action=sources',
  providers: '/?action=sources&tab=costs',
};

const grouped = new Map(statsGroups.flatMap(group => group.modules.map(item => [item.key, group] as const)));
const sources = new Map(sourceModules.map(item => [item.key, item]));

export type StatsPlace = { section: 'statistics'; group: StatsGroup } | { section: 'sources'; label: string };

/** The tabs of one group: registry modules that exist, with the short names of the map. */
export function groupTabs(group: StatsGroup, registry: Record<string, { title: string }>) {
  return group.modules
    .filter(item => registry[item.key])
    .map(item => ({ key: item.key, label: item.label || registry[item.key].title }));
}

/** Registry modules that no group and no source module claims: they are never dropped, only gathered. */
export function otherModules(registry: Record<string, { title: string }>): StatsModuleEntry[] {
  return Object.entries(registry)
    .filter(([key]) => !grouped.has(key) && !sources.has(key))
    .map(([key, module]) => ({ key, label: module.title }));
}

export function otherGroup(registry: Record<string, { title: string }>): StatsGroup | null {
  const modules = otherModules(registry);
  return modules.length ? { key: otherGroupKey, label: 'Прочее', modules } : null;
}

/**
 * Menu place of a module (also what the breadcrumb says). An unknown key with a registry belongs to
 * «Прочее»; without a registry (or when the key is not in it) it is the default module's place.
 */
export function placeOf(moduleKey: string, registry?: Record<string, { title: string }>): StatsPlace {
  const known = grouped.get(moduleKey);
  if (known) return { section: 'statistics', group: known };
  const page = sources.get(moduleKey);
  if (page) return { section: 'sources', label: page.label || moduleKey };
  const other = registry?.[moduleKey] ? otherGroup(registry) : null;
  if (other) return { section: 'statistics', group: other };
  return placeOf(defaultStatsModule);
}

/**
 * The module a link with this `stats` value opens: a registry key, otherwise the default «Мета» (an old or
 * mistyped link still lands on a useful page; the summary is for a link without `stats`, see `isStatsHome`).
 */
export function resolveModule(candidate: string | null, registry: Record<string, unknown>): string {
  if (candidate && registry[candidate]) return candidate;
  if (registry[defaultStatsModule]) return defaultStatsModule;
  return Object.keys(registry)[0] ?? defaultStatsModule;
}

export const statsHref = (key: string) =>
  key === statsHomeKey
    ? statsHomeHref
    : (sourceModuleHref[key] ?? '/?action=analytics&stats=' + encodeURIComponent(key));

/** Menu id of the group (or of «Источники данных») that a module highlights. */
export const menuIdOf = (moduleKey: string, registry?: Record<string, { title: string }>): string => {
  const place = placeOf(moduleKey, registry);
  return place.section === 'statistics' ? 'stats:' + place.group.key : sourcesMenuId;
};

/** What the menu and the breadcrumb call the place of a module: «Статистика · Арена», «Источники данных». */
export const groupLabelOf = (moduleKey: string, registry?: Record<string, { title: string }>): string => {
  const place = placeOf(moduleKey, registry);
  return place.section === 'statistics' ? 'Статистика · ' + place.group.label : 'Источники данных';
};
