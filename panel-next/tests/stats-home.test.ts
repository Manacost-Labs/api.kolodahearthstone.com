import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  buildCard,
  buildSources,
  catalogLinks,
  dataDate,
  homeCards,
  readNumber,
  cardSlice,
  sourceNorm,
  topRows,
  type HomeCardDefinition,
} from '../lib/stats-home.ts';
import { analyticsRequest } from '../lib/analytics-query.ts';
import type { AnalyticsData } from '../lib/types.ts';

const registry = JSON.parse(
  readFileSync(new URL('./fixtures/analytics-registry.json', import.meta.url), 'utf8'),
).modules;
const card = (key: string) => homeCards.find(item => item.key === key) as HomeCardDefinition;
const answer = (rows: Record<string, unknown>[], extra: Partial<AnalyticsData> = {}): AnalyticsData => ({
  ok: true,
  title: 't',
  description: 'd',
  columns: [],
  rows,
  summary: [],
  meta: {},
  ...extra,
});
const asOf = '2026-11-19T11:00:02+00:00';
const now = Date.parse('2026-11-19T12:00:00Z');

test('four cards in the order of the screen, each reading an existing module with a link into its mode', () => {
  assert.deepEqual(
    homeCards.map(item => [item.key, item.module, item.href]),
    [
      ['standard', 'meta', '/?action=analytics&stats=meta&format=standard'],
      ['wild', 'meta', '/?action=analytics&stats=meta&format=wild'],
      ['bg', 'bg_heroes', '/?action=analytics&stats=bg_heroes'],
      ['arena', 'arena', '/?action=analytics&stats=arena'],
    ],
  );
  for (const item of homeCards) {
    assert.ok(registry[item.module], item.module);
    // Every filter of a card is a filter the module really has, with a value it allows.
    for (const [name, value] of Object.entries(item.params)) {
      const rule = registry[item.module].params[name];
      assert.ok(rule, `${item.module}.${name}`);
      if (rule.values) assert.ok(rule.values.includes(value), `${item.module}.${name}=${value}`);
    }
  }
});

test('the request of a card is the module request of the statistics page (format, mode, the largest limit)', () => {
  const ask = (key: string) => {
    const item = card(key);
    return analyticsRequest(new URLSearchParams(item.params), item.module, registry[item.module]).backend;
  };
  assert.equal(ask('standard').toString(), 'format=standard&module=meta');
  assert.equal(ask('wild').toString(), 'format=wild&module=meta');
  assert.equal(ask('bg').get('mode'), 'solo');
  assert.equal(ask('bg').get('limit'), '200');
  assert.equal(ask('bg').has('offset'), false);
  assert.equal(ask('arena').get('limit'), '100');
});

test('readNumber reads numbers and percent strings, and never turns a missing value into 0', () => {
  assert.equal(readNumber(52.3), 52.3);
  assert.equal(readNumber('7.98%'), 7.98);
  assert.equal(readNumber('58,5 %'), 58.5);
  for (const bad of [null, undefined, '', 'n/a', NaN, {}, '%']) assert.equal(readNumber(bad), null);
});

test('data date: summary data_as_of first, then meta.updated_at, otherwise none', () => {
  const summary = [{ key: 'data_as_of', label: 'Данные на', value: asOf }];
  assert.equal(
    dataDate(answer([], { summary, meta: { updated_at: '2026-11-01T00:00:00Z' } })),
    '2026-11-19T11:00:02.000Z',
  );
  assert.equal(
    dataDate(answer([], { meta: { updated_at: '2026-11-18T10:00:00Z' } })),
    '2026-11-18T10:00:00.000Z',
  );
  assert.equal(dataDate(answer([], { summary: [{ key: 'data_as_of', label: 'x', value: 'мусор' }] })), null);
  assert.equal(dataDate(answer([])), null);
  assert.equal(dataDate(null), null);
});

