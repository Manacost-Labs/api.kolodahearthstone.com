// The model of the «Обзор» page (the home page): four mode cards with the data date and the top three, the
// block «Сбор данных» (KPI and the sources that need attention, from the module `sources`) and the block
// «Каталог карт» (links into the sections and a card search). Pure functions (no React, no server-only
// imports), so tests run as-is. The page asks the existing modules; nothing here needs a new API field.
import { archetypeIdentity, normalizeClass, type ClassSlug } from './archetypes.ts';
import {
  classLabel,
  formatNumber,
  formatPercent,
  formatTwoDecimals,
  optionLabel,
  parseDate,
} from './format.ts';
import { catalogHref } from './catalog-state.ts';
import { freshnessNote, type Freshness } from './freshness.ts';
import { bgCatalogLabel, categories, sourceTabHref, sourcesHref } from './navigation.ts';
import { durationLabel, sourceAge, sourceReason, sourcesCount } from './source-reason.ts';
import type { AnalyticsData, AnalyticsModule, Row } from './types.ts';

export type HomeCardKey = 'standard' | 'wild' | 'bg' | 'arena';

export type HomeCardDefinition = {
  key: HomeCardKey;
  title: string;
  /** Registry module the card reads. */
  module: string;
  /** Filters of the card's request (the module's own defaults for everything else). */
  params: Record<string, string>;
  /** The mode section the whole card opens. */
  href: string;
  open: string;
  /** Captions above the two numbers of a row. */
  columns: [string, string];
};

export const homeCards: readonly HomeCardDefinition[] = [
  {
    key: 'standard',
    title: 'Стандарт',
    module: 'meta',
    params: { format: 'standard' },
    href: '/?action=analytics&stats=meta&format=standard',
    open: 'Открыть мету',
    columns: ['Доля', 'Винрейт'],
  },
  {
    key: 'wild',
    title: 'Вольный',
    module: 'meta',
    params: { format: 'wild' },
    href: '/?action=analytics&stats=meta&format=wild',
    open: 'Открыть мету',
    columns: ['Доля', 'Винрейт'],
  },
  {
    key: 'bg',
    title: 'Поля сражений',
    module: 'bg_heroes',
    params: { mode: 'solo' },
    href: '/?action=analytics&stats=bg_heroes',
    open: 'Открыть героев',
    columns: ['Выбор', 'Ср. место'],
  },
  {
    key: 'arena',
    title: 'Арена',
    module: 'arena',
    params: {},
    href: '/?action=analytics&stats=arena',
    open: 'Открыть классы',
    columns: ['Выбор', 'Винрейт'],
  },
];

export const TOP = 3;

export type HomeRow = {
  rank: number;
  title: string;
  /** The English name under a Russian one. */
  subtitle: string | null;
  /** Null for a row without a class (Battlegrounds heroes have none): no icon column. */
  classSlug: ClassSlug | null;
  icon: boolean;
  /** First number (share / pick rate) and second (win rate / average placement), already formatted. */
  first: string;
  second: string;
  /** Win rate at or above 50 %: the second number is green. */
  up: boolean;
};

export type HomeCard = {
  key: HomeCardKey;
  title: string;
  href: string;
  open: string;
  columns: [string, string];
  /** What the numbers are about: «Легенда · 24 часа · от 100 игр»; empty when neither the request nor the answer says. */
  slice: string;
  status: 'ok' | 'empty' | 'error';
  /** The ISO moment of the data, or null when the module did not say. */
  asOf: string | null;
  /** The freshness note of the tile; shown only when `stale` (older than the norm of its source, or on the reserve). */
  freshness: Freshness | null;
  stale: boolean;
  message: string;
  rows: HomeRow[];
};

export type HomeResult = { data: AnalyticsData | null; message: string };

/** A number from `52.3`, `"7.98%"` or `"58,5 %"`; null for anything else (never 0 for a missing value). */
export function readNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string') return null;
  const clean = value.replace(/[%\s ]/g, '').replace(',', '.');
  if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(clean)) return null;
  return Number(clean);
}

/** `summary` key `data_as_of` first (as in the meta page), then `meta.updated_at`. */
export function dataDate(data: AnalyticsData | null | undefined): string | null {
  if (!data) return null;
  const summary = data.summary?.find(item => item.key === 'data_as_of')?.value;
  for (const candidate of [summary, data.meta?.updated_at]) {
    const date = parseDate(candidate);
    if (date) return date.toISOString();
  }
  return null;
}

