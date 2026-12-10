import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  announce,
  cardSearchUrl,
  charLength,
  clampLimit,
  createCardSearcher,
  parseCardSearch,
  sectionHref,
  singleMatch,
  type CardSearchState,
} from '../lib/card-search.ts';

const item = (key: string, name: string, dbf: number | null = 1, image = '') => ({
  key,
  name,
  card_id: key,
  dbf,
  image,
});
const answer = (
  query: string,
  sections: { card_type: string; label: string; total?: number; items: unknown[] }[],
) => ({
  ok: true,
  query,
  total: sections.reduce((sum, s) => sum + (s.total ?? s.items.length), 0),
  sections: sections.map(s => ({ ...s, total: s.total ?? s.items.length })),
});

test('the URL names the action, trims the text and keeps the limit within 1..10', () => {
  const url = new URL(cardSearchUrl('  Талнос ', { basePath: '/panel' }), 'https://x.test');
  assert.equal(url.pathname, '/panel/api/panel');
  assert.deepEqual(Object.fromEntries(url.searchParams), {
    view: 'panel',
    action: 'card_search',
    q: 'Талнос',
    limit: '5',
  });
  const limit = (value: number) =>
    new URL(cardSearchUrl('ab', { limit: value }), 'https://x.test').searchParams.get('limit');
  assert.deepEqual([limit(99), limit(0), limit(-3), limit(3), limit(Number.NaN)], ['10', '1', '1', '3', '5']);
});

test('sections come with card links; the Battlegrounds section has no card_type in them', () => {
  const result = parseCardSearch(
    answer('Талнос', [
      {
        card_type: 'constructed',
        label: 'Стандарт/Вольный',
        total: 7,
        items: [item('CORE_EX1_012', 'Маг крови Талнос', 69655, 'https://i.test/a.png')],
      },
      { card_type: '', label: 'Поля сражений', items: [item('BG_1', 'Талнос-страж', null)] },
    ]),
  );
  assert.equal(result.total, 8);
  const [constructed, bg] = result.sections;
  assert.equal(constructed.href, '/?card_type=constructed&q=%D0%A2%D0%B0%D0%BB%D0%BD%D0%BE%D1%81');
  assert.equal(constructed.total, 7);
  assert.deepEqual(constructed.items[0], {
    key: 'CORE_EX1_012',
    name: 'Маг крови Талнос',
    cardId: 'CORE_EX1_012',
    dbf: 69655,
    image: 'https://i.test/a.png',
    href: '/?card_type=constructed&card=CORE_EX1_012',
  });
  assert.equal(bg.items[0].href, '/?card=BG_1');
  assert.equal(bg.items[0].dbf, null);
  assert.ok(!bg.href.includes('card_type'));
});

test('sectionHref drops an empty card_type and the paging', () => {
  assert.equal(sectionHref('', 'Талнос'), '/?q=%D0%A2%D0%B0%D0%BB%D0%BD%D0%BE%D1%81');
  assert.equal(sectionHref('pet', ' ab '), '/?card_type=pet&q=ab');
});

test('an unsuccessful or malformed answer throws; an empty one is a valid "not found"', () => {
  for (const bad of [null, {}, { ok: false, message: 'x' }, { ok: true }, { ok: true, sections: 'x' }])
    assert.throws(() => parseCardSearch(bad));
  assert.deepEqual(parseCardSearch({ ok: true, query: 'zzzz', total: 0, sections: [] }), {
    query: 'zzzz',
    total: 0,
    sections: [],
  });
});

test('rows without a key are dropped, a missing name falls back to the card id', () => {
  const result = parseCardSearch(
    answer('ab', [
      {
        card_type: 'coin',
        label: 'Монетки',
        items: [
          { key: '', name: 'x' },
          { key: 'C1', name: '', card_id: 'C1', dbf: '12' },
        ],
      },
    ]),
  );
  assert.equal(result.sections[0].items.length, 1);
  assert.equal(result.sections[0].items[0].name, 'C1');
  assert.equal(result.sections[0].items[0].dbf, 12);
});

test('singleMatch: one card in all, or one exact match; otherwise null', () => {
  const one = parseCardSearch(
    answer('тал', [{ card_type: 'constructed', label: 'С', items: [item('A', 'Маг крови Талнос')] }]),
  );
  assert.equal(singleMatch(one), '/?card_type=constructed&card=A');
  const exactName = parseCardSearch(
    answer('талнос', [
      { card_type: 'hero', label: 'Г', items: [item('H', 'Талнос')] },
      {
        card_type: 'constructed',
        label: 'С',
        total: 5,
        items: [item('A', 'Маг крови Талнос'), item('B', 'Талнос-2')],
      },
    ]),
  );
  assert.equal(singleMatch(exactName), '/?card_type=hero&card=H');
  const byDbf = parseCardSearch(
    answer('69655', [
      {
        card_type: 'constructed',
        label: 'С',
        total: 2,
        items: [item('A', 'Маг', 69655), item('B', 'Другой', 5)],
      },
    ]),
  );
  assert.equal(singleMatch(byDbf), '/?card_type=constructed&card=A');
  const byId = parseCardSearch(
    answer('be_036', [
      {
        card_type: 'constructed',
        label: 'С',
        total: 2,
        items: [item('BE_036', 'МАТРИАРХ'), item('BE_0360', 'Другой')],
      },
    ]),
  );
  assert.equal(singleMatch(byId), '/?card_type=constructed&card=BE_036');
  const twoExact = parseCardSearch(
    answer('талнос', [
      { card_type: 'hero', label: 'Г', items: [item('H', 'Талнос')] },
      { card_type: '', label: 'Б', items: [item('B', 'талнос')] },
    ]),
  );
  assert.equal(singleMatch(twoExact), null);
  assert.equal(singleMatch(parseCardSearch(answer('zz', []))), null);
  const many = parseCardSearch(
    answer('мур', [
      { card_type: '', label: 'Б', total: 9, items: [item('A', 'Мурлок'), item('B', 'Мурлок-2')] },
    ]),
  );
  assert.equal(singleMatch(many), null);
});