test('Standard/Wild: top three by share with icon, Russian name, share and win rate', () => {
  const rows = [
    { archetype: 'Aggro Hunter', class_name: 'Hunter', popularity: 5, winrate: 49.5 },
    { archetype: 'Plugh Xyzzy', class_name: 'Warlock', popularity: 12.25, winrate: '54.1%' },
    { archetype: 'Tempo Mage', class_name: 'Mage', popularity: '7.98%', winrate: 51 },
    { archetype: 'Combo Rogue', class_name: 'Rogue', popularity: 3, winrate: 60 },
  ];
  const top = topRows('standard', rows);
  assert.deepEqual(
    top.map(row => [row.rank, row.title, row.classSlug, row.first, row.second, row.up]),
    [
      [1, 'Plugh Xyzzy', 'warlock', '12,3 %', '54,1 %', true],
      [2, 'Tempo Mage', 'mage', '8,0 %', '51,0 %', true],
      [3, 'Aggro Hunter', 'hunter', '5,0 %', '49,5 %', false],
    ],
  );
  assert.ok(top.every(row => row.icon));
});

test('hsguru-style rows (popularity_pct) work too, and ties keep the answer order', () => {
  const top = topRows('wild', [
    { archetype: 'A Druid', popularity_pct: 4, winrate: 50 },
    { archetype: 'B Druid', popularity_pct: 4, winrate: 51 },
  ]);
  assert.deepEqual(
    top.map(row => [row.first, row.second]),
    [
      ['4,0\u00a0%', '50,0\u00a0%'],
      ['4,0\u00a0%', '51,0\u00a0%'],
    ],
  );
  assert.equal(top[0].rank, 1);
});

test('a row with a missing number stays with «—»; a row with no numbers at all is dropped; 1–2 rows show as they are', () => {
  const top = topRows('standard', [
    { archetype: 'Aggro Hunter', class_name: 'Hunter', popularity: 5 },
    { archetype: 'Empty Mage', class_name: 'Mage' },
    { archetype: 'Bad Rogue', class_name: 'Rogue', popularity: 'n/a', winrate: null },
  ]);
  assert.equal(top.length, 1);
  assert.deepEqual([top[0].first, top[0].second, top[0].up], ['5,0 %', '—', false]);
});

test('Battlegrounds: heroes by pick rate with average placement, no class icon, no invented win rate', () => {
  const top = topRows('bg', [
    { hero: 'Hero B', pick_rate_value: 40, avg_placement: 4.1, first_place: 99 },
    { hero: 'Hero A', pick_rate_value: 59.35, avg_placement: 3.98 },
    { name: 'Hero C', pick_rate_value: 10, avg_placement: null },
    { hero: 'Hero D', pick_rate_value: 5, avg_placement: 4.5 },
    { pick_rate_value: 70, avg_placement: 1 },
  ]);
  assert.deepEqual(
    top.map(row => [row.title, row.first, row.second, row.icon, row.classSlug, row.up]),
    [
      ['Hero A', '59,4 %', '3,98', false, null, false],
      ['Hero B', '40,0 %', '4,10', false, null, false],
      ['Hero C', '10,0 %', '—', false, null, false],
    ],
  );
});

test('Arena: classes by pick rate with the win rate; without a pick rate only the win rate', () => {
  const rows = [
    { class_name: 'Hunter', pick_rate: 47.29, win_rate: 51.69 },
    { class_name: 'Death Knight', pick_rate: 83.14, win_rate: 52.52 },
    { class_name: 'Mage', pick_rate: 20, win_rate: 48 },
    { class_name: 'Priest', pick_rate: 10, win_rate: 49 },
  ];
  const top = topRows('arena', rows);
  assert.deepEqual(
    top.map(row => [row.title, row.classSlug, row.first, row.second]),
    [
      ['Рыцарь смерти', 'deathknight', '83,1 %', '52,5 %'],
      ['Охотник', 'hunter', '47,3 %', '51,7 %'],
      ['Маг', 'mage', '20,0 %', '48,0 %'],
    ],
  );
  const onlyWins = buildCard(card('arena'), {
    data: answer([
      { class_name: 'Hunter', win_rate: 51 },
      { class_name: 'Mage', win_rate: 53 },
    ]),
    message: '',
  });
  assert.deepEqual(onlyWins.columns, ['Выбор', 'Винрейт']);
  assert.deepEqual(
    onlyWins.rows.map(row => row.title),
    ['Маг', 'Охотник'],
  );
});

test('a card with data: status, date, no stale flag for fresh data', () => {
  const built = buildCard(
    card('standard'),
    {
      data: answer([{ archetype: 'Aggro Hunter', class_name: 'Hunter', popularity: 5, winrate: 50 }], {
        summary: [{ key: 'data_as_of', label: 'Данные на', value: asOf }],
      }),
      message: '',
    },
    now,
  );
  assert.equal(built.status, 'ok');
  assert.equal(built.asOf, '2026-11-19T11:00:02.000Z');
  assert.equal(built.stale, false);
  assert.equal(built.href, '/?action=analytics&stats=meta&format=standard');
});

