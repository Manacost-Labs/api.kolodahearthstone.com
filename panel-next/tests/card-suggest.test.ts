import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  announce,
  createSuggester,
  maxSuggestions,
  parseSuggestions,
  suggestUrl,
  type SuggestState,
} from '../lib/card-suggest.ts';

const row = (ru: string, en: string, set: string, extra: Record<string, unknown> = {}) => ({
  card_id: `${set}_${en}`,
  name: { ru, en },
  card_set: set,
  mana_cost: 2,
  card_type: { slug: 'MINION' },
  images: { card: 'https://art.example/x.png' },
  ...extra,
});

test('one suggestion per Russian name, API order kept', () => {
  const list = parseSuggestions({
    data: [
      row('Маг крови Талнос', 'Bloodmage Thalnos', 'CORE'),
      row('Маг крови Талнос', 'Bloodmage Thalnos', 'LEGACY'),
      row('маг крови талнос', 'Bloodmage Thalnos', 'VANILLA'),
      row('Огненный шар', 'Fireball', 'CORE', { card_type: { slug: 'SPELL' }, mana_cost: 4 }),
    ],
  });
  assert.deepEqual(
    list.map(item => [item.name, item.nameEn, item.cost, item.type]),
    [
      ['Маг крови Талнос', 'Bloodmage Thalnos', 2, 'Существо'],
      ['Огненный шар', 'Fireball', 4, 'Заклинание'],
    ],
  );
});

test('rows without a name, a null cost and an unsafe image are handled', () => {
  const list = parseSuggestions({
    data: [
      { name: {} },
      row('Герой', 'Hero', 'X', { mana_cost: null, images: { card: 'javascript:alert(1)' } }),
    ],
  });
  assert.equal(list.length, 1);
  assert.equal(list[0].cost, null);
  assert.equal(list[0].image, '');
  assert.deepEqual(parseSuggestions(null), []);
  assert.deepEqual(parseSuggestions({ data: 'x' }), []);
});

test('the list is capped', () => {
  const data = Array.from({ length: 30 }, (_, index) => row('Карта ' + index, 'Card ' + index, 'S'));
  assert.equal(parseSuggestions({ data }).length, maxSuggestions);
});

test('the request is a same-origin catalog search', () => {
  const url = suggestUrl(' тал ');
  assert.ok(url.startsWith('/api/v1/card-catalog?'));
  assert.equal(new URLSearchParams(url.split('?')[1]).get('q'), 'тал');
});

test('announcement agrees in number', () => {
  assert.match(announce(1, 'x'), /^Доступна 1 подсказка/);
  assert.match(announce(3, 'x'), /^Доступно 3 подсказки/);
  assert.match(announce(8, 'x'), /^Доступно 8 подсказок/);
  assert.match(announce(11, 'x'), /^Доступно 11 подсказок/);
  assert.equal(announce(0, ' тал '), 'По запросу «тал» ничего не найдено');
});

const wait = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
const json = (body: unknown, ok = true) =>
  ({ ok, status: ok ? 200 : 500, json: async () => body }) as Response;

test('a typing burst makes one request; under two characters none; credentials are omitted', async () => {
  const calls: { url: string; init?: RequestInit }[] = [];
  const states: SuggestState[] = [];
  const suggester = createSuggester({
    delay: 10,
    onState: state => states.push(state),
    fetcher: async (url, init) => {
      calls.push({ url: String(url), init });
      return json({ data: [row('Маг крови Талнос', 'Bloodmage Thalnos', 'CORE')] });
    },
  });
  suggester.input('т');
  await wait(30);
  assert.equal(calls.length, 0);
  assert.deepEqual(states.at(-1), { status: 'idle' });
  suggester.input('та');
  suggester.input('тал');
  suggester.input('талн');
  await wait(60);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].init?.credentials, 'omit');
  assert.ok(calls[0].url.includes('q=%D1%82%D0%B0%D0%BB%D0%BD'));
  const last = states.at(-1);
  assert.equal(last?.status, 'ready');
});

test('a stale in-flight request is aborted and its answer is dropped', async () => {
  const signals: AbortSignal[] = [];
  const states: SuggestState[] = [];
  const suggester = createSuggester({
    delay: 5,
    onState: state => states.push(state),
    fetcher: async (_url, init) => {
      signals.push(init?.signal as AbortSignal);
      await wait(signals.length === 1 ? 60 : 5);
      return json({ data: [row(signals.length === 1 ? 'Старая' : 'Новая', 'x', 'S')] });
    },
  });
  suggester.input('ст');
  await wait(20);
  suggester.input('нов');
  await wait(120);
  assert.equal(signals[0].aborted, true);
  const ready = states.filter(state => state.status === 'ready');
  assert.equal(ready.length, 1);
  assert.equal(ready[0].status === 'ready' && ready[0].items[0].name, 'Новая');
});

test('a failure or a 500 gives the error state, never a throw', async () => {
  for (const fetcher of [
    async () => json({}, false),
    async () => {
      throw Error('offline');
    },
  ]) {
    const states: SuggestState[] = [];
    const suggester = createSuggester({ delay: 1, onState: state => states.push(state), fetcher });
    suggester.input('тал');
    await wait(30);
    assert.equal(states.at(-1)?.status, 'error');
  }
});

test('cancel drops the pending request', async () => {
  let calls = 0;
  const suggester = createSuggester({
    delay: 10,
    onState: () => {},
    fetcher: async () => {
      calls++;
      return json({ data: [] });
    },
  });
  suggester.input('тал');
  suggester.cancel();
  await wait(40);
  assert.equal(calls, 0);
});