type Candidate = { sort: number; row: Omit<HomeRow, 'rank'> };
const dash = '—';
const place = (value: number | null) => (value === null ? dash : formatTwoDecimals(value));
const percent = (value: number | null) => (value === null ? dash : formatPercent(value));

function constructed(row: Row): Candidate | null {
  const share = readNumber(row.popularity ?? row.popularity_pct ?? row.share_pct);
  const winrate = readNumber(row.winrate ?? row.winrate_pct);
  if (share === null && winrate === null) return null;
  const identity = archetypeIdentity(row.archetype, row.class_name);
  return {
    sort: share ?? -Infinity,
    row: {
      title: identity.title,
      subtitle: identity.subtitle,
      classSlug: identity.classSlug,
      icon: true,
      first: percent(share),
      second: percent(winrate),
      up: (winrate ?? 0) >= 50,
    },
  };
}

function heroes(row: Row): Candidate | null {
  const pick = readNumber(row.pick_rate_value ?? row.share_pct);
  const placement = readNumber(row.avg_placement ?? row.avg_placement_value);
  const name = String(row.hero ?? row.name ?? '').trim();
  if (!name || (pick === null && placement === null)) return null;
  return {
    sort: pick ?? -Infinity,
    row: {
      title: name,
      subtitle: null,
      classSlug: null,
      icon: false,
      first: percent(pick),
      second: place(placement),
      up: false,
    },
  };
}

function arenaClass(row: Row): Candidate | null {
  const slug = normalizeClass(row.class_name) ?? normalizeClass(row.class_slug) ?? normalizeClass(row.class);
  const pick = readNumber(row.pick_rate);
  const winrate = readNumber(row.win_rate ?? row.winrate);
  if (!slug || (pick === null && winrate === null)) return null;
  return {
    sort: pick ?? winrate ?? -Infinity,
    row: {
      title: classLabel(slug),
      subtitle: null,
      classSlug: slug,
      icon: true,
      first: percent(pick),
      second: percent(winrate),
      up: (winrate ?? 0) >= 50,
    },
  };
}

const readers: Record<HomeCardKey, (row: Row) => Candidate | null> = {
  standard: constructed,
  wild: constructed,
  bg: heroes,
  arena: arenaClass,
};

/** The top three rows of a module's answer, best first; rows without any usable number are skipped. */
export function topRows(key: HomeCardKey, rows: Row[] | undefined): HomeRow[] {
  const read = readers[key];
  return (rows ?? [])
    .flatMap(row => {
      const item = read(row);
      return item ? [item] : [];
    })
    .map((item, index) => ({ ...item, index }))
    .sort((a, b) => b.sort - a.sort || a.index - b.index)
    .slice(0, TOP)
    .map(({ row }, index) => ({ ...row, rank: index + 1 }));
}

/** What a card needs besides its own answer: the slice caption and the norm of the source behind the data. */
export type CardContext = { slice?: string; staleAfterHours?: number | null };

/**
 * The slice of a card: the request's filters (the module's own defaults for what the card does not set) and
 * nothing else — a filter the registry or the request does not carry is not invented.
 */
export function cardSlice(definition: HomeCardDefinition, module: AnalyticsModule | undefined): string {
  const value = (name: string): string => {
    const fixed = definition.params[name];
    const fallback = module?.params[name]?.default;
    return fixed ?? (fallback === undefined ? '' : String(fallback));
  };
  const parts: string[] = [];
  const add = (name: string, make: (raw: string) => string = raw => optionLabel(name, raw)) => {
    const raw = value(name);
    if (raw) parts.push(make(raw));
  };
  if (definition.module === 'meta') {
    add('rank');
    add('period');
    add('min_games', raw => `от ${formatNumber(raw)} игр`);
  } else if (definition.module === 'bg_heroes') {
    add('mode');
    add('rating');
  } else if (definition.module === 'arena') {
    parts.push('классы по частоте выбора');
  }
  return parts.join(' · ');
}

/** `stale_after_hours` of the source that produced the answer (`meta.source_id` → a row of the module `sources`). */
export function sourceNorm(data: AnalyticsData | null | undefined, rows: Row[] | undefined): number | null {
  const id = typeof data?.meta?.source_id === 'string' ? data.meta.source_id : '';
  if (!id) return null;
  const hours = (rows ?? []).find(row => row.source_id === id)?.stale_after_hours;
  return typeof hours === 'number' && Number.isFinite(hours) && hours > 0 ? hours : null;
}

