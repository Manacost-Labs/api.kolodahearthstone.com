import test from 'node:test';
import assert from 'node:assert/strict';
import { backendQuery, catalogHref, catalogView } from '../lib/catalog-state.ts';

test('changing collections keeps the search and view but clears unavailable filters', () => {
  const next = new URLSearchParams(
    catalogHref('q=dragon&view=tiles&page=4&tier=3&creature_type=dragon&pool=1&duos=1', {
      card_type: 'constructed',
    }).slice(2),
  );
  assert.equal(next.get('q'), 'dragon');
  assert.equal(next.get('view'), 'tiles');
  assert.equal(next.get('per_page'), '15');
  for (const key of ['page', 'tier', 'creature_type', 'pool', 'duos']) assert.equal(next.has(key), false);
});
test('ordinary filter updates retain compatible filters and reset pagination', () => {
  const next = new URLSearchParams(
    catalogHref('card_type=minion&view=list&tier=3&page=4&creature_type=beast', { pool: '1' }).slice(2),
  );
  assert.equal(next.get('tier'), '3');
  assert.equal(next.get('creature_type'), 'beast');
  assert.equal(next.get('pool'), '1');
  assert.equal(next.get('view'), 'list');
  assert.equal(next.has('page'), false);
});
test('an explicit page change preserves its destination and tile page size', () => {
  const next = new URLSearchParams(catalogHref('view=tiles&per_page=100&q=murloc', { page: 3 }).slice(2));
  assert.equal(next.get('page'), '3');
  assert.equal(next.get('per_page'), '15');
  assert.equal(next.get('q'), 'murloc');
});
test('switching back to Battlegrounds drops constructed-only filters', () => {
  const next = new URLSearchParams(
    catalogHref('card_type=constructed&constructed_format=wild&media=golden&rarity=rare', {
      card_type: 'minion',
    }).slice(2),
  );
  for (const key of ['constructed_format', 'media', 'rarity']) assert.equal(next.has(key), false);
  assert.equal(next.get('card_type'), 'minion');
});
test('all three explicit view modes are accepted and unknown values use cards', () => {
  assert.deepEqual(['grid', 'list', 'tiles', null, 'unknown'].map(catalogView), [
    'grid',
    'list',
    'tiles',
    'grid',
    'grid',
  ]);
});
test('page sizes are accepted by the PHP bridge and fill five-column rows', async () => {
  const { defaultPageSize, pageSizes } = await import('../lib/catalog-state.ts');
  for (const size of pageSizes) {
    assert.equal(size % 5, 0);
    assert.ok([8, 12, 15, 25, 50, 100, 150].includes(size));
  }
  assert.equal(defaultPageSize('tiles'), 15);
  assert.equal(defaultPageSize('grid'), 15);
  assert.equal(defaultPageSize('list'), 25);
});

test('a header click asks for ascending first, then flips the same column', async () => {
  const { nextSort } = await import('../lib/catalog-state.ts');
  assert.deepEqual(nextSort(null, 'name'), { rows_sort: 'name', rows_dir: 'asc' });
  assert.deepEqual(nextSort({ key: 'name', desc: false }, 'name'), { rows_sort: 'name', rows_dir: 'desc' });
  assert.deepEqual(nextSort({ key: 'name', desc: true }, 'name'), { rows_sort: 'name', rows_dir: 'asc' });
  assert.deepEqual(nextSort({ key: 'name', desc: true }, 'mana_cost'), {
    rows_sort: 'mana_cost',
    rows_dir: 'asc',
  });
});
test('only a column of the section sorts; the address keeps rows_sort and rows_dir', async () => {
  const { catalogSort } = await import('../lib/catalog-state.ts');
  const read = (query: string, cardType: string) => catalogSort(new URLSearchParams(query), cardType);
  assert.deepEqual(read('rows_sort=name&rows_dir=desc', 'constructed'), { key: 'name', desc: true });
  assert.deepEqual(read('rows_sort=mana_cost', 'constructed'), { key: 'mana_cost', desc: false });
  assert.deepEqual(read('rows_sort=mana_cost&rows_dir=sideways', 'constructed'), {
    key: 'mana_cost',
    desc: false,
  });
  // Not a column of this table (or not sortable at all): no sort, the section's own order.
  assert.equal(read('rows_sort=mana_cost', 'hero'), null);
  assert.equal(read('rows_sort=class', 'constructed'), null);
  assert.equal(read("rows_sort=name'; DROP TABLE x", 'constructed'), null);
  assert.equal(read('', 'constructed'), null);
});
test('the PHP list gets the order as sort and dir, and nothing else of the table state', async () => {
  const { backendQuery } = await import('../lib/catalog-state.ts');
  const sent = backendQuery(
    new URLSearchParams('card_type=constructed&view=list&rows_sort=name&rows_dir=desc&page=2'),
  );
  assert.equal(sent.get('sort'), 'name');
  assert.equal(sent.get('dir'), 'desc');
  assert.equal(sent.has('rows_sort'), false);
  assert.equal(sent.has('rows_dir'), false);
  assert.equal(sent.get('page'), '2');
  assert.equal(backendQuery(new URLSearchParams('rows_sort=name')).get('dir'), 'asc');
  const plain = backendQuery(new URLSearchParams('card_type=constructed'));
  assert.equal(plain.has('sort') || plain.has('dir'), false);
});
test('the order survives filters and pages, but not another section or another view', () => {
  const kept = new URLSearchParams(
    catalogHref('card_type=constructed&view=list&rows_sort=name&rows_dir=desc', { page: 2 }).slice(2),
  );
  assert.equal(kept.get('rows_sort'), 'name');
  assert.equal(kept.get('rows_dir'), 'desc');
  const filtered = new URLSearchParams(
    catalogHref('card_type=constructed&view=list&rows_sort=name&rows_dir=desc&page=3', { q: 'a' }).slice(2),
  );
  assert.equal(filtered.get('rows_sort'), 'name');
  assert.equal(filtered.has('page'), false);
  const section = new URLSearchParams(
    catalogHref('card_type=constructed&view=list&rows_sort=name', { card_type: 'hero', view: 'list' }).slice(
      2,
    ),
  );
  assert.equal(section.has('rows_sort') || section.has('rows_dir'), false);
  const grid = new URLSearchParams(
    catalogHref('view=list&rows_sort=name&rows_dir=desc', { view: 'grid' }).slice(2),
  );
  assert.equal(grid.has('rows_sort') || grid.has('rows_dir'), false);
});
test('a filter chip keeps the order under the panel’s own names', async () => {
  const { chipQuery } = await import('../lib/catalog-state.ts');
  const next = new URLSearchParams(
    chipQuery('/?card_type=constructed&sort=name&dir=desc&media=golden', { key: 'mana_cost', desc: false }),
  );
  assert.equal(next.has('sort') || next.has('dir'), false);
  assert.equal(next.get('rows_sort'), 'mana_cost');
  assert.equal(next.get('rows_dir'), 'asc');
  assert.equal(next.get('media'), 'golden');
  assert.equal(new URLSearchParams(chipQuery('/?sort=name', null)).size, 0);
});
test('a raw sort or dir in the address never reaches the PHP list on its own', () => {
  const sent = backendQuery(new URLSearchParams('card_type=constructed&sort=attack&dir=desc'));
  assert.equal(sent.has('sort') || sent.has('dir'), false);
  const both = backendQuery(new URLSearchParams('sort=attack&dir=desc&rows_sort=name'));
  assert.equal(both.get('sort'), 'name');
  assert.equal(both.get('dir'), 'asc');
});