test('announce counts cards and sections in Russian', () => {
  assert.equal(announce(parseCardSearch(answer('zzzz', []))), 'Карта «zzzz» не найдена ни в одном разделе');
  const text = announce(
    parseCardSearch(
      answer('ab', [
        { card_type: '', label: 'Б', total: 21, items: [item('A', 'a')] },
        { card_type: 'pet', label: 'П', total: 2, items: [item('B', 'b')] },
      ]),
    ),
  );
  assert.match(text, /^Найдено: 23 карты в 2 разделах\./);
});

const flush = () => new Promise(resolve => setImmediate(resolve));

test('the searcher waits for a typing pause, asks once and aborts the stale request', async () => {
  const states: CardSearchState[] = [];
  const urls: string[] = [];
  const signals: AbortSignal[] = [];
  const fetcher = (async (url: string, init: RequestInit) => {
    urls.push(url);
    signals.push(init.signal as AbortSignal);
    return new Response(
      JSON.stringify(
        answer(url.includes('q=Тал') ? 'Тал' : 'Талнос', [
          { card_type: '', label: 'Б', items: [item('A', 'a')] },
        ]),
      ),
    );
  }) as unknown as typeof fetch;
  const searcher = createCardSearcher({ onState: s => states.push(s), fetcher, delay: 5, basePath: '' });
  searcher.input('а');
  assert.deepEqual(states, [{ status: 'idle' }]);
  searcher.input('Тал');
  searcher.input('Талн');
  searcher.input('Талнос');
  await new Promise(resolve => setTimeout(resolve, 20));
  await flush();
  assert.equal(urls.length, 1);
  assert.ok(urls[0].includes('q=%D0%A2%D0%B0%D0%BB%D0%BD%D0%BE%D1%81'));
  assert.equal(states.at(-1)?.status, 'ready');
  searcher.cancel();
  assert.equal(signals[0].aborted, true);
});

test('a late answer of an older query is dropped', async () => {
  const states: CardSearchState[] = [];
  const pending: ((response: Response) => void)[] = [];
  const fetcher = ((_: string, init: RequestInit) =>
    new Promise<Response>((resolve, reject) => {
      pending.push(resolve);
      init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    })) as unknown as typeof fetch;
  const searcher = createCardSearcher({ onState: s => states.push(s), fetcher, delay: 1 });
  searcher.input('ab');
  await new Promise(resolve => setTimeout(resolve, 10));
  searcher.input('abc');
  await new Promise(resolve => setTimeout(resolve, 10));
  pending[0](new Response(JSON.stringify(answer('ab', []))));
  pending[1](new Response(JSON.stringify(answer('abc', []))));
  await flush();
  const ready = states.filter(s => s.status === 'ready');
  assert.equal(ready.length, 1);
  assert.equal((ready[0] as { result: { query: string } }).result.query, 'abc');
  assert.ok(!states.some(s => s.status === 'error'));
});

test('a failed request is an error state and retry asks again at once', async () => {
  const states: CardSearchState[] = [];
  let calls = 0;
  const fetcher = (async () => {
    calls++;
    return calls === 1 ? new Response('{}', { status: 502 }) : new Response(JSON.stringify(answer('ab', [])));
  }) as unknown as typeof fetch;
  const searcher = createCardSearcher({ onState: s => states.push(s), fetcher, delay: 1 });
  searcher.input('ab');
  await new Promise(resolve => setTimeout(resolve, 10));
  await flush();
  assert.deepEqual(states.at(-1), { status: 'error', query: 'ab' });
  searcher.retry();
  await flush();
  assert.equal(calls, 2);
  assert.equal(states.at(-1)?.status, 'ready');
});

test('the minimum length counts characters, not UTF-16 units: one emoji is not enough, two are', async () => {
  assert.equal('😀'.length, 2);
  assert.equal(charLength('😀'), 1);
  assert.equal(charLength('Тал'), 3);
  const urls: string[] = [];
  const states: CardSearchState[] = [];
  const fetcher = (async (url: string) => {
    urls.push(url);
    return new Response(JSON.stringify(answer('😀😀', [])));
  }) as unknown as typeof fetch;
  const searcher = createCardSearcher({ onState: s => states.push(s), fetcher, delay: 1, basePath: '' });
  searcher.input('😀');
  searcher.retry();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.deepEqual(states, [{ status: 'idle' }]);
  assert.equal(urls.length, 0);
  searcher.input('😀😀');
  await new Promise(resolve => setTimeout(resolve, 10));
  await flush();
  assert.equal(urls.length, 1);
});

test('the limit is clamped like the server: 1..10, a missing or non-numeric one is 5', () => {
  assert.deepEqual([0, -3, 1, 10, 11, 99, 2.9].map(clampLimit), [1, 1, 1, 10, 10, 10, 2]);
  assert.deepEqual([Number.NaN, Number.POSITIVE_INFINITY].map(clampLimit), [5, 5]);
});
