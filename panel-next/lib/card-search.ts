// Client of `card_search` (E26 R3): one search over every section of the card catalogue.
// Pure: no React, no globals except the injected `fetch` and timers, so it is unit-tested.
//
// THE CONTRACT. Its owner is the card-search issue of E26 (S1a); other surfaces (the Overview field, the
// Ctrl+K palette) only use it. A change goes through a new issue, never through an edit in another PR.
//
//   GET {base}/api/panel?view=panel&action=card_search&q=<text>&limit=<1..10, default 5>
//     → next-data.php?action=card_search (GET only, signed-in, read-only; panel/lib/card_search.php)
//   200 { ok: true, query, total, sections: [{ card_type, label, total, items: [{ key, name, card_id, dbf, image }] }] }
//     `card_type`  the section's `?card_type=` value; "" is the Battlegrounds creatures section
//     `key`        what `cardHref(card_type, key)` takes (the `?card=` value)
//     `total`      how many cards of that section match (`items` holds at most `limit` of them)
//     order        sections with an exact match (whole name, card_id or DBF) first, then the larger ones;
//                  inside a section the exact matches come first
//   nothing found → { ok: true, total: 0, sections: [] }
//   400 { ok: false, message }  the query is shorter than two characters
//   5xx { ok: false, message }  database failure; `message` is Russian
import { cardHref } from './card-detail.ts';
import { catalogHref } from './catalog-state.ts';

export const minQueryLength = 2;
export const debounceMs = 200;
export const defaultLimit = 5;
export const maxLimit = 10;

export interface CardSearchItem {
  /** The `?card=` value. */
  key: string;
  name: string;
  cardId: string;
  dbf: number | null;
  /** Thumbnail URL, "" when the card has none. */
  image: string;
  /** Opens the card in its section: `cardHref(card_type, key)`. */
  href: string;
}

export interface CardSearchSection {
  /** `?card_type=` of the section; "" is Battlegrounds creatures. */
  cardType: string;
  label: string;
  /** All matches in the section, not only the shown ones. */
  total: number;
  items: CardSearchItem[];
  /** The section's list filtered by the query: `sectionHref(cardType, query)`. */
  href: string;
}

export interface CardSearchResult {
  query: string;
  total: number;
  sections: CardSearchSection[];
}

/** Length in characters (code points), as the server counts it: one emoji is one, not two UTF-16 units. */
export const charLength = (text: string): number => [...text].length;

/** The server's limit: clamped to 1..maxLimit (so 0 is 1); a missing or non-numeric one is `defaultLimit`. */
export function clampLimit(limit: number): number {
  const whole = Math.trunc(limit);
  return Number.isFinite(whole) ? Math.max(1, Math.min(maxLimit, whole)) : defaultLimit;
}

/** URL of the bridge call; `basePath` is the panel's mount path (defaults to NEXT_PUBLIC_PANEL_BASE_PATH). */
export function cardSearchUrl(
  query: string,
  { limit = defaultLimit, basePath = process.env.NEXT_PUBLIC_PANEL_BASE_PATH || '' } = {},
): string {
  const params = new URLSearchParams({
    view: 'panel',
    action: 'card_search',
    q: query.trim(),
    limit: String(clampLimit(limit)),
  });
  return `${basePath}/api/panel?${params}`;
}

/** The catalogue list of one section filtered by the query, without an empty `card_type=`. */
export function sectionHref(cardType: string, query: string): string {
  return catalogHref('', { card_type: cardType || null, q: query.trim() });
}

const str = (value: unknown) => (typeof value === 'string' ? value.trim() : '');

/**
 * The answer of `card_search` → sections with ready links. Throws on anything that is not a successful
 * answer (`ok` not true, `sections` not a list), so a caller shows its error state instead of "not found".
 */
