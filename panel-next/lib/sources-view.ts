// Pure rules of the list «Все источники» (E25 S10): rows of the module `sources`, filters in the address,
// sorting, grouping by site and the texts that depend on the clock. No React, so tests run without a browser.
import { countLabel, toneOf, type Tone } from './format.ts';
import { formatBytes, formatUsd } from './provider-usage.ts';
import { sourceReason } from './source-reason.ts';

/** One row of the module `sources` (panel/lib/source_inventory.php); a missing number is `null`, never 0. */
export interface SourceRow {
  sourceId: string;
  title: string;
  site: string;
  siteName: string;
  siteUrl: string;
  url: string;
  group: string;
  description: string;
  schedule: string;
  lastSuccessAt: string | null;
  nextRunAt: string | null;
  staleAfterHours: number | null;
  status: string;
  statusLabel: string;
  tone: Tone;
  requests: number | null;
  failed: number | null;
  trafficBytes: number | null;
  costUsd: number | null;
  storageBytes: number | null;
  lastDurationMs: number | null;
}

const text = (value: unknown): string => (typeof value === 'string' ? value.trim() : '');
const amount = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

/** Rows as the backend sends them → typed rows; anything unusable is skipped, the page never shows a half row. */
export function toSourceRows(rows: unknown): SourceRow[] {
  if (!Array.isArray(rows)) return [];
  const result: SourceRow[] = [];
  for (const item of rows) {
    if (typeof item !== 'object' || item === null) continue;
    const row = item as Record<string, unknown>;
    const sourceId = text(row.source_id);
    if (!sourceId) continue;
    const siteName = text(row.site_name);
    result.push({
      sourceId,
      title: text(row.title) || siteName,
      site: text(row.site),
      siteName,
      siteUrl: text(row.site_url),
      url: text(row.url),
      group: text(row.group),
      description: text(row.description),
      schedule: text(row.schedule),
      lastSuccessAt: text(row.last_success_at) || null,
      nextRunAt: text(row.next_run_at) || null,
      staleAfterHours: amount(row.stale_after_hours),
      status: text(row.status),
      statusLabel: text(row.status_label),
      tone: toneOf(row.tone),
      requests: amount(row.requests_30d),
      failed: amount(row.failed_30d),
      trafficBytes: amount(row.traffic_bytes_30d),
      costUsd: amount(row.cost_usd_30d),
      storageBytes: amount(row.storage_bytes),
      lastDurationMs: amount(row.last_duration_ms),
    });
  }
  return result;
}

/** «Требуют внимания» as the module counts it: everything that is neither working nor switched off. */
export const isAttention = (row: Pick<SourceRow, 'status'>): boolean =>
  row.status !== 'ok' && row.status !== 'disabled';

export const sortKeys = ['attention', 'cost', 'storage', 'fresh'] as const;
export type SortKey = (typeof sortKeys)[number];
export const sortLabels: Record<SortKey, string> = {
  attention: 'Сначала требуют внимания',
  cost: 'По расходу',
  storage: 'По объёму',
  fresh: 'Сначала давно не обновлялись',
};

export interface SourcesState {
  /** Search text (`rows_q`). */
  q: string;
  /** `''` all, `'attention'` (`rows=attention`) or one status key (`status=`). */
  status: string;
  /** Site id or name (`site=`). */
  site: string;
  /** Exact source id (`source=`): one row and its details; a substring search cannot tell two titles apart. */
  source: string;
  sort: SortKey;
}

/** Narrowing by text, site or one source: the owner looks for something specific, so the default is «all statuses». */
const narrows = (state: Pick<SourcesState, 'q' | 'site' | 'source'>): boolean =>
  Boolean(state.q || state.site || state.source);

/** The status a view starts with: «Требуют внимания», unless the address already narrows the list to something. */
export const defaultStatus = (state: Pick<SourcesState, 'q' | 'site' | 'source'>): string =>
  narrows(state) ? '' : 'attention';

export const defaultState: SourcesState = {
  q: '',
  status: 'attention',
  site: '',
  source: '',
  sort: 'attention',
};

/**
 * The state an address stands for. `q` and `status` are the backend's names and are read too (old links).
 * No status in the address means the default one; `rows=all` / `status=all` is the explicit «all statuses».
 */
