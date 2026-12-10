import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import fc from 'fast-check';
import {
  carryFilters,
  groupLabelOf,
  groupTabs,
  isStatsHome,
  menuIdOf,
  sourceModules,
  sourcesMenuId,
  otherGroup,
  placeOf,
  resolveModule,
  statsGroups,
  statsHomeHref,
  statsHomeKey,
  statsHomeMenuId,
  statsHref,
  tabLink,
} from '../lib/stats-sections.ts';

const registry: Record<string, { title: string }> = JSON.parse(
  readFileSync(new URL('./fixtures/analytics-registry.json', import.meta.url), 'utf8'),
).modules;

test('five statistics groups in menu order, each module in exactly one place', () => {
  assert.deepEqual(
    statsGroups.map(group => group.label),
    ['Стандарт и Вольный', 'Статистика БГ', 'Арена', 'Карты', 'Патчи'],
  );
  const keys = statsGroups.flatMap(group => group.modules).map(item => item.key);
  assert.equal(new Set(keys).size, keys.length);
  // The source modules are not in any group.
  for (const { key } of sourceModules) assert.equal(keys.includes(key), false, key);
});

// `sources` (S4 #191) lives on «Источники данных» (S3 #190): no registry module falls into «Прочее».
test('every one of the 14 registry modules has a place and none falls into «Прочее»', () => {
  assert.equal(Object.keys(registry).length, 14);
  assert.equal(otherGroup(registry), null);
  for (const key of Object.keys(registry)) {
    const place = placeOf(key, registry);
    const listed =
      place.section === 'statistics'
        ? place.group.modules.some(item => item.key === key)
        : sourceModules.some(item => item.key === key);
    assert.ok(listed, key);
  }
});

test('the tabs of a group carry the short names and only the modules of that group', () => {
  assert.deepEqual(
    groupTabs(statsGroups[0], registry).map(tab => tab.label),
    ['Мета', 'Архетипы HSGuru', 'Архетипы HSReplay', 'Колоды', 'Карты'],
  );
  assert.deepEqual(
    groupTabs(statsGroups[1], registry).map(tab => tab.key),
    ['bg_heroes', 'bg_minions'],
  );
  assert.deepEqual(
    groupTabs(statsGroups[2], registry).map(tab => tab.label),
    ['Классы', 'Карты'],
  );
  // A module without a short name keeps its registry title.
  assert.deepEqual(groupTabs(statsGroups[4], registry), [{ key: 'patches', label: 'Патчи игры' }]);
  for (const group of statsGroups) for (const tab of groupTabs(group, registry)) assert.ok(registry[tab.key]);
});

test('source modules belong to «Источники данных»: no statistics group, no «Прочее», own addresses', () => {
  assert.deepEqual(
    sourceModules.map(item => item.key),
    ['overview', 'providers', 'sources'],
  );
  for (const { key } of sourceModules) {
    assert.equal(placeOf(key, registry).section, 'sources');
    assert.equal(menuIdOf(key, registry), sourcesMenuId);
    assert.equal(groupLabelOf(key, registry), 'Источники данных');
  }
  assert.equal(statsHref('overview'), '/?action=sources');
  assert.equal(statsHref('sources'), '/?action=sources');
  assert.equal(statsHref('providers'), '/?action=sources&tab=costs');
  // The future `sources` module (S4) and the old ones never fall into «Прочее».
  const extended = { ...registry, sources: { title: 'Источники' } };
  assert.equal(otherGroup(extended), null);
  assert.equal(
    statsGroups.some(group => group.modules.some(item => item.key === 'overview')),
    false,
  );
});

test('a module the map does not know is gathered in «Прочее» instead of being lost', () => {
  const extended = { ...registry, future_stats: { title: 'Новая статистика' } };
  const other = otherGroup(extended);
  assert.ok(other);
  assert.equal(other.label, 'Прочее');
  assert.deepEqual(groupTabs(other, extended), [{ key: 'future_stats', label: 'Новая статистика' }]);
  const place = placeOf('future_stats', extended);
  assert.equal(place.section === 'statistics' && place.group.key, 'other');
  assert.equal(menuIdOf('future_stats', extended), 'stats:other');
  // Known modules keep their group.
  assert.equal(menuIdOf('arena_cards', extended), 'stats:arena');
});

