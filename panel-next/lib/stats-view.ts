// What a statistics module shows around its table: which filters are visible, the KPI cards and the
// page caption. Pure functions (no React), so tests run as-is.
import { formatDay, formatNumber, knownOptionValues, paramLabel, parseDate } from './format.ts';
import { maxPage, pageNumber, serverPagedModules, statsPageSize } from './analytics-query.ts';
import type { AnalyticsData, AnalyticsModule } from './types.ts';

export type Param = AnalyticsModule['params'][string];
/** `at`: a moment the card shows through `<Time>` (R1); `value` is then only the plain-text fallback. */
export type Kpi = { key: string; label: string; value: string; hint?: string; tone?: string; at?: string };

/** Paging is the panel's job: these two never become form fields. */
export const pagingParams = ['limit', 'offset'];

export const visibleParams = (definition?: AnalyticsModule): [string, Param][] =>
  Object.entries(definition?.params ?? {}).filter(([key]) => !pagingParams.includes(key));

/** A module can be paged only when the backend takes `offset`. */
/** The module pages on the server (see `serverPagedModules`). */
export const isServerPaged = (moduleKey: string, definition?: AnalyticsModule) =>
  serverPagedModules.includes(moduleKey) && Boolean(definition?.params.offset);

/** The answer holds only part of the selection: PHP sums and counts what it was given. */
export function isPartial(data: AnalyticsData) {
  const total = Number((data.meta as { total?: unknown } | undefined)?.total);
  return Number.isFinite(total) && total > (data.rows?.length ?? 0);
}

/** String filters whose values are a known finite set (see `knownOptionValues`). */
const catalogued = ['class_name', 'format_name'];

/**
 * Values for a list: what the backend offers for this answer, else the registry, else (for a token
 * the panel has wording for, like the meta period) the known values, so a failed answer without
 * `options` still shows a list. The current value is never lost.
 */
export function optionValues(key: string, param: Param, data: AnalyticsData | undefined, current: string) {
  const offered = data?.options?.[key];
  let list = (Array.isArray(offered) ? offered : (param.values ?? [])).map(String);
  // A token the panel has wording for (the period), or a class/format string: a list even without `options`.
  if (!list.length && (param.type === 'token' || catalogued.includes(key))) list = knownOptionValues(key);
  // A small bounded integer without a default (the tavern tier, 1–7) is a list with «Все» first, not a typed field.
  const { min, max } = param;
  if (
    !list.length &&
    param.type === 'int' &&
    param.default === undefined &&
    typeof min === 'number' &&
    typeof max === 'number' &&
    max >= min &&
    max - min <= 10
  )
    list = ['', ...Array.from({ length: max - min + 1 }, (_, index) => String(min + index))];
  if (current && list.length && !list.includes(current)) list.unshift(current);
  return list;
}

/** Descriptions of list values from the answer's `option_hints` (the meta period: current patch, default). */
export function optionHints(key: string, data?: AnalyticsData): Record<string, string> {
  const hints = data?.option_hints?.[key];
  const out: Record<string, string> = {};
  if (key !== 'period' || !hints) return out;
  if (hints.default) out[hints.default] = 'По умолчанию';
  if (hints.current_patch) out[hints.current_patch] = 'Текущий патч';
  return out;
}

/** Whether the field is a list (an `enum`, or a token the backend answered with a list for). */
export const isList = (key: string, param: Param, data?: AnalyticsData) =>
  param.type === 'enum' || optionValues(key, param, data, '').length > 0;

/** What a parameter reads when the URL does not set it. */
export const defaultOf = (param: Param) => (param.default === undefined ? '' : String(param.default));

/** True when some visible filter (or the page) differs from the module's own defaults. */
export function isChanged(definition: AnalyticsModule | undefined, query: URLSearchParams) {
  if (pageNumber(query.get('page'), maxPage(definition)) > 1) return true;
  return visibleParams(definition).some(
    ([key, param]) => (query.get(key) ?? defaultOf(param)) !== defaultOf(param),
  );
}

const nouns: Record<string, string> = {
  meta: 'Архетипов',
  archetypes: 'Архетипов',
  hsguru_archetypes: 'Архетипов',
  decks: 'Колод',
  bg_heroes: 'Героев',
  bg_minions: 'Существ',
  arena: 'Классов',
  arena_cards: 'Карт',
  constructed_cards: 'Карт',
  card: 'Карт',
  patches: 'Патчей',
};

const isDate = (item: { key?: string; type?: string }) => item.key === 'data_as_of' || item.type === 'date';

function dateKpi(value: unknown): Kpi | null {
  const day = formatDay(value);
  return day === '—'
    ? null
    : { key: 'data_as_of', label: 'Данные на', value: day, at: parseDate(value)?.toISOString() };
}