export function readState(params: URLSearchParams): SourcesState {
  const sort = params.get('sort');
  const base = {
    q: (params.get('rows_q') ?? params.get('q') ?? '').trim(),
    site: (params.get('site') || '').trim(),
    source: (params.get('source') || '').trim(),
  };
  const rows = params.get('rows');
  const named = rows === 'attention' || rows === 'all' ? rows : params.get('status') || '';
  const status = named === 'all' ? '' : named || defaultStatus(base);
  return { ...base, status, sort: sortKeys.find(key => key === sort) ?? 'attention' };
}

/** The address of a state: the other parameters stay, a status the view starts with is left out. */
export function writeState(current: URLSearchParams, state: SourcesState): URLSearchParams {
  const next = new URLSearchParams(current);
  for (const name of ['rows_q', 'q', 'rows', 'status', 'site', 'source', 'sort']) next.delete(name);
  if (state.q) next.set('rows_q', state.q);
  if (state.status !== defaultStatus(state)) {
    if (state.status === 'attention') next.set('rows', 'attention');
    else if (state.status) next.set('status', state.status);
    else next.set('rows', 'all');
  }
  if (state.site) next.set('site', state.site);
  if (state.source) next.set('source', state.source);
  if (state.sort !== defaultState.sort) next.set('sort', state.sort);
  return next;
}

/** The view a fresh visit starts with; «Сбросить» comes back to it. */
export const isDefaultState = (state: SourcesState): boolean =>
  (Object.keys(defaultState) as (keyof SourcesState)[]).every(key => state[key] === defaultState[key]);

/** Anything narrower than «all sources» is chosen: a status, a text, a site or one source. */
export const isFiltered = (state: SourcesState): boolean => Boolean(state.status) || narrows(state);

const lower = (value: string) => value.toLocaleLowerCase('ru-RU');

export function filterRows(rows: SourceRow[], state: SourcesState): SourceRow[] {
  const needle = lower(state.q.trim());
  const site = lower(state.site);
  return rows.filter(row => {
    if (state.source && row.sourceId !== state.source) return false;
    if (state.status === 'attention' ? !isAttention(row) : state.status && row.status !== state.status)
      return false;
    if (site && lower(row.site) !== site && lower(row.siteName) !== site) return false;
    if (!needle) return true;
    return [row.title, row.siteName, row.group, row.description, row.schedule].some(value =>
      lower(value).includes(needle),
    );
  });
}

// The worse the status, the earlier it comes; an unknown status is treated like a problem.
const statusRank: Record<string, number> = {
  missing: 0,
  stale: 1,
  degraded: 2,
  waiting: 3,
  provisional: 4,
  ok: 6,
  disabled: 7,
};
const rankOf = (row: SourceRow) => statusRank[row.status] ?? 5;
const timeOf = (value: string | null) => {
  const time = value ? Date.parse(value) : NaN;
  return Number.isNaN(time) ? null : time;
};
// Missing numbers go last, whichever way the list is ordered.
const descending = (a: number | null, b: number | null) => (a === null ? 1 : b === null ? -1 : b - a);
const byTitle = (a: SourceRow, b: SourceRow) => a.title.localeCompare(b.title, 'ru');

export function sortRows(rows: SourceRow[], sort: SortKey): SourceRow[] {
  const compare = (a: SourceRow, b: SourceRow): number => {
    if (sort === 'cost') return descending(a.costUsd, b.costUsd);
    if (sort === 'storage') return descending(a.storageBytes, b.storageBytes);
    if (sort === 'fresh') {
      // A source that never succeeded is the stalest one.
      const [x, y] = [timeOf(a.lastSuccessAt), timeOf(b.lastSuccessAt)];
      return x === y ? 0 : x === null ? -1 : y === null ? 1 : x - y;
    }
    return rankOf(a) - rankOf(b) || descending(a.costUsd, b.costUsd);
  };
  return [...rows].sort((a, b) => compare(a, b) || byTitle(a, b));
}

/** Sum of the known numbers; `null` when none is known, so «—» is never shown as «0». */
export function sumKnown(values: (number | null)[]): number | null {
  const known = values.filter((value): value is number => value !== null);
  return known.length ? known.reduce((total, value) => total + value, 0) : null;
}

