// Card-name suggestions for the «Статистика карты» field. Pure: no React, no globals except the injected
// `fetch` and timers, so it is unit-tested. Reads the public `GET /api/v1/card-catalog?q=` (same origin).
//
// The suggested value is the RUSSIAN name: the statistics module looks the name up verbatim, and about 99 %
// of the stored card history rows (hs_parses.db `card_popularity_history`) carry the Russian name.
import { mediaUrl } from './model.ts';

export const minQueryLength = 2;
export const debounceMs = 200;
export const maxSuggestions = 8;
// The API returns one row per card set; ask for more than we show so that collapsing same-name cards
// still leaves a full list.
const pageSize = 24;

export interface CardSuggestion {
  /** Russian name: what is put into the field and sent to the statistics. */
  name: string;
  nameEn: string;
  cardId: string;
  cost: number | null;
  type: string;
  image: string;
}

const typeNames: Record<string, string> = {
  MINION: 'Существо',
  SPELL: 'Заклинание',
  WEAPON: 'Оружие',
  HERO: 'Герой',
  LOCATION: 'Локация',
  HERO_POWER: 'Сила героя',
};

export function suggestUrl(query: string): string {
  const params = new URLSearchParams({ q: query.trim(), per_page: String(pageSize), collectible: '1' });
  return '/api/v1/card-catalog?' + params.toString();
}

interface CatalogRow {
  card_id?: unknown;
  name?: { ru?: unknown; en?: unknown };
  mana_cost?: unknown;
  card_type?: { slug?: unknown };
  images?: { horizontal?: unknown };
}

const str = (value: unknown) => (typeof value === 'string' ? value.trim() : '');

/** Rows of the catalog answer → at most `maxSuggestions` suggestions, one per Russian name, in the API order. */
export function parseSuggestions(payload: unknown): CardSuggestion[] {
  const rows = (payload as { data?: unknown } | null)?.data;
  if (!Array.isArray(rows)) return [];
  const seen = new Set<string>();
  const result: CardSuggestion[] = [];
  for (const row of rows as CatalogRow[]) {
    const name = str(row?.name?.ru) || str(row?.name?.en);
    if (!name) continue;
    const key = name.toLocaleLowerCase('ru');
    if (seen.has(key)) continue;
    seen.add(key);
    const cost = Number(row?.mana_cost);
    const type = str(row?.card_type?.slug);
    result.push({
      name,
      nameEn: str(row?.name?.en),
      cardId: str(row?.card_id),
      cost: row?.mana_cost === null || row?.mana_cost === undefined || !Number.isFinite(cost) ? null : cost,
      type: typeNames[type] ?? '',
      image: mediaUrl(row?.images?.horizontal),
    });
    if (result.length >= maxSuggestions) break;
  }
  return result;
}

/** «Найдено подсказок: 3» for a screen reader. */
export function announce(count: number, query: string): string {
  if (!count) return `По запросу «${query.trim()}» ничего не найдено`;
  const tail = count % 100;
  const last = count % 10;
  const word =
    tail >= 11 && tail <= 14
      ? 'подсказок'
      : last === 1
        ? 'подсказка'
        : last >= 2 && last <= 4
          ? 'подсказки'
          : 'подсказок';
  return `${last === 1 && tail !== 11 ? 'Доступна' : 'Доступно'} ${count} ${word}. Стрелки вверх и вниз — выбор, Enter — открыть`;
}

export type SuggestState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'ready'; query: string; items: CardSuggestion[] }
  | { status: 'error' };

export interface SuggesterOptions {
  onState: (state: SuggestState) => void;
  fetcher?: typeof fetch;
  delay?: number;
}

/**
 * One request per typing pause, stale ones aborted. `input(text)` is called on every keystroke;
 * under `minQueryLength` characters nothing is requested and nothing is shown.
 */
export function createSuggester({
  onState,
  fetcher = (...args) => fetch(...args),
  delay = debounceMs,
}: SuggesterOptions) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let serial = 0;
  const stop = () => {
    clearTimeout(timer);
    timer = undefined;
    controller?.abort();
    controller = undefined;
  };
  return {
    input(text: string) {
      stop();
      const query = text.trim();
      const mine = ++serial;
      if (query.length < minQueryLength) {
        onState({ status: 'idle' });
        return;
      }
      timer = setTimeout(async () => {
        const own = new AbortController();
        controller = own;
        onState({ status: 'loading' });
        try {
          // `omit`: a cookie such as koloda_admin would bypass the shared public cache.
          const response = await fetcher(suggestUrl(query), {
            credentials: 'omit',
            headers: { accept: 'application/json' },
            signal: own.signal,
          });
          if (!response.ok) throw Error('HTTP ' + response.status);
          const items = parseSuggestions(await response.json());
          if (mine === serial && !own.signal.aborted) onState({ status: 'ready', query, items });
        } catch {
          if (mine === serial && !own.signal.aborted) onState({ status: 'error' });
        }
      }, delay);
    },
    /** Drops the pending and in-flight request without a state change. */
    cancel() {
      serial++;
      stop();
    },
  };
}
