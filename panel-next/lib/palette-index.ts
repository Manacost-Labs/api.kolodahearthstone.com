// The index of the Ctrl+K palette (E26 S2): every page and tab of the panel with the words the owner types for
// it. Pure: no React, no globals, so the synonyms are unit-tested (tests/palette-index.test.ts).
import { homeHref, sourceTabHref, sourcesHref } from './navigation.ts';

export interface PaletteEntry {
  key: string;
  label: string;
  /** Where the entry lives, shown under the name. */
  hint?: string;
  href: string;
  /** Other words for the same place; matched like the name. */
  synonyms: string[];
  /** The card catalogue: opening it restores the last catalogue view. */
  catalog?: boolean;
}

/** Lower case, «ё» → «е», one space between words; the form both the query and the index are compared in. */
export const fold = (value: string): string =>
  value.toLocaleLowerCase('ru').replace(/ё/g, 'е').replace(/\s+/g, ' ').trim();

const words = (value: string): string[] => fold(value).match(/[\p{L}\p{N}]+/gu) ?? [];

/** Every query word starts some word of the name or a synonym («стоим» → «стоимость»), in any order. */
function score(entry: PaletteEntry, tokens: string[]): number | null {
  const phrases = [entry.label, ...entry.synonyms];
  let best: number | null = null;
  for (const [position, phrase] of phrases.entries()) {
    const own = words(phrase);
    if (!tokens.every(token => own.some(word => word.startsWith(token)))) continue;
    const whole = fold(phrase);
    const joined = tokens.join(' ');
    // Exact phrase, then phrase prefix, then words anywhere; the name outranks its synonyms.
    const rank = whole === joined ? 0 : whole.startsWith(joined) ? 1 : 2;
    const value = rank * 2 + (position === 0 ? 0 : 1);
    if (best === null || value < best) best = value;
  }
  return best;
}

/**
 * The entries that answer the query, best first (stable inside one rank). An empty query returns all of them
 * in index order. Case and «ё» do not matter.
 */
export function matchEntries(entries: PaletteEntry[], query: string): PaletteEntry[] {
  const tokens = words(query);
  if (!tokens.length) return query.trim() ? [] : entries;
  return entries
    .map((entry, position) => ({ entry, position, rank: score(entry, tokens) }))
    .filter((row): row is { entry: PaletteEntry; position: number; rank: number } => row.rank !== null)
    .sort((a, b) => a.rank - b.rank || a.position - b.position)
    .map(row => row.entry);
}

export const sourcesPage = 'Источники данных';

/** The pages of the panel that do not depend on the visitor's state. */
export const pageEntries: PaletteEntry[] = [
  {
    key: 'page:home',
    label: 'Обзор',
    href: homeHref,
    synonyms: ['главная', 'статистика', 'сводка'],
  },
  {
    key: 'page:sources',
    label: sourcesPage,
    href: sourcesHref,
    synonyms: ['источники', 'сбор данных', 'парсеры', 'провайдеры'],
  },
  {
    key: 'tab:list',
    label: 'Список источников',
    hint: sourcesPage,
    href: sourceTabHref('list'),
    synonyms: ['все источники', 'список'],
  },
  {
    key: 'tab:costs',
    label: 'Расходы',
    hint: sourcesPage,
    href: sourceTabHref('costs'),
    synonyms: ['расход', 'стоимость', 'цена', 'деньги', 'траты', 'бюджет', 'платежи'],
  },
  {
    key: 'tab:runs',
    label: 'Запуски',
    hint: sourcesPage,
    href: sourceTabHref('runs'),
    synonyms: ['запуск', 'прогоны', 'ошибки сбора', 'ошибки', 'журнал'],
  },
  {
    key: 'page:api_tokens',
    label: 'API-токены',
    hint: 'Настройки',
    href: '/?action=api_tokens',
    synonyms: ['токен', 'ключ', 'ключи', 'доступ', 'настройки'],
  },
  {
    key: 'page:wiki_terms',
    label: 'Переводы Wiki',
    hint: 'Настройки',
    href: '/?action=wiki_terms',
    synonyms: ['перевод', 'термины', 'вики', 'настройки'],
  },
];

/** Pages, then the catalogue and its categories (their links carry the visitor's card language). */
export function buildPaletteIndex(catalogUrl: string, categoryLinks: [string, string][]): PaletteEntry[] {
  const [home, ...rest] = pageEntries;
  return [
    home,
    {
      key: 'page:catalog',
      label: 'Каталог карт',
      href: catalogUrl,
      synonyms: ['карты', 'редактор', 'карточки'],
      catalog: true,
    },
    ...rest,
    ...categoryLinks.map(([href, name]): PaletteEntry => ({
      key: 'category:' + href,
      label: name,
      hint: 'Каталог карт',
      href,
      synonyms: [],
    })),
  ];
}