test('a link without `stats` opens the summary; old links and unknown keys still open a module', () => {
  assert.equal(isStatsHome(null), true);
  assert.equal(isStatsHome(undefined), true);
  assert.equal(isStatsHome(''), true);
  assert.equal(isStatsHome(statsHomeKey), true);
  for (const key of [...Object.keys(registry), 'nope']) assert.equal(isStatsHome(key), false, key);
  // Old links keep their module; an unknown key falls back to «Мета» (a useful page, not a blank one).
  assert.equal(resolveModule('nope', registry), 'meta');
  assert.equal(resolveModule(null, registry), 'meta');
  for (const key of Object.keys(registry)) assert.equal(resolveModule(key, registry), key);
  assert.equal(menuIdOf('meta', registry), 'stats:standard');
});

test('the summary has its own address and menu id; no module collides with it', () => {
  assert.equal(statsHomeHref, '/');
  assert.equal(statsHref(statsHomeKey), statsHomeHref);
  assert.equal(statsHref('meta'), '/?action=analytics&stats=meta');
  assert.equal(statsHomeMenuId, 'stats:home');
  assert.equal(statsHomeKey in registry, false);
  const ids = statsGroups.map(group => 'stats:' + group.key);
  assert.equal(ids.includes(statsHomeMenuId), false);
});

// --- Filters carried between tabs (E26 S6b) ---
type Rules = Parameters<typeof carryFilters>[1] & object;
const rules: Record<string, Rules> = JSON.parse(
  readFileSync(new URL('./fixtures/analytics-registry.json', import.meta.url), 'utf8'),
).modules;
const q = (text: string) => new URLSearchParams(text);

test('Мета → Архетипы HSGuru: формат и порог игр идут дальше, ранг и период нет', () => {
  const link = tabLink(
    'hsguru_archetypes',
    q('action=analytics&stats=meta&format=wild&rank=diamond_4to1&min_games=500'),
    rules,
    'meta',
  );
  assert.equal(link.href, '/?action=analytics&stats=hsguru_archetypes&format=wild&min_games=500');
  assert.deepEqual(link.dropped, ['rank']);
});

test('литеральные пары «из → в»', () => {
  const carry = (from: string, to: string, query: string) => carryFilters(q(query), rules[from], rules[to]);
  // Same names.
  assert.deepEqual(carry('meta', 'constructed_cards', 'format=wild').params, { format: 'wild' });
  // Another name and spelling of the rank.
  assert.deepEqual(carry('meta', 'constructed_cards', 'rank=diamond_4to1').params, {
    card_rank: 'diamond_4_1',
  });
  assert.deepEqual(carry('meta', 'archetypes', 'rank=diamond_4to1&format=wild').params, {
    rank_range: 'DIAMOND_FOUR_THROUGH_DIAMOND_ONE',
    game_type: 'RANKED_WILD',
  });
  // …and back.
  assert.deepEqual(carry('archetypes', 'meta', 'rank_range=DIAMOND&game_type=RANKED_WILD').params, {
    rank: 'diamond',
    format: 'wild',
  });
  // A value the target does not list is dropped, and named.
  assert.deepEqual(carry('meta', 'constructed_cards', 'rank=top_100'), { params: {}, dropped: ['rank'] });
  assert.deepEqual(carry('constructed_cards', 'meta', 'card_rank=platinum'), {
    params: {},
    dropped: ['card_rank'],
  });
  // An integer outside the target's enum (hsguru takes any number, meta only the listed ones).
  assert.deepEqual(carry('hsguru_archetypes', 'meta', 'min_games=60'), {
    params: {},
    dropped: ['min_games'],
  });
  assert.deepEqual(carry('meta', 'hsguru_archetypes', 'min_games=2500').params, { min_games: '2500' });
  // The numeric limits: meta lists 25 as an option, HSGuru takes 50 and more (min of its registry rule); 50 passes.
  assert.deepEqual(carry('meta', 'hsguru_archetypes', 'min_games=25'), {
    params: {},
    dropped: ['min_games'],
  });
  assert.deepEqual(carry('meta', 'hsguru_archetypes', 'min_games=50').params, { min_games: '50' });
  assert.deepEqual(carry('meta', 'hsguru_archetypes', 'min_games=5000').params, { min_games: '5000' });
  // A value the source itself does not take (typed by hand) is not a choice: not carried, no note.
  assert.deepEqual(carry('meta', 'hsguru_archetypes', 'min_games=60'), { params: {}, dropped: [] });
  assert.deepEqual(carry('meta', 'constructed_cards', 'format=bogus'), { params: {}, dropped: [] });
  // No such filter on the target.
  assert.deepEqual(carry('meta', 'bg_heroes', 'format=wild&min_games=500'), {
    params: {},
    dropped: ['format', 'min_games'],
  });
  assert.deepEqual(carry('meta', 'arena', 'format=wild').params, {});
});