/** One card from one module's answer (or its failure). Never throws: the card shows what it got. */
export function buildCard(
  definition: HomeCardDefinition,
  result: HomeResult,
  now: number = Date.now(),
  context: CardContext = {},
): HomeCard {
  const base = {
    key: definition.key,
    title: definition.title,
    href: definition.href,
    open: definition.open,
    columns: definition.columns,
    slice: context.slice ?? '',
  };
  if (!result.data) {
    return {
      ...base,
      status: 'error',
      asOf: null,
      freshness: null,
      stale: false,
      message: result.message,
      rows: [],
    };
  }
  const asOf = dataDate(result.data);
  // One note for the tile and the statistics page; the norm is the source's own, never a constant of the tile.
  const freshness = freshnessNote({
    asOf,
    staleAfterHours: context.staleAfterHours,
    fallback: Boolean(result.data.meta?.stale || result.data.meta?.stale_cache),
    now,
  });
  const rows = topRows(definition.key, result.data.rows);
  return {
    ...base,
    status: rows.length ? 'ok' : 'empty',
    asOf,
    freshness,
    stale: freshness.stale,
    message: '',
    rows,
  };
}

// ---- «Сбор данных» ----

/** The module of the block: the same one the page «Источники данных» reads, so the numbers are the same. */
export const sourcesDefinition = { module: 'sources', params: {} as Record<string, string> };
/** «Источники данных» — one click from the block. */
export const sourcesPageHref = sourcesHref;

/** The KPI of the module `sources` the block shows, with the names the owner reads (the module's own labels are longer). */
const sourceKpis = [
  { key: 'working', label: 'Работают' },
  { key: 'attention', label: 'Требуют внимания' },
  { key: 'cost_30d', label: 'Расход за 30 дней' },
  { key: 'storage', label: 'Объём данных' },
] as const;

/** Rows in the list of sources that need attention; the rest is behind the link «Все источники». */
export const ATTENTION_LIMIT = 5;
/** What the module counts as «в порядке» (`working`, `disabled`): everything else needs attention (source_inventory.php). */
const calm = ['ok', 'disabled'];
/** Worst first: no data at all, then stale, then a failed last run, then waiting / provisional data. */
const severity = ['missing', 'stale', 'degraded', 'waiting', 'provisional'];

/** How the KPI of a figure the module does not know reads: the explanation and where to look (R2: never 0). */
const unknownKpi: Record<string, { note: string; href: string; linkLabel: string }> = {
  cost_30d: { note: 'учёт расходов не подключён', href: sourceTabHref('costs'), linkLabel: 'Расходы' },
  storage: { note: 'объём ещё не измерен', href: sourcesHref, linkLabel: 'Источники' },
};
/** What the module writes for a figure it does not have. */
const unknownValues = ['—', '-', 'нет данных', 'нет замера'];

export type SourcesKpi = {
  key: string;
  label: string;
  value: string;
  tone: string;
  /** False when the module does not know the figure: the tile reads «нет данных», with `note` and a link. */
  known: boolean;
  note: string;
  href: string;
  linkLabel: string;
};
export type AttentionSource = {
  /** `source` is one source; `group` is one site with many sources that need attention. */
  kind: 'source' | 'group';
  id: string;
  title: string;
  /** The site under the name of a source; empty for a group (its title is the site). */
  site: string;
  /** Why and how long ago: «не обновлялось 9 дн. · норма — раз в 30 ч»; for a group, the oldest one. */
  reason: string;
  /** Milliseconds since the last success (the oldest of a group); null when unknown. */
  age: number | null;
  /** The status chip; empty for a group (its members differ). */
  statusLabel: string;
  tone: string;
  /** How many sources the line stands for. */
  count: number;
  /** A source: the page «Источники данных» narrowed to exactly it (`source=<id>`). A group: the list of the site's sources that need attention. */
  href: string;
};
export type SourcesBlock = {
  status: 'ok' | 'error';
  message: string;
  href: string;
  /** The tab «Запуски» of the same page. */
  runsHref: string;
  /** The page «Источники данных» with the filter «Требуют внимания» (`rows=attention`). */
  attentionHref: string;
  kpis: SourcesKpi[];
  attention: AttentionSource[];
  /** All sources that need attention, also those past the limit. */
  attentionTotal: number;
  /** Sources that need attention and are not on a line of `attention`. */
  attentionMore: number;
};

/** More sources than this on one site that need attention become one line. */
export const GROUP_THRESHOLD = 3;

const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '');