/** Summary keys PHP computes from the rows it returned. */
const rowDerived = ['games', 'with_decks'];

type SummaryItem = { key?: string; label: string; value: unknown; type?: string; tone?: string };

/**
 * KPI cards. The backend `summary` (#104) wins; an old PHP answers `Записей` and filter echoes instead,
 * so then the panel counts itself: the date from `meta.updated_at`, the rows, the sum of games.
 * The selected filters are never repeated, and `Записей` never shows.
 */
export function statsKpis(moduleKey: string, data: AnalyticsData, definition?: AnalyticsModule): Kpi[] {
  const filterLabels = new Set(visibleParams(definition).map(([key]) => paramLabel(key)));
  // A partial answer (one page, or the first rows of a longer selection): the count is the real total,
  // and what PHP derived from the rows it was given (sum of games, decks with builds, «Показано») is
  // dropped, never relabelled or topped up, so the cards do not change when the user pages.
  const partial = isPartial(data);
  const total = Number((data.meta as { total?: unknown }).total);
  const own = ((data.summary ?? []) as SummaryItem[])
    .filter(item => item.label !== 'Записей' && !filterLabels.has(item.label))
    .filter(item => !(partial && (rowDerived.includes(item.key ?? '') || item.label === 'Показано')))
    .map(item => (partial && item.key === 'rows' ? { ...item, value: total } : item));
  if (own.length)
    return own.map(item => {
      const kpi = isDate(item) ? dateKpi(item.value) : null;
      return (
        kpi ?? {
          key: item.key ?? item.label,
          label: item.label,
          value: typeof item.value === 'number' ? formatNumber(item.value) : String(item.value ?? '—'),
          tone: item.tone,
        }
      );
    });
  const count = Number.isFinite(total) && total > 0 ? total : (data.rows?.length ?? 0);
  const games = data.columns?.find(column => /^games/.test(column.key));
  const sum = games ? data.rows.reduce((acc, row) => acc + (Number(row[games.key]) || 0), 0) : 0;
  const date = dateKpi((data.meta as { updated_at?: unknown }).updated_at);
  // A failed or empty answer has nothing to summarise.
  if (!data.rows?.length && !date) return [];
  const kpis: Kpi[] = [];
  if (date) kpis.push(date);
  if (games && sum > 0 && !partial)
    kpis.push({ key: 'games', label: 'Игр в выборке', value: formatNumber(sum) });
  kpis.push({ key: 'rows', label: nouns[moduleKey] ?? 'Строк', value: formatNumber(count) });
  return kpis;
}

/**
 * The row count is said once: by the page caption of a paged table, else by the «Архетипов 47» card, and only
 * a table with neither says it itself («47 записей», #239).
 */
export const countShownElsewhere = (kpis: Kpi[], paged: boolean): boolean =>
  paged || kpis.some(item => item.key === 'rows');

/** «1–50 из 812» for the page of rows on the screen. */
export function pageCaption(page: number, shown: number, total: number) {
  if (total <= 0 || shown <= 0) return '';
  const from = (page - 1) * statsPageSize + 1;
  return `${formatNumber(from)}–${formatNumber(from + shown - 1)} из ${formatNumber(total)}`;
}

/**
 * «Колоды»: fixed widths (px) so the columns do not drift with the text of the loaded page. They add up
 * to less than a 1280 px screen leaves for a table; with the library filter some columns are absent.
 */
export const deckColumnWidths: Record<string, number> = {
  archetype: 160,
  class_label: 105,
  format_label: 80,
  score: 85,
  win_rate: 70,
  source_label: 105,
  added_at: 115,
  url: 85,
  deck_code: 120,
};

/** The widths of the visible columns when every one of them has a fixed width; otherwise null (auto layout). */
export function fixedWidths(keys: string[]): number[] | null {
  return keys.length > 0 && keys.every(key => key in deckColumnWidths)
    ? keys.map(key => deckColumnWidths[key])
    : null;
}

/**
 * Why a module did not load, in Russian and short enough to follow «Не удалось загрузить:». The adapter's own
 * text («Не удалось загрузить статистику.») repeats the lead-in, so it is replaced by what is known: no answer
 * (0), the service failing (5xx) or any other code.
 */
export function loadFailureReason(status: number, message: string): string {
  if (status === 0 || /не ответил/i.test(message)) return 'сервер статистики не ответил';
  if (status === 429) return 'слишком много запросов, подождите минуту';
  if (status >= 500) return `сервис статистики недоступен (код ${status})`;
  const clean = message.trim().replace(/\.+$/, '');
  if (!clean || /^не удалось загрузить/i.test(clean)) return `сервис ответил ошибкой (код ${status})`;
  return clean.charAt(0).toLowerCase() + clean.slice(1);
}