test('ничего не выбрано, значения по умолчанию и чужие параметры не попадают ни в адрес, ни в заметку', () => {
  assert.deepEqual(carryFilters(q('action=analytics&stats=meta'), rules.meta, rules.bg_heroes), {
    params: {},
    dropped: [],
  });
  // A default the user never changed is not worth a note, though it still goes where it is understood.
  assert.deepEqual(carryFilters(q('format=standard'), rules.meta, rules.bg_heroes), {
    params: {},
    dropped: [],
  });
  assert.deepEqual(carryFilters(q('format=standard'), rules.meta, rules.hsguru_archetypes).params, {
    format: 'standard',
  });
  // `stats_q`, `page`, `sort` and what the source does not define never travel.
  assert.deepEqual(
    carryFilters(
      q('format=wild&page=3&sort=name&stats_q=abc&junk=1&card_rank=legend'),
      rules.meta,
      rules.hsguru_archetypes,
    ),
    { params: { format: 'wild' }, dropped: [] },
  );
});

test('БГ без format: переход не тащит лишних параметров, ссылка остаётся прежней', () => {
  const link = tabLink('bg_heroes', q('format=wild&rank=legend&min_games=500'), rules, 'meta');
  assert.equal(link.href, '/?action=analytics&stats=bg_heroes');
  assert.deepEqual(link.dropped, ['format', 'min_games']);
});

test('страницы источников и Обзор открываются по своим адресам', () => {
  assert.equal(tabLink('providers', q('format=wild'), rules, 'meta').href, '/?action=sources&tab=costs');
  assert.equal(tabLink('summary', q('format=wild'), rules, 'meta').href, '/');
});

test('свойство: в результат не попадает параметр, которого нет в реестре цели, и значение, которое цель не принимает', () => {
  const keys = Object.keys(rules).filter(key => key !== 'overview');
  const names = [
    'format',
    'game_type',
    'rank',
    'card_rank',
    'rank_range',
    'period',
    'min_games',
    'sort',
    'q',
    'page',
  ];
  // Values come from the registry itself: every option listed for that name in any module, numbers around the limits, noise.
  const byName = (name: string) => [
    ...new Set(
      Object.values(rules).flatMap(module => {
        const rule = module.params[name];
        return rule
          ? [
              ...(rule.values ?? []),
              ...(rule.type === 'int' ? ['0', '9', '25', '49', '50', '51', '1000000', '1000001'] : []),
            ]
          : [];
      }),
    ),
  ];
  const pair = fc.constantFrom(...names).chain(name =>
    fc.tuple(
      fc.constant(name),
      fc.oneof(
        {
          weight: 4,
          arbitrary: byName(name).length ? fc.constantFrom(...byName(name)) : fc.string({ maxLength: 6 }),
        },
        { weight: 1, arbitrary: fc.string({ maxLength: 12 }) },
      ),
    ),
  );
  let carried = 0;
  fc.assert(
    fc.property(
      fc.constantFrom(...keys.filter(key => names.some(name => rules[key].params[name]))),
      fc.constantFrom(...keys),
      fc.array(pair, { maxLength: 8 }),
      (from, to, pairs) => {
        const { params, dropped } = carryFilters(new URLSearchParams(pairs), rules[from], rules[to]);
        for (const [name, carriedValue] of Object.entries(params)) {
          carried += 1;
          const rule = rules[to].params[name];
          assert.ok(rule, `${name} is not a parameter of ${to}`);
          if (rule.type === 'enum')
            assert.ok(rule.values?.includes(carriedValue), `${carriedValue} is not allowed for ${name}`);
          if (rule.type === 'int') {
            assert.match(carriedValue, /^\d+$/);
            assert.ok(
              Number(carriedValue) >= (rule.min ?? 0) && Number(carriedValue) <= (rule.max ?? Infinity),
            );
          }
          assert.notEqual(carriedValue.trim(), '');
        }
        // A carried filter is never also reported as left out, and only source parameters are named.
        for (const name of dropped)
          assert.ok(rules[from].params[name], `${name} is not a parameter of ${from}`);
        assert.deepEqual(
          Object.keys(params).filter(name => dropped.includes(name)),
          [],
        );
      },
    ),
    { numRuns: 2000 },
  );
  // The registry-drawn values must really reach the carried branch, not only the dropped one.
  assert.ok(carried > 50, 'only ' + carried + ' carried values were generated');
});
