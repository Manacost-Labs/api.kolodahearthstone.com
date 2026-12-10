import test from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';
import { readDirection, sortKey, sortRows, tierOrder } from '../lib/table-sort.ts';
import { columnHint } from '../lib/column-hints.ts';
import { columnLabel } from '../lib/format.ts';

const names = (rows: { name: string }[]) => rows.map(row => row.name);
const classColumn = { key: 'cardClass' };

test('a class sorts by its Russian name, not by the code', () => {
  const codes = ['DEATHKNIGHT', 'WARRIOR', 'DEMONHUNTER', 'DRUID', 'MAGE', 'HUNTER', 'PRIEST', 'NEUTRAL'];
  const rows = codes.map(cardClass => ({ cardClass }));
  // Воин, Друид, Жрец, Маг, Нейтральная, Охотник, Охотник на демонов, Рыцарь смерти
  const expected = ['WARRIOR', 'DRUID', 'PRIEST', 'MAGE', 'NEUTRAL', 'HUNTER', 'DEMONHUNTER', 'DEATHKNIGHT'];
  assert.deepEqual(
    sortRows(rows, classColumn, 'asc').map(row => row.cardClass),
    expected,
  );
  assert.deepEqual(
    sortRows(rows, classColumn, 'desc').map(row => row.cardClass),
    [...expected].reverse(),
  );
});

test('a spelling variant of the class sorts with its Russian name', () => {
  const rows = [{ cardClass: 'Warlock' }, { cardClass: 'DEMONHUNTER' }, { cardClass: 'Demon Hunter' }];
  assert.deepEqual(
    sortRows(rows, classColumn, 'asc').map(row => row.cardClass),
    ['DEMONHUNTER', 'Demon Hunter', 'Warlock'],
  );
});

test('the tier reads S, A, B, C, D, F, not alphabetically', () => {
  const rows = ['C', 'S', 'F', 'A', 'D', 'B'].map(tier => ({ tier }));
  const column = { key: 'tier', type: 'status' };
  assert.deepEqual(
    sortRows(rows, column, 'asc').map(row => row.tier),
    ['S', 'A', 'B', 'C', 'D', 'F'],
  );
  assert.deepEqual(
    sortRows(rows, column, 'desc').map(row => row.tier),
    ['F', 'D', 'C', 'B', 'A', 'S'],
  );
  assert.deepEqual([...tierOrder], ['S', 'A', 'B', 'C', 'D', 'F']);
});

test('a tavern tier is a number, not a letter', () => {
  const rows = [{ tavern_tier: 10 }, { tavern_tier: 2 }, { tavern_tier: 1 }];
  assert.deepEqual(
    sortRows(rows, { key: 'tavern_tier', type: 'number' }, 'asc').map(row => row.tavern_tier),
    [1, 2, 10],
  );
});

test('shares written as text sort by their number', () => {
  const rows = [{ p: '9.5%' }, { p: '100.0%' }, { p: '58,5 %' }, { p: 12 }, { p: null }];
  assert.deepEqual(
    sortRows(rows, { key: 'p', type: 'percent' }, 'asc').map(row => row.p),
    ['9.5%', 12, '58,5 %', '100.0%', null],
  );
});

test('numbers sort as numbers, also when they arrive as text', () => {
  const rows = [{ n: '9' }, { n: '100' }, { n: 10.5 }, { n: '-3' }];
  assert.deepEqual(
    sortRows(rows, { key: 'n' }, 'asc').map(row => row.n),
    ['-3', '9', 10.5, '100'],
  );
});

