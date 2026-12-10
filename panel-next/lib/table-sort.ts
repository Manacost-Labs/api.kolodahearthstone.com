// Sorting of a statistics table by what the reader sees in the cell (#239). Pure, so the order is testable without React.
import { cellKind, formatValue, parseDate, toPercentNumber, type ValueKind } from './format.ts';

/** Tier letters from best to worst: «Тир» ↑ reads S, A, B, C, D, F, never alphabetically. */
export const tierOrder = ['S', 'A', 'B', 'C', 'D', 'F'] as const;

export type SortColumn = { key: string; type?: string };
export type SortDirection = 'asc' | 'desc';

export type SortKey = { kind: 'empty' } | { kind: 'number'; value: number } | { kind: 'text'; value: string };

const isTierColumn = (key: string) => /(^|_)tier$/i.test(key);

/** The value a cell sorts by: numbers as numbers, dates as moments, tiers by rank, the rest by the shown text. */
export function sortKey(column: SortColumn, value: unknown): SortKey {
  const kind = cellKind(column.type as ValueKind | undefined, column.key, value);
  const shown = formatValue(kind, value).trim();
  // «—» is how an empty cell reads, so a literal dash is as empty as null.
  if (value === null || value === undefined || shown === '' || shown === '—') return { kind: 'empty' };
  if (kind === 'date') {
    const date = parseDate(value);
    if (date) return { kind: 'number', value: date.getTime() };
  }
  if (isTierColumn(column.key) && typeof value === 'string') {
    const rank = (tierOrder as readonly string[]).indexOf(value.trim().toUpperCase());
    if (rank >= 0) return { kind: 'number', value: rank };
  }
  if (typeof value === 'number' && Number.isFinite(value) && kind !== 'boolean')
    return { kind: 'number', value };
  if (kind === 'percent') {
    // «14.5%» and «58,5 %» are shares: compare them by the number, not as text.
    const share = toPercentNumber(value);
    if (share !== null) return { kind: 'number', value: share };
  }
  if (typeof value === 'string' && kind !== 'class' && kind !== 'status' && kind !== 'boolean') {
    const number = Number(value);
    if (Number.isFinite(number)) return { kind: 'number', value: number };
  }
  return { kind: 'text', value: shown };
}

const rank = { number: 0, text: 1, empty: 2 } as const;
// One collator for every comparison: building it per call is slow on the ~1 200 rows of the card tables.
const collator = new Intl.Collator('ru', { numeric: true });

/** Ascending order of two keys: numbers before text. Empty keys are placed by the caller, not here. */
function compareKeys(a: SortKey, b: SortKey): number {
  if (a.kind !== b.kind) return rank[a.kind] - rank[b.kind];
  if (a.kind === 'number' && b.kind === 'number') return a.value - b.value;
  if (a.kind === 'text' && b.kind === 'text') return collator.compare(a.value, b.value);
  return 0;
}

/**
 * Rows ordered by one column. Empty cells stay at the end in both directions; equal rows keep their incoming
 * order, so flipping the direction never shuffles ties.
 */
export function sortRows<T extends Record<string, unknown>>(
  rows: readonly T[],
  column: SortColumn,
  direction: SortDirection,
): T[] {
  const sign = direction === 'desc' ? -1 : 1;
  return rows
    .map((row, index) => ({ row, index, key: sortKey(column, row[column.key]) }))
    .sort((a, b) => {
      // Numbers, then text that is no number or date, then empty: the same in both directions.
      const byKind = rank[a.key.kind] - rank[b.key.kind];
      if (byKind) return byKind;
      return sign * compareKeys(a.key, b.key) || a.index - b.index;
    })
    .map(item => item.row);
}

/** `rows_dir` from the address: anything but «desc» is ascending. */
export const readDirection = (value: string | null | undefined): SortDirection =>
  value === 'desc' ? 'desc' : 'asc';