export interface SiteGroup {
  key: string;
  name: string;
  url: string;
  /** The rows to show (after the filters). */
  rows: SourceRow[];
  /** All sources of the site in the registry, whatever the filters: the line of the group describes the site. */
  total: number;
  attention: number;
  /** The oldest last success among the site's sources; `null` when none has succeeded yet. */
  oldestSuccessAt: string | null;
  /** Sources of the site that never succeeded. */
  neverSucceeded: number;
  requests: number | null;
  costUsd: number | null;
  trafficBytes: number | null;
  storageBytes: number | null;
}

const siteKey = (row: SourceRow): string => row.site || row.siteName;

/**
 * Rows grouped by site, in the order the first row of each site appears (so the sort decides the groups too).
 * The numbers of a group come from `registry` (every source of the site), the rows from `visible`.
 */
export function groupBySite(visible: SourceRow[], registry: SourceRow[] = visible): SiteGroup[] {
  const groups = new Map<string, SourceRow[]>();
  for (const row of visible) groups.set(siteKey(row), [...(groups.get(siteKey(row)) ?? []), row]);
  const all = new Map<string, SourceRow[]>();
  for (const row of registry) all.set(siteKey(row), [...(all.get(siteKey(row)) ?? []), row]);
  return [...groups.entries()].map(([key, items]) => {
    const whole = all.get(key) ?? items;
    const times = whole
      .map(item => timeOf(item.lastSuccessAt))
      .filter((time): time is number => time !== null);
    const oldest = times.length ? Math.min(...times) : null;
    return {
      key,
      name: items[0].siteName || 'Другой сайт',
      url: items.find(item => item.siteUrl)?.siteUrl ?? '',
      rows: items,
      total: whole.length,
      attention: whole.filter(isAttention).length,
      oldestSuccessAt:
        oldest === null
          ? null
          : (whole.find(item => timeOf(item.lastSuccessAt) === oldest)?.lastSuccessAt ?? null),
      neverSucceeded: whole.filter(item => timeOf(item.lastSuccessAt) === null).length,
      requests: sumKnown(whole.map(item => item.requests)),
      costUsd: sumKnown(whole.map(item => item.costUsd)),
      trafficBytes: sumKnown(whole.map(item => item.trafficBytes)),
      storageBytes: sumKnown(whole.map(item => item.storageBytes)),
    };
  });
}

/** Why a row needs attention, in the words of the Overview (`lib/source-reason.ts`); `null` for working or disabled rows. */
export function rowReason(row: SourceRow, now: number): string | null {
  if (!isAttention(row)) return null;
  return sourceReason(
    { status: row.status, last_success_at: row.lastSuccessAt, stale_after_hours: row.staleAfterHours },
    now,
  ).text;
}

/** What the registry knows about accounting: a column nobody has a number for is not drawn as a column of zeros. */
export function accounting(rows: SourceRow[]): { cost: boolean; storage: boolean } {
  return {
    cost: rows.some(row => row.costUsd !== null || row.requests !== null || row.trafficBytes !== null),
    storage: rows.some(row => row.storageBytes !== null),
  };
}

/** A source that really did nothing in the period: no requests, no traffic, no cost. */
const isIdle = (row: SourceRow): boolean => row.requests === 0 && !row.trafficBytes && !row.costUsd;

/** The cost of a row: «нет данных» for an unknown one, words for a source that did nothing or cost nothing, never `$0.00`. */
export function costLabel(row: SourceRow): string {
  if (row.costUsd === null) return 'нет данных';
  return isIdle(row) ? 'нет запросов' : spendLabel(row.costUsd);
}

/** The line under the cost: how many requests; empty when unknown or when the cost already says «нет запросов». */
export function usageLine(row: SourceRow): string {
  if (row.requests === null || isIdle(row)) return '';
  return countLabel(row.requests, { one: 'запрос', few: 'запроса', many: 'запросов' });
}

/** A sum of costs for a group or a selection: unknown → «нет данных», nothing spent → «без расхода». */
export const spendLabel = (cost: number | null): string =>
  cost === null ? 'нет данных' : cost === 0 ? 'без расхода' : formatUsd(cost);

