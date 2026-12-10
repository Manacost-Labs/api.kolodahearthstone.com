import assert from 'node:assert/strict';
import { test } from 'node:test';
import fc from 'fast-check';
import { buildPaletteIndex, fold, matchEntries, pageEntries } from '../lib/palette-index.ts';

const index = buildPaletteIndex('/?action=list', [
  ['/?card_type=minion', 'Существа'],
  ['/?card_type=hero', 'Герои'],
]);
const first = (query: string) => matchEntries(index, query)[0]?.label;
const hrefOf = (query: string) => matchEntries(index, query)[0]?.href;

test('the words the owner types lead to «Расходы» and «Запуски» and «API-токены»', () => {
  for (const word of ['расход', 'расходы', 'стоим', 'стоимость', 'цена', 'деньги', 'траты', 'Расходы'])
    assert.equal(first(word), 'Расходы', word);
  assert.equal(hrefOf('расход'), '/?action=sources&tab=costs');
  for (const word of ['запуски', 'запуск', 'прогоны', 'ошибки', 'ошибки сбора'])
    assert.equal(first(word), 'Запуски', word);
  assert.equal(hrefOf('запуски'), '/?action=sources&tab=runs');
  for (const word of ['токен', 'ключ', 'api']) assert.equal(first(word), 'API-токены', word);
});

test('«Настройки» finds both settings pages, the catalogue is found as «карты» and «редактор»', () => {
  assert.deepEqual(
    matchEntries(index, 'настройки').map(entry => entry.label),
    ['API-токены', 'Переводы Wiki'],
  );
  assert.equal(first('редактор'), 'Каталог карт');
  assert.equal(first('перевод'), 'Переводы Wiki');
  assert.equal(first('список'), 'Список источников');
});

test('case and «ё» do not matter; words match by their start, in any order', () => {
  assert.equal(fold('  ЁЛКА  Ёж '), 'елка еж');
  assert.equal(first('РАСХОД'), 'Расходы');
  assert.equal(first('источники данных'), 'Источники данных');
  assert.equal(first('данных источники'), 'Источники данных');
  // A word inside another word is not a start.
  assert.deepEqual(matchEntries(index, 'ходы'), []);
});

test('an empty query lists everything in index order; text with no letters finds nothing', () => {
  assert.equal(matchEntries(index, '').length, index.length);
  assert.equal(matchEntries(index, '   ').length, index.length);
  assert.deepEqual(matchEntries(index, '??'), []);
  assert.deepEqual(matchEntries(index, 'zzzzqq'), []);
});

test('no two entries share a key, and the tab entries point at distinct tabs', () => {
  const keys = index.map(entry => entry.key);
  assert.equal(new Set(keys).size, keys.length);
  const tabs = pageEntries.filter(entry => entry.key.startsWith('tab:')).map(entry => entry.href);
  assert.deepEqual(tabs, ['/?action=sources', '/?action=sources&tab=costs', '/?action=sources&tab=runs']);
});

test('any case of a synonym gives the same first result as the synonym itself', () => {
  const words = pageEntries.flatMap(entry => entry.synonyms.map(word => [word, entry.key] as const));
  fc.assert(
    fc.property(
      fc.constantFrom(...words),
      fc.array(fc.boolean(), { minLength: 40, maxLength: 40 }),
      ([word], flips) => {
        const mixed = [...word]
          .map((char, position) => (flips[position % flips.length] ? char.toUpperCase() : char))
          .join('');
        assert.equal(matchEntries(index, mixed)[0]?.key, matchEntries(index, word)[0]?.key);
        // «е» typed for «ё» and the other way round.
        assert.equal(matchEntries(index, word.replace(/е/g, 'ё'))[0]?.key, matchEntries(index, word)[0]?.key);
      },
    ),
  );
});

test('a word that matches nothing leaves no result, even next to a matching one', () => {
  assert.deepEqual(matchEntries(index, 'расход zzz'), []);
  assert.equal(first('расход'), 'Расходы');
});

test('rank decides before index position: an exact synonym of a later entry beats a prefix of an earlier one', () => {
  const entry = (key: string, label: string, synonyms: string[] = []) => ({
    key,
    label,
    href: '/' + key,
    synonyms,
  });
  const custom = [
    entry('a', 'Запуски источников'),
    entry('b', 'Прочее', ['запуск']),
    entry('c', 'Другое', ['сначала запуск']),
  ];
  // b: synonym equal to the query (rank 0); a: label starts with it (1); c: the word anywhere (2).
  assert.deepEqual(
    matchEntries(custom, 'запуск').map(row => row.key),
    ['b', 'a', 'c'],
  );
  // Same rank: index order.
  assert.deepEqual(
    matchEntries([entry('x', 'Запуск 1'), entry('y', 'Запуск 2')], 'запуск').map(row => row.key),
    ['x', 'y'],
  );
});