test('the freshness note uses the norm of the source of the data, not a constant of the tile', () => {
  const at = (ageHours: number, extra: Record<string, unknown> = {}, norm: number | null = 30) =>
    buildCard(
      card('arena'),
      {
        data: answer([{ class_name: 'Mage', win_rate: 50 }], {
          meta: { updated_at: new Date(now - ageHours * 3600_000).toISOString(), ...extra },
        }),
        message: '',
      },
      now,
      { staleAfterHours: norm },
    );
  assert.equal(at(30).stale, false);
  assert.equal(at(30).freshness?.label, 'данные свежие');
  const old = at(48);
  assert.equal(old.stale, true);
  assert.equal(old.freshness?.label, 'данные 2-дневной давности');
  // `meta.stale` is «older than the API's threshold», not a fallback: it never reads «источник на резерве».
  assert.equal(at(48, { stale: true }).freshness?.label, 'данные 2-дневной давности');
  assert.equal(at(1, { stale: true }).freshness?.label, 'данные устарели');
  assert.equal(at(1, { stale_cache: true }).freshness?.label, 'источник на резерве');
  // No norm for the source: the tile does not make one up, only the flags of the answer warn.
  assert.equal(at(24 * 30, {}, null).stale, false);
  assert.equal(at(24 * 30, { stale: true }, null).freshness?.label, 'данные устарели');
  assert.equal(at(24 * 30, { stale_cache: true }, null).freshness?.label, 'источник на резерве');
});

test('the norm comes from the row of the source named in meta.source_id', () => {
  const rows = [
    { source_id: 'a', stale_after_hours: 24 },
    { source_id: 'b', stale_after_hours: 30 },
    { source_id: 'c', stale_after_hours: null },
  ];
  const data = (id: unknown) => answer([], { meta: { source_id: id } });
  assert.equal(sourceNorm(data('b'), rows), 30);
  for (const id of ['c', 'zzz', '', undefined, 5]) assert.equal(sourceNorm(data(id), rows), null);
  assert.equal(sourceNorm(null, rows), null);
  assert.equal(sourceNorm(data('a'), undefined), null);
});

test('the slice of a tile is the request filters and the module defaults, nothing invented', () => {
  const module = (key: string) => registry[key];
  assert.equal(cardSlice(card('standard'), module('meta')), 'Легенда · 24 часа · от 100 игр');
  assert.equal(cardSlice(card('wild'), module('meta')), 'Легенда · 24 часа · от 100 игр');
  assert.equal(cardSlice(card('bg'), module('bg_heroes')), 'Соло · Лучшие 50 %');
  assert.equal(cardSlice(card('arena'), module('arena')), 'классы по частоте выбора');
  // A module the registry does not describe: no filters to name.
  assert.equal(cardSlice(card('standard'), undefined), '');
  assert.deepEqual(
    homeCards.map(item => item.columns),
    [
      ['Доля', 'Винрейт'],
      ['Доля', 'Винрейт'],
      ['Выбор', 'Ср. место'],
      ['Выбор', 'Винрейт'],
    ],
  );
});

test('a failed module becomes an error card with its message and keeps its link; the others are untouched', () => {
  const failed = buildCard(card('bg'), { data: null, message: 'Не удалось загрузить статистику.' });
  assert.equal(failed.status, 'error');
  assert.equal(failed.message, 'Не удалось загрузить статистику.');
  assert.equal(failed.href, '/?action=analytics&stats=bg_heroes');
  assert.deepEqual([failed.rows, failed.asOf], [[], null]);
  const fine = buildCard(
    card('arena'),
    { data: answer([{ class_name: 'Mage', win_rate: 50, pick_rate: 5 }]), message: '' },
    now,
  );
  assert.equal(fine.status, 'ok');
});

test('an answer without usable rows is an empty card, still with its date', () => {
  const empty = buildCard(
    card('standard'),
    { data: answer([], { meta: { updated_at: asOf } }), message: '' },
    now,
  );
  assert.equal(empty.status, 'empty');
  assert.equal(empty.asOf, '2026-11-19T11:00:02.000Z');
  const junk = buildCard(card('standard'), { data: answer([{ archetype: 'X Mage' }]), message: '' }, now);
  assert.equal(junk.status, 'empty');
  assert.equal(
    buildCard(card('standard'), { data: answer(undefined as never), message: '' }).status,
    'empty',
  );
});

