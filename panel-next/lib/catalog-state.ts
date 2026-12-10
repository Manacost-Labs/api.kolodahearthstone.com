import { sortGroup, sortKeys } from './catalog-columns.ts';
import { queryHref } from './model.ts';
import { readDirection } from './table-sort.ts';

export type CatalogView = 'grid' | 'list' | 'tiles';
export function catalogView(value: string | null): CatalogView {
  return value === 'tiles' || value === 'list' ? value : 'grid';
}

// Page sizes the PHP bridge accepts that are multiples of five: the card grid runs five columns on
// desktop and tiles one, three or five, so a page always ends on a full row.
export const pageSizes = [15, 25, 50, 100, 150] as const;
export function defaultPageSize(view: CatalogView): number {
  return view === 'list' ? 25 : 15;
}

// Keep the URL authoritative, and discard filters that the destination cannot expose.
export function catalogHref(query: string, changes: Record<string, string | number | null>) {
  const next = new URLSearchParams(queryHref(query, { page: null, ...changes }).slice(2));
  const type = next.get('card_type') || '';
  next.delete('action');
  if (['hero', 'hero_skin', 'coin', 'constructed', 'anomaly', 'quest', 'reward', 'trinket'].includes(type))
    next.delete('tier');
  if (!['', 'minion', 'spell'].includes(type)) {
    next.delete('creature_type');
    next.delete('duos');
  }
  if (['hero', 'hero_skin', 'pet', 'coin', 'timewarped', 'constructed'].includes(type)) next.delete('pool');
  if (type !== 'constructed') next.delete('constructed_format');
  if (type !== 'hero_skin') next.delete('rarity');
  if (!['hero', 'hero_skin', 'pet', 'constructed'].includes(type)) next.delete('media');
  if (next.get('view') === 'tiles') next.set('per_page', '15');
  // The table's order (rows_sort, rows_dir) belongs to one table: another section has other columns, and only
  // the table view has headers to show it.
  if ('card_type' in changes || next.get('view') !== 'list') {
    next.delete('rows_sort');
    next.delete('rows_dir');
  }
  // A bare `/` is the overview, so a catalogue address with no parameter left names its action.
  return '/?' + (next.size ? next.toString() : 'action=list');
}

export function catalogPreferenceCookie(view: CatalogView) {
  return `hs_catalog_view=${view}; Path=/; Max-Age=31536000; SameSite=Lax`;
}

export type CatalogSort = { key: string; desc: boolean };

/** The table's order from the address: a column the section's table can sort by, else none (`name`, `asc` by default). */
export function catalogSort(
  params: { get(name: string): string | null },
  cardType: string,
): CatalogSort | null {
  const key = params.get('rows_sort') ?? '';
  if (!sortKeys[sortGroup(cardType)].includes(key)) return null;
  return { key, desc: readDirection(params.get('rows_dir')) === 'desc' };
}

/** The sort a click on a header asks for: a new column starts ascending, the same column flips direction. */
export function nextSort(current: CatalogSort | null, key: string): Record<string, string> {
  return { rows_sort: key, rows_dir: current?.key === key && !current.desc ? 'desc' : 'asc' };
}

/** The address as the PHP list reads it: the table's order travels as `sort` and `dir`. */
export function backendQuery(query: URLSearchParams): URLSearchParams {
  const next = new URLSearchParams(query);
  // A raw `sort`/`dir` typed into the address would reorder the table without `aria-sort` knowing: only rows_* count.
  next.delete('sort');
  next.delete('dir');
  next.delete('rows_sort');
  next.delete('rows_dir');
  const sort = query.get('rows_sort');
  if (sort) {
    next.set('sort', sort);
    next.set('dir', readDirection(query.get('rows_dir')));
  }
  return next;
}

/** A filter chip's address (built by PHP from its own parameters) in the panel's terms: the order stays as `rows_*`. */
export function chipQuery(chipHref: string, sort: CatalogSort | null): string {
  const next = new URLSearchParams(chipHref.split('?')[1] || '');
  next.delete('sort');
  next.delete('dir');
  if (sort) {
    next.set('rows_sort', sort.key);
    next.set('rows_dir', sort.desc ? 'desc' : 'asc');
  }
  return next.toString();
}