function buildKpi(
  summary: NonNullable<AnalyticsData['summary']>,
  { key, label }: (typeof sourceKpis)[number],
): SourcesKpi {
  const item = summary.find(candidate => candidate.key === key);
  const value = item?.value;
  const shown = value === undefined || value === null ? '' : String(value).trim();
  const raw = (item as Record<string, unknown> | undefined)?.raw;
  const known = Boolean(item) && shown !== '' && !unknownValues.includes(shown.toLowerCase()) && raw !== null;
  const hint = known ? undefined : unknownKpi[key];
  return {
    key,
    label,
    value: known ? shown : 'нет данных',
    tone: known ? item?.tone || 'neutral' : 'neutral',
    known,
    note: hint?.note ?? '',
    href: hint?.href ?? '',
    linkLabel: hint?.linkLabel ?? '',
  };
}

/** The block from the answer of the module `sources` (or its failure). Never throws. */
export function buildSources(result: HomeResult, now: number = Date.now()): SourcesBlock {
  const base = {
    href: sourcesPageHref,
    runsHref: sourceTabHref('runs'),
    attentionHref: sourcesPageHref + '&rows=attention',
    kpis: [],
    attention: [],
    attentionTotal: 0,
    attentionMore: 0,
  };
  if (!result.data) return { ...base, status: 'error', message: result.message };
  const summary = result.data.summary ?? [];
  const kpis = sourceKpis.map(kpi => buildKpi(summary, kpi));
  const flagged = (result.data.rows ?? [])
    .map((row, index) => ({ row, index, status: text(row.status), age: sourceAge(row, now) }))
    .filter(item => item.status && !calm.includes(item.status))
    .sort(
      (a, b) =>
        rank(a.status) - rank(b.status) ||
        (a.age !== null && b.age !== null ? b.age - a.age : 0) ||
        a.index - b.index,
    );
  const siteKey = (row: Row) => text(row.site) || text(row.site_name);
  const perSite = new Map<string, typeof flagged>();
  for (const item of flagged) {
    const key = siteKey(item.row);
    perSite.set(key, [...(perSite.get(key) ?? []), item]);
  }
  const entries: AttentionSource[] = [];
  const grouped = new Set<string>();
  for (const { row, status } of flagged) {
    const key = siteKey(row);
    const members = perSite.get(key) ?? [];
    if (members.length > GROUP_THRESHOLD) {
      if (grouped.has(key)) continue;
      grouped.add(key);
      const ages = members.flatMap(member => (member.age === null ? [] : [member.age]));
      const oldest = ages.length ? Math.max(...ages) : null;
      const name = text(row.site_name) || key || 'Другой сайт';
      entries.push({
        kind: 'group',
        id: key,
        title: `${name} — ${sourcesCount(members.length)}`,
        site: '',
        reason: oldest === null ? '' : `самый давний ${durationLabel(oldest)} назад`,
        age: oldest,
        statusLabel: '',
        tone: 'warning',
        count: members.length,
        href: sourcesPageHref + '&rows=attention' + (key ? '&site=' + encodeURIComponent(key) : ''),
      });
      continue;
    }
    const id = text(row.source_id);
    const reason = sourceReason(row, now);
    entries.push({
      kind: 'source',
      id,
      title: text(row.title) || id || 'Источник без названия',
      site: text(row.site_name),
      reason: reason.text,
      age: reason.age,
      statusLabel: text(row.status_label) || status,
      tone: text(row.tone) || 'warning',
      count: 1,
      // `source=<id>` is the exact filter of the page: one source, its details open (`rows_q` matches substrings).
      href: sourcesPageHref + (id ? '&source=' + encodeURIComponent(id) : ''),
    });
  }
  const attention = entries.slice(0, ATTENTION_LIMIT);
  const shown = attention.reduce((total, entry) => total + entry.count, 0);
  return {
    ...base,
    status: 'ok',
    message: '',
    kpis,
    attention,
    attentionTotal: flagged.length,
    attentionMore: flagged.length - shown,
  };
}
const rank = (status: string) => {
  const index = severity.indexOf(status);
  return index < 0 ? severity.length : index;
};

// ---- «Каталог карт» ----

export type CatalogLink = { key: string; label: string; href: string };
/** The sections the owner looks for first; the rest of the categories follow in the menu order. */
const firstSections = ['', 'constructed', 'hero', 'hero_skin', 'minion', 'spell'];

/** One link per catalogue category, the same names and addresses as the menu group «Каталог карт». */
export function catalogLinks(): CatalogLink[] {
  const all: [string, string][] = [['', bgCatalogLabel], ...Object.entries(categories)];
  const label = new Map(all);
  const keys = [...firstSections, ...all.map(([key]) => key).filter(key => !firstSections.includes(key))];
  return keys.map(key => ({
    key,
    label: label.get(key) ?? key,
    href: catalogHref('', { card_type: key }),
  }));
}
