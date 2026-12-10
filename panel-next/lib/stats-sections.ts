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

// --- Filters that follow the user from tab to tab (E26 S6b) -------------------------------------------------------
// The same question («Вольный, Легенда, от 500 игр») is asked in several modules, sometimes under another name:
// `format` / `game_type`, `rank` / `card_rank` / `rank_range`. A tab link carries such a filter only when the target
// module (by the registry) has it and accepts the value; everything else is left out and named, never put in the URL.

type ParamRule = {
  type?: string;
  values?: string[];
  min?: number;
  max?: number;
  default?: string | number;
};
export type StatsModuleRules = { params: Record<string, ParamRule> };

/** A filter family: each module spells it under its own parameter name, `null` keeps the common value as is. */
type Family = { names: Record<string, Record<string, string> | null> };

/** Common values are the ones of the first name; the other names map them to their own spelling. */
const families: Family[] = [
  {
    names: { format: null, game_type: { standard: 'RANKED_STANDARD', wild: 'RANKED_WILD' } },
  },
  {
    names: {
      rank: null,
      card_rank: { legend: 'legend', diamond_4to1: 'diamond_4_1', diamond: 'diamond' },
      rank_range: {
        legend: 'LEGEND',
        diamond_4to1: 'DIAMOND_FOUR_THROUGH_DIAMOND_ONE',
        diamond: 'DIAMOND',
      },
    },
  },
  { names: { period: null } },
  { names: { min_games: null } },
];

/** The value (as the target module spells it) the target accepts, or `null`. */
function acceptable(rule: ParamRule, value: string): string | null {
  if (!value.trim()) return null;
  if (rule.type === 'enum') return rule.values?.includes(value) ? value : null;
  if (rule.type === 'int') {
    if (!/^\d+$/.test(value)) return null;
    const number = Number(value);
    if (typeof rule.min === 'number' && number < rule.min) return null;
    if (typeof rule.max === 'number' && number > rule.max) return null;
    return String(number);
  }
  return value;
}

export type CarriedFilters = {
  /** Parameters for the target's address, in the target's own names and spelling. */
  params: Record<string, string>;
  /** Parameter names (of the source) that were set but do not apply to the target. */
  dropped: string[];
};

/**
 * The filters of `query` that the target module takes, and the set ones it does not (`dropped`).
 * Only parameters the source module defines count, so a stray address parameter is neither carried nor mentioned.
 */
export function carryFilters(
  query: URLSearchParams,
  from: StatsModuleRules | undefined,
  to: StatsModuleRules | undefined,
): CarriedFilters {
  const params: Record<string, string> = {};
  const dropped: string[] = [];
  for (const family of families) {
    const source = Object.keys(family.names).find(name => from?.params[name] && query.has(name));
    if (!source) continue;
    const raw = (query.get(source) ?? '').trim();
    // A value the source itself does not accept (typed into the address by hand) is not a choice: it reads as the default there.
    const sourceRule = from?.params[source];
    if (!raw || !sourceRule || acceptable(sourceRule, raw) === null) continue;
    // Back to the common value, then into the target's name and spelling.
    const toCommon = family.names[source];
    const common = toCommon ? Object.keys(toCommon).find(key => toCommon[key] === raw) : raw;
    const target = Object.keys(family.names).find(name => to?.params[name]);
    const rule = target ? to?.params[target] : undefined;
    const toTarget = target ? family.names[target] : null;
    const spelled = common === undefined ? undefined : toTarget ? toTarget[common] : common;
    const accepted = rule && spelled !== undefined ? acceptable(rule, spelled) : null;
    if (target && accepted !== null) params[target] = accepted;
    // A value the user never changed (the source's own default) is not worth a note.
    else if (String(from?.params[source].default ?? '') !== raw) dropped.push(source);
  }
  return { params, dropped };
}

/** The address of a statistics tab and what did not come along (`dropped`, parameter names of the current module). */
export function tabLink(
  key: string,
  query: URLSearchParams,
  registry: Record<string, StatsModuleRules>,
  current: string,
): { href: string; dropped: string[] } {
  const base = statsHref(key);
  // Only statistics modules take filters along: the home and the source pages have their own addresses.
  if (key === statsHomeKey || sourceModuleHref[key]) return { href: base, dropped: [] };
  const { params, dropped } = carryFilters(query, registry[current], registry[key]);
  const extra = new URLSearchParams(params).toString();
  return { href: extra ? base + '&' + extra : base, dropped };
}