/** Stored bytes: unknown and empty are both «—», never `0 Б`. */
export const storageLabel = (bytes: number | null): string => (bytes ? formatBytes(bytes) : '—');

/**
 * One banner for everything the page cannot count (cost, traffic, stored volume, run time): the module sends one
 * warning per missing part and the volume block lists what is not measured. `null` when nothing is missing.
 */
export function accountingNotice(
  warnings: string[],
  missing: string[],
): { what: string; reason: string; todo: string } | null {
  const reasons = [
    ...new Set(
      warnings
        .map(item =>
          item
            .slice(item.indexOf(': ') + 2)
            .trim()
            .replace(/\.$/, ''),
        )
        .map(item =>
          /токен/i.test(item) ? 'учёт расходов не включён на сервере' : 'учёт расходов сейчас недоступен',
        ),
    ),
  ];
  if (warnings.length === 0 && missing.length === 0) return null;
  if (warnings.length === 0)
    return {
      what: 'Объём данных измерен не полностью',
      reason: `нет замера: ${missing.join(', ').toLocaleLowerCase('ru-RU')}`,
      todo: 'подождите очередного замера, он появится сам',
    };
  const token = reasons.includes('учёт расходов не включён на сервере');
  return {
    what: 'Расходы и объём пока не считаются',
    reason: reasons.join('; '),
    todo: token
      ? 'попросить команду включить учёт расходов на сервере'
      : 'нажать «Обновить» через минуту; если не помогло — написать команде',
  };
}

/** Sites for the filter: id → name, in the alphabetical order of the names. */
export function siteOptions(rows: SourceRow[]): { value: string; label: string }[] {
  const sites = new Map<string, string>();
  for (const row of rows) sites.set(row.site || row.siteName, row.siteName || 'Другой сайт');
  return [...sites.entries()]
    .map(([value, label]) => ({ value, label }))
    .sort((a, b) => a.label.localeCompare(b.label, 'ru'));
}

/** Statuses present in the rows, with the module's own label, worst first. */
export function statusOptions(rows: SourceRow[]): { value: string; label: string }[] {
  const statuses = new Map<string, string>();
  for (const row of rows) if (row.status && row.statusLabel) statuses.set(row.status, row.statusLabel);
  return [...statuses.entries()]
    .map(([value, label]) => ({ value, label }))
    .sort((a, b) => (statusRank[a.value] ?? 5) - (statusRank[b.value] ?? 5));
}

const hourForms = { one: 'час', few: 'часа', many: 'часов' };
const dayForms = { one: 'день', few: 'дня', many: 'дней' };
const minuteForms = { one: 'минуту', few: 'минуты', many: 'минут' };

/** A span of milliseconds in words: minutes under 90 of them, hours under two days, days after that. */
export function spanLabel(ms: number): string {
  const minutes = Math.round(Math.abs(ms) / 60000);
  if (minutes < 90) return countLabel(Math.max(minutes, 1), minuteForms);
  const hours = Math.round(minutes / 60);
  return hours < 48 ? countLabel(hours, hourForms) : countLabel(Math.round(hours / 24), dayForms);
}

/** «Устареет через 5 часов» / «Срок свежести истёк 2 дня назад»; `null` when there is no threshold or no success. */
export function expiryLabel(row: SourceRow, now: number): string | null {
  const last = timeOf(row.lastSuccessAt);
  if (last === null || row.staleAfterHours === null) return null;
  const left = last + row.staleAfterHours * 3_600_000 - now;
  return left > 0 ? `Устареет через ${spanLabel(left)}` : `Срок свежести истёк ${spanLabel(left)} назад`;
}

/** The threshold itself, e.g. «30 дней» for 720 hours. */
export function thresholdLabel(hours: number | null): string {
  return hours === null ? '—' : spanLabel(hours * 3_600_000);
}

/** A collector that spends provider budget but is not in the registry (`outside_registry.items` of the module). */
export interface OutsideItem {
  label: string;
  /** How many ledger ids (variants) stand behind the name. */
  sources: number;
  requests: number;
  failed: number;
  trafficBytes: number;
  costUsd: number;
  /** Share of the provider totals, 0..1. */
  share: number | null;
}