const source = (id: string, status: string, extra: Record<string, unknown> = {}) => ({
  source_id: id,
  title: 'Источник ' + id,
  site_name: 'Сайт ' + id,
  status,
  status_label: 'Статус ' + status,
  tone: 'warning',
  ...extra,
});
const kpi = (key: string, value: string | number, tone = 'neutral') => ({ key, label: key, value, tone });

test('sources: the four numbers are the KPI of the module as written', () => {
  const block = buildSources({
    data: answer([], {
      summary: [
        kpi('sources', 14),
        kpi('working', 9, 'good'),
        kpi('attention', 3, 'warning'),
        kpi('cost_30d', '$7.29'),
        kpi('storage', '873,3 МБ'),
      ],
    }),
    message: '',
  });
  assert.equal(block.status, 'ok');
  assert.ok(block.kpis.every(item => item.known && !item.note));
  assert.deepEqual(
    block.kpis.map(item => [item.label, item.value, item.tone]),
    [
      ['Работают', '9', 'good'],
      ['Требуют внимания', '3', 'warning'],
      ['Расход за 30 дней', '$7.29', 'neutral'],
      ['Объём данных', '873,3 МБ', 'neutral'],
    ],
  );
  assert.equal(block.href, '/?action=sources');
});

test('sources: an unknown cost or volume is «нет данных» with a reason and a link, never 0 (R2)', () => {
  for (const unknown of [
    { value: '—', raw: null },
    { value: '', raw: null },
    { value: 'нет замера' },
    { value: '$0.00', raw: null },
  ]) {
    const block = buildSources({
      data: answer([], {
        summary: [
          kpi('working', 2),
          { ...kpi('cost_30d', ''), ...unknown },
          { ...kpi('storage', ''), ...unknown },
        ],
      }),
      message: '',
    });
    const [cost, storage] = block.kpis.slice(2);
    assert.deepEqual(
      [cost.value, cost.known, cost.note, cost.linkLabel, cost.href],
      ['нет данных', false, 'учёт расходов не подключён', 'Расходы', '/?action=sources&tab=costs'],
    );
    assert.deepEqual(
      [storage.value, storage.known, storage.note, storage.linkLabel, storage.href],
      ['нет данных', false, 'объём ещё не измерен', 'Источники', '/?action=sources'],
    );
  }
});

test('sources: a KPI the module did not send is not a number: «нет данных», and the known ones stay as written', () => {
  const block = buildSources({ data: answer([], { summary: [kpi('working', 2)] }), message: '' });
  assert.deepEqual(
    block.kpis.map(item => item.value),
    ['2', 'нет данных', 'нет данных', 'нет данных'],
  );
  assert.deepEqual(
    block.kpis.map(item => item.known),
    [true, false, false, false],
  );
  const known = buildSources({
    data: answer([], { summary: [{ ...kpi('cost_30d', '$0.00'), raw: 0 } as never, kpi('storage', '0 Б')] }),
    message: '',
  });
  assert.deepEqual(
    known.kpis.slice(2).map(item => [item.value, item.known, item.note]),
    [
      ['$0.00', true, ''],
      ['0 Б', true, ''],
    ],
  );
});

test('sources: «требуют внимания» are all rows except working and disabled, worst first, five at most', () => {
  const rows = [
    source('a', 'ok'),
    source('b', 'provisional'),
    source('c', 'disabled'),
    source('d', 'degraded'),
    source('e', 'stale'),
    source('f', 'missing'),
    source('g', 'waiting'),
    source('h', 'stale'),
    source('i', 'degraded'),
  ];
  const block = buildSources({ data: answer(rows), message: '' });
  assert.deepEqual(
    block.attention.map(item => item.id),
    ['f', 'e', 'h', 'd', 'i'],
  );
  assert.equal(block.attentionTotal, 7);
  assert.equal(block.attentionMore, 2);
  assert.equal(block.attention[0].statusLabel, 'Статус missing');
  assert.equal(block.attention[0].reason, 'данных ещё нет');
  assert.equal(block.runsHref, '/?action=sources&tab=runs');
  assert.equal(block.attention[0].site, 'Сайт f');
  assert.equal(block.attention[0].href, '/?action=sources&source=f');
  assert.equal(block.attentionHref, '/?action=sources&rows=attention');
});