test('empty values — null, undefined, empty text, a dash — are last in both directions', () => {
  const rows = [
    { name: 'empty-null', v: null },
    { name: 'b', v: 'Бета' },
    { name: 'empty-dash', v: '—' },
    { name: 'a', v: 'Альфа' },
    { name: 'empty-text', v: '' },
    { name: 'empty-undefined' },
    { name: 'empty-spaces', v: '  ' },
  ];
  for (const direction of ['asc', 'desc'] as const) {
    const sorted = names(sortRows(rows, { key: 'v' }, direction));
    assert.deepEqual(sorted.slice(0, 2), direction === 'asc' ? ['a', 'b'] : ['b', 'a']);
    assert.ok(sorted.slice(2).every(name => name.startsWith('empty')));
  }
});

test('equal values keep their incoming order in both directions', () => {
  const rows = [
    { name: 'x', v: 1 },
    { name: 'y', v: 1 },
    { name: 'z', v: 0 },
    { name: 'w', v: 1 },
  ];
  assert.deepEqual(names(sortRows(rows, { key: 'v' }, 'asc')), ['z', 'x', 'y', 'w']);
  assert.deepEqual(names(sortRows(rows, { key: 'v' }, 'desc')), ['x', 'y', 'w', 'z']);
});

test('dates sort by the moment, not by the text a cell shows', () => {
  const rows = [
    { at: '2026-03-01 10:00:00' },
    { at: '2025-12-31 23:59:59' },
    { at: 1_760_000_000 },
    { at: 'нет данных' },
  ];
  assert.deepEqual(
    sortRows(rows, { key: 'at', type: 'date' }, 'asc').map(row => row.at),
    [1_760_000_000, '2025-12-31 23:59:59', '2026-03-01 10:00:00', 'нет данных'],
  );
});

test('text sorts by Russian alphabet (ё is a variant of е) and numbers inside words in order', () => {
  const rows = [{ t: 'Ящер' }, { t: 'Ёж' }, { t: 'Арена 10' }, { t: 'Арена 2' }, { t: 'Енот' }];
  assert.deepEqual(
    sortRows(rows, { key: 't' }, 'asc').map(row => row.t),
    ['Арена 2', 'Арена 10', 'Ёж', 'Енот', 'Ящер'],
  );
});

test('the input rows are not changed', () => {
  const rows = [{ v: 2 }, { v: 1 }];
  const copy = structuredClone(rows);
  sortRows(rows, { key: 'v' }, 'asc');
  assert.deepEqual(rows, copy);
});

test('rows_dir: only «desc» is descending', () => {
  assert.equal(readDirection('desc'), 'desc');
  for (const value of ['asc', '', null, undefined, 'DESC', 'up']) assert.equal(readDirection(value), 'asc');
});

test('an empty class stays empty: last in both directions, never relabelled', () => {
  const rows = [{ cardClass: '' }, { cardClass: 'DRUID' }, { cardClass: null }, { cardClass: 'NEUTRAL' }];
  for (const direction of ['asc', 'desc'] as const) {
    const sorted = sortRows(rows, classColumn, direction).map(row => row.cardClass);
    assert.deepEqual(sorted.slice(2), ['', null]);
  }
});

test('a date column: text that is no date stays after the dates, also descending', () => {
  const rows = [{ at: 'скоро' }, { at: '2026-01-01 00:00:00' }, { at: '2026-02-01 00:00:00' }];
  const column = { key: 'at', type: 'date' };
  for (const direction of ['asc', 'desc'] as const)
    assert.equal(sortRows(rows, column, direction)[2].at, 'скоро');
});

test('column hints ignore names inherited from Object', () => {
  for (const key of ['constructor', 'toString', '__proto__']) assert.equal(columnHint(key), undefined);
});

const cell = fc.oneof(
  fc.constant(null),
  fc.constant(''),
  fc.constant('—'),
  fc.integer({ min: -50, max: 50 }),
  fc.double({ min: -50, max: 50, noNaN: true }),
  fc.constantFrom('S', 'A', 'B', 'C', 'D', 'F', 'DRUID', 'Mage', 'NEUTRAL', 'Охотник', 'ёж', 'яблоко'),
  fc.stringMatching(/^[а-яё]{0,5}$/),
);
const columnArb = fc.constantFrom(
  { key: 'tier', type: 'status' },
  { key: 'cardClass' },
  { key: 'games', type: 'number' },
  { key: 'name' },
  { key: 'updated_at', type: 'date' },
);
const empty = (column: { key: string; type?: string }, value: unknown) =>
  sortKey(column, value).kind === 'empty';