export interface Outside {
  requests: number;
  failed: number;
  trafficBytes: number;
  costUsd: number;
  items: OutsideItem[];
}

const count = (value: unknown): number => {
  const number = amount(value);
  return number !== null && number >= 0 ? number : 0;
};

/** The block `outside_registry`; `null` when the module could not read provider usage. */
export function toOutside(value: unknown): Outside | null {
  if (typeof value !== 'object' || value === null) return null;
  const line = value as Record<string, unknown>;
  const items: OutsideItem[] = [];
  for (const raw of Array.isArray(line.items) ? line.items : []) {
    if (typeof raw !== 'object' || raw === null) continue;
    const item = raw as Record<string, unknown>;
    const label = text(item.label);
    if (!label) continue;
    items.push({
      label,
      sources: count(item.sources),
      requests: count(item.requests),
      failed: count(item.failed),
      trafficBytes: count(item.traffic_bytes),
      costUsd: count(item.cost_usd),
      share: amount(item.share),
    });
  }
  return {
    requests: count(line.requests),
    failed: count(line.failed),
    trafficBytes: count(line.traffic_bytes),
    costUsd: count(line.cost_usd),
    items,
  };
}

/** «74,4 %»; a small non-zero share is never rounded down to zero. */
export function shareLabel(share: number | null): string {
  if (share === null) return '—';
  if (share <= 0) return '0 %';
  if (share < 0.001) return 'меньше 0,1 %';
  return `${(share * 100).toLocaleString('ru-RU', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %`;
}

export interface VolumeItem {
  label: string;
  bytes: number;
}
export interface VolumePart {
  key: string;
  label: string;
  bytes: number;
  measuredAt: string | null;
  items: VolumeItem[];
}
export interface Volume {
  /** `null` while a part is not measured: a partial sum would look like the whole. */
  totalBytes: number | null;
  parts: VolumePart[];
  missing: string[];
}

/** The block `volume` of the module: pictures, catalogue database and API data with one total. */
export function toVolume(value: unknown): Volume | null {
  if (typeof value !== 'object' || value === null) return null;
  const block = value as Record<string, unknown>;
  const parts: VolumePart[] = [];
  for (const raw of Array.isArray(block.parts) ? block.parts : []) {
    if (typeof raw !== 'object' || raw === null) continue;
    const part = raw as Record<string, unknown>;
    const bytes = amount(part.bytes);
    if (!text(part.key) || !text(part.label) || bytes === null) continue;
    const items: VolumeItem[] = [];
    for (const entry of Array.isArray(part.items) ? part.items : []) {
      const item = (typeof entry === 'object' && entry !== null ? entry : {}) as Record<string, unknown>;
      const itemBytes = amount(item.bytes);
      if (text(item.label) && itemBytes !== null) items.push({ label: text(item.label), bytes: itemBytes });
    }
    parts.push({
      key: text(part.key),
      label: text(part.label),
      bytes,
      measuredAt: text(part.measured_at) || null,
      items,
    });
  }
  return {
    totalBytes: amount(block.total_bytes),
    parts,
    missing: (Array.isArray(block.missing) ? block.missing : []).map(text).filter(Boolean),
  };
}

/** The `limit` biggest items and one line «Ещё N» with the sum of the others, so the lines still add up. */
export function withRest(items: VolumeItem[], limit: number): VolumeItem[] {
  const sorted = [...items].sort((a, b) => b.bytes - a.bytes);
  if (sorted.length <= limit) return sorted;
  const rest = sorted.slice(limit);
  return [
    ...sorted.slice(0, limit),
    { label: `Ещё ${rest.length}`, bytes: rest.reduce((sum, item) => sum + item.bytes, 0) },
  ];
}

/** Bytes as the KPI cards write them (panel/lib/analytics.php `analytics_format_bytes`): one decimal from a kilobyte up. */
export function volumeBytes(bytes: number): string {
  const units = ['Б', 'КБ', 'МБ', 'ГБ'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const number =
    unit === 0
      ? String(bytes)
      : value.toLocaleString('ru-RU', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  return `${number} ${units[unit]}`;
}