export function parseCardSearch(payload: unknown): CardSearchResult {
  const body = (payload ?? {}) as { ok?: unknown; query?: unknown; sections?: unknown };
  if (body.ok !== true || !Array.isArray(body.sections)) throw new Error('card_search: unexpected answer');
  const query = str(body.query);
  const sections: CardSearchSection[] = [];
  for (const raw of body.sections as Record<string, unknown>[]) {
    const cardType = str(raw?.card_type);
    const items: CardSearchItem[] = [];
    for (const row of Array.isArray(raw?.items) ? (raw.items as Record<string, unknown>[]) : []) {
      const key = str(row?.key);
      if (!key) continue;
      const dbf = Number(row?.dbf);
      items.push({
        key,
        name: str(row?.name) || str(row?.card_id) || key,
        cardId: str(row?.card_id),
        dbf: row?.dbf === null || row?.dbf === undefined || !Number.isFinite(dbf) ? null : dbf,
        image: str(row?.image),
        href: cardHref(cardType, key),
      });
    }
    if (!items.length) continue;
    const total = Number(raw?.total);
    sections.push({
      cardType,
      label: str(raw?.label) || cardType,
      total: Number.isFinite(total) && total >= items.length ? total : items.length,
      items,
      href: sectionHref(cardType, query),
    });
  }
  return { query, total: sections.reduce((sum, section) => sum + section.total, 0), sections };
}

const fold = (value: string) => value.trim().toLocaleLowerCase('ru').replace(/ё/g, 'е');

/** Whole name, `card_id` or DBF equal to the query: the server's notion of an exact match. */
export function isExact(item: CardSearchItem, query: string): boolean {
  const wanted = fold(query);
  return (
    wanted !== '' &&
    [item.name, item.cardId, item.dbf === null ? '' : String(item.dbf)].some(v => fold(v) === wanted)
  );
}

/**
 * Where Enter goes without a choice: the card, when exactly one card was found or exactly one of the found
 * cards matches the query exactly; otherwise `null` (the caller opens the highlighted row or the list).
 */
export function singleMatch(result: CardSearchResult): string | null {
  const items = result.sections.flatMap(section => section.items);
  if (result.total === 1 && items.length === 1) return items[0].href;
  const exact = items.filter(item => isExact(item, result.query));
  return exact.length === 1 ? exact[0].href : null;
}

/** «Найдено карт: 5 в 2 разделах» for a screen reader. */
export function announce(result: CardSearchResult): string {
  if (!result.total) return `Карта «${result.query}» не найдена ни в одном разделе`;
  const plural = (n: number, one: string, few: string, many: string) => {
    const tail = n % 100;
    const last = n % 10;
    return tail >= 11 && tail <= 14 ? many : last === 1 ? one : last >= 2 && last <= 4 ? few : many;
  };
  const cards = plural(result.total, 'карта', 'карты', 'карт');
  const sections = result.sections.length;
  return `Найдено: ${result.total} ${cards} в ${sections} ${plural(sections, 'разделе', 'разделах', 'разделах')}. Стрелки вверх и вниз — выбор, Enter — открыть`;
}

export type CardSearchState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'ready'; result: CardSearchResult }
  | { status: 'error'; query: string };

export interface CardSearcherOptions {
  onState: (state: CardSearchState) => void;
  fetcher?: typeof fetch;
  delay?: number;
  limit?: number;
  basePath?: string;
}

/**
 * One request per typing pause, stale ones aborted. `input(text)` is called on every keystroke; under
 * `minQueryLength` characters nothing is requested. `retry()` repeats the last query at once.
 */
export function createCardSearcher({
  onState,
  fetcher = (...args) => fetch(...args),
  delay = debounceMs,
  limit,
  basePath,
}: CardSearcherOptions) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let serial = 0;
  let last = '';
  const stop = () => {
    clearTimeout(timer);
    timer = undefined;
    controller?.abort();
    controller = undefined;
  };
  const run = async (query: string, mine: number) => {
    const own = new AbortController();
    controller = own;
    onState({ status: 'loading' });
    try {
      const response = await fetcher(cardSearchUrl(query, { limit, basePath }), {
        cache: 'no-store',
        headers: { accept: 'application/json' },
        signal: own.signal,
      });
      if (!response.ok) throw Error('HTTP ' + response.status);
      const result = parseCardSearch(await response.json());
      if (mine === serial && !own.signal.aborted) onState({ status: 'ready', result });
    } catch {
      if (mine === serial && !own.signal.aborted) onState({ status: 'error', query });
    }
  };
  return {
    input(text: string) {
      stop();
      const query = text.trim();
      const mine = ++serial;
      last = query;
      if (charLength(query) < minQueryLength) {
        onState({ status: 'idle' });
        return;
      }
      timer = setTimeout(() => void run(query, mine), delay);
    },
    retry() {
      if (charLength(last) < minQueryLength) return;
      stop();
      void run(last, ++serial);
    },
    /** Drops the pending and in-flight request without a state change. */
    cancel() {
      serial++;
      stop();
    },
  };
}