test('sources: a row without title or id still reads, the id is escaped in the link', () => {
  const block = buildSources({
    data: answer([source('x y&z', 'missing', { title: '' }), { status: 'stale' }]),
    message: '',
  });
  assert.equal(block.attention[0].title, 'x y&z');
  assert.equal(block.attention[0].href, '/?action=sources&source=x%20y%26z');
  assert.equal(block.attention[1].title, 'Источник без названия');
  assert.equal(block.attention[1].href, '/?action=sources');
});

test('sources: a failure is an error block with the message; nothing else is invented', () => {
  const block = buildSources({ data: null, message: 'Не удалось загрузить статистику.' });
  assert.deepEqual(
    [block.status, block.message, block.kpis, block.attention, block.attentionTotal],
    ['error', 'Не удалось загрузить статистику.', [], [], 0],
  );
});

test("catalogue block: the sections of the menu with the same addresses, the owner's first", () => {
  const links = catalogLinks();
  assert.deepEqual(
    links.slice(0, 4).map(item => [item.label, item.href]),
    [
      ['Карты БГ (редактор)', '/?action=list'],
      ['Стандарт / Вольный', '/?card_type=constructed'],
      ['Герои', '/?card_type=hero'],
      ['Скины героев', '/?card_type=hero_skin'],
    ],
  );
  assert.equal(links.length, 14);
  assert.equal(new Set(links.map(item => item.key)).size, 14);
});

const hours = (value: number) => new Date(now - value * 3600_000).toISOString();

test('sources: each line says why and how long ago; the oldest of the same status comes first', () => {
  const block = buildSources(
    {
      data: answer([
        source('new', 'stale', { last_success_at: hours(40), stale_after_hours: 30 }),
        source('old', 'stale', { last_success_at: hours(24 * 9), stale_after_hours: 30 }),
        source('err', 'degraded', { last_success_at: hours(3) }),
      ]),
      message: '',
    },
    now,
  );
  assert.deepEqual(
    block.attention.map(item => [item.id, item.reason]),
    [
      ['old', 'не обновлялось 9 дн. · норма — раз в 30 ч'],
      ['new', 'не обновлялось 40 ч · норма — раз в 30 ч'],
      ['err', 'последний запуск с ошибкой · успешный сбор 3 ч назад'],
    ],
  );
});

test('sources: more than three sources of one site become one line with the count and the oldest age', () => {
  const stale = (id: string, site: string, age: number) =>
    source(id, 'stale', {
      site,
      site_name: site === 'hsreplay' ? 'HSReplay' : 'HSGuru',
      last_success_at: hours(age),
    });
  const rows = [
    ...Array.from({ length: 17 }, (_, index) => stale('r' + index, 'hsreplay', 40 + index * 12)),
    stale('g1', 'hsguru', 50),
    source('m', 'missing', { site: 'hsguru', site_name: 'HSGuru' }),
  ];
  const block = buildSources({ data: answer(rows), message: '' }, now);
  assert.equal(block.attentionTotal, 19);
  assert.deepEqual(
    block.attention.map(item => [item.kind, item.title, item.reason]),
    [
      ['source', 'Источник m', 'данных ещё нет'],
      ['group', 'HSReplay — 17 источников', 'самый давний 10 дн. назад'],
      ['source', 'Источник g1', 'не обновлялось 2 дн.'],
    ],
  );
  const group = block.attention[1];
  assert.equal(group.href, '/?action=sources&rows=attention&site=hsreplay');
  assert.equal(group.count, 17);
  assert.equal(group.statusLabel, '');
  assert.equal(block.attentionMore, 0);
  // Three or fewer stay as separate lines.
  const few = buildSources({ data: answer(rows.slice(0, 3)), message: '' }, now);
  assert.deepEqual(
    few.attention.map(item => item.kind),
    ['source', 'source', 'source'],
  );
});

test('sources: the links of the block — the list, «Запуски», and a group line to the site filter', () => {
  const block = buildSources({ data: answer([]), message: '' });
  assert.deepEqual([block.href, block.runsHref], ['/?action=sources', '/?action=sources&tab=runs']);
});