test('property: empty cells always end the list, whatever the column and direction', () => {
  fc.assert(
    fc.property(
      columnArb,
      fc.array(cell, { maxLength: 25 }),
      fc.constantFrom('asc', 'desc'),
      (column, values, direction) => {
        const rows = values.map(value => ({ [column.key]: value }));
        const flags = sortRows(rows, column, direction).map(row => empty(column, row[column.key]));
        const firstEmpty = flags.indexOf(true);
        return firstEmpty === -1 || flags.slice(firstEmpty).every(Boolean);
      },
    ),
  );
});

test('property: ascending and descending are mirror images; ties keep their input order', () => {
  fc.assert(
    fc.property(columnArb, fc.array(cell, { maxLength: 25 }), (column, values) => {
      const rows = values.map((value, id) => ({ id, [column.key]: value }));
      const asc = sortRows(rows, column, 'asc');
      const desc = sortRows(rows, column, 'desc');
      const kindOf = (row: (typeof rows)[number]) => sortKey(column, row[column.key]).kind;
      const full = (list: typeof rows, kind: string) => list.filter(row => kindOf(row) === kind);
      const sameKey = (a: (typeof rows)[number], b: (typeof rows)[number]) =>
        JSON.stringify(sortKey(column, a[column.key])) === JSON.stringify(sortKey(column, b[column.key]));
      const groups = (list: typeof rows) => {
        const out: number[][] = [];
        for (const row of list) {
          const last = out.at(-1);
          if (last && sameKey(rows[last[0]], row)) last.push(row.id);
          else out.push([row.id]);
        }
        return out;
      };
      // Per kind (numbers, then text): same ties in input order, groups in opposite order.
      const mirrored = ['number', 'text'].every(kind => {
        const ascGroups = groups(full(asc, kind));
        const descGroups = groups(full(desc, kind));
        return (
          JSON.stringify(ascGroups) === JSON.stringify([...descGroups].reverse()) &&
          ascGroups.every(group => group.every((id, i) => i === 0 || group[i - 1] < id))
        );
      });
      return mirrored && asc.length === rows.length && new Set(asc.map(row => row.id)).size === rows.length;
    }),
  );
});

test('property: sorting is idempotent and independent of the incoming order of distinct rows', () => {
  fc.assert(
    fc.property(columnArb, fc.uniqueArray(cell, { maxLength: 20, selector: String }), (column, values) => {
      const rows = values.map(value => ({ [column.key]: value }));
      const once = sortRows(rows, column, 'asc');
      const keys = (list: typeof rows) => list.map(row => JSON.stringify(sortKey(column, row[column.key])));
      return (
        JSON.stringify(sortRows(once, column, 'asc')) === JSON.stringify(once) &&
        JSON.stringify(keys(sortRows([...rows].reverse(), column, 'asc'))) === JSON.stringify(keys(once))
      );
    }),
  );
});

test('the unfamiliar headers have a hint, the plain ones do not', () => {
  for (const key of ['turns', 'duration_minutes', 'climbing_speed'])
    assert.match(columnHint(key) ?? '', /[а-яё]{4,}/i, key);
  assert.equal(columnHint('name'), undefined);
  assert.equal(columnHint('DBF_ID'), columnHint('dbf_id'));
});

test('a DBF column reads «Код DBF» whatever the source calls it', () => {
  for (const key of ['dbf', 'dbf_id', 'dbfId']) assert.equal(columnLabel(key, 'DBF'), 'Код DBF');
});
