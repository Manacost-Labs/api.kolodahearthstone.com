import test from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';
import {
  accountingNotice,
  accounting,
  costLabel,
  spendLabel,
  storageLabel,
  defaultState,
  isDefaultState,
  isFiltered,
  rowReason,
  usageLine,
  expiryLabel,
  filterRows,
  groupBySite,
  isAttention,
  readState,
  siteOptions,
  sortRows,
  spanLabel,
  statusOptions,
  shareLabel,
  toOutside,
  toVolume,
  volumeBytes,
  withRest,
  sumKnown,
  toSourceRows,
  writeState,
  type SourceRow,
} from '../lib/sources-view.ts';

const raw = (id: string, over: Record<string, unknown> = {}) => ({
  source_id: id,
  title: 'Источник ' + id,
  site: 'hsguru',
  site_name: 'HSGuru',
  site_url: 'https://www.hsguru.com',
  url: 'https://www.hsguru.com/meta',
  group: 'Мета',
  description: 'Архетипы HSGuru.',
  schedule: 'Каждый час',
  last_success_at: '2026-11-19T10:00:00+00:00',
  next_run_at: '2026-11-19T12:00:00+00:00',
  stale_after_hours: 24,
  status: 'ok',
  status_label: 'Работает',
  tone: 'good',
  requests_30d: 100,
  failed_30d: 0,
  traffic_bytes_30d: 1000,
  cost_usd_30d: 1,
  storage_bytes: 2048,
  last_duration_ms: 500,
  ...over,
});
const rows = (): SourceRow[] =>
  toSourceRows([
    raw('a', { status: 'ok', cost_usd_30d: 1, storage_bytes: 500 }),
    raw('b', {
      status: 'stale',
      status_label: 'Устарело',
      tone: 'warning',
      cost_usd_30d: 5,
      storage_bytes: 100,
      last_success_at: '2026-11-10T10:00:00+00:00',
    }),
    raw('c', {
      status: 'missing',
      status_label: 'Нет данных',
      tone: 'bad',
      site: 'hsreplay',
      site_name: 'HSReplay',
      cost_usd_30d: null,
      storage_bytes: null,
      last_success_at: null,
    }),
    raw('d', {
      status: 'disabled',
      status_label: 'Отключён',
      tone: 'neutral',
      site: 'hsreplay',
      site_name: 'HSReplay',
    }),
    raw('e', {
      status: 'provisional',
      status_label: 'Предварительные данные',
      tone: 'info',
      cost_usd_30d: 3,
    }),
  ]);

test('rows without an id or not an object are skipped, a missing number stays null', () => {
  const result = toSourceRows([raw('a'), { title: 'без id' }, null, 'x', raw('b', { cost_usd_30d: null })]);
  assert.deepEqual(
    result.map(row => row.sourceId),
    ['a', 'b'],
  );
  assert.equal(result[1].costUsd, null);
  assert.equal(result[0].tone, 'good');
});

test('«Требуют внимания» is everything except working and switched off sources', () => {
  assert.deepEqual(rows().map(isAttention), [false, true, true, false, true]);
  const attention = filterRows(rows(), {
    q: '',
    status: 'attention',
    site: '',
    source: '',
    sort: 'attention',
  });
  assert.deepEqual(
    attention.map(row => row.sourceId),
    ['b', 'c', 'e'],
  );
});

test('the address keeps the search, the status, the site and the order; defaults leave no trace', () => {
  const state = readState(
    new URLSearchParams('action=sources&rows_q=мета&rows=attention&site=HSGuru&sort=cost'),
  );
  assert.deepEqual(state, { q: 'мета', status: 'attention', site: 'HSGuru', source: '', sort: 'cost' });
  assert.equal(
    writeState(new URLSearchParams('action=sources&q=old'), state).toString(),
    'action=sources&rows_q=%D0%BC%D0%B5%D1%82%D0%B0&rows=attention&site=HSGuru&sort=cost',
  );
  assert.equal(
    writeState(
      new URLSearchParams('action=sources&rows=attention'),
      readState(new URLSearchParams()),
    ).toString(),
    'action=sources',
  );
  assert.equal(readState(new URLSearchParams('status=stale&sort=bogus')).status, 'stale');
  assert.equal(readState(new URLSearchParams('status=all&sort=bogus')).status, '');
  assert.equal(readState(new URLSearchParams('status=all&sort=bogus')).sort, 'attention');
  assert.equal(readState(new URLSearchParams('q=старое')).q, 'старое');
});

test('search ignores case, a site is found by id or by name, a status filter is exact', () => {
  const all = rows();
  assert.equal(
    filterRows(all, { q: 'ИСТОЧНИК C', status: '', site: '', source: '', sort: 'attention' }).length,
    1,
  );
  assert.equal(
    filterRows(all, { q: '', status: '', site: 'hsreplay', source: '', sort: 'attention' }).length,
    2,
  );
  assert.equal(
    filterRows(all, { q: '', status: '', site: 'HSReplay', source: '', sort: 'attention' }).length,
    2,
  );
  assert.equal(
    filterRows(all, { q: '', status: 'stale', site: 'hsguru', source: '', sort: 'attention' }).length,
    1,
  );
  assert.equal(
    filterRows(all, { q: 'нет такого', status: '', site: '', source: '', sort: 'attention' }).length,
    0,
  );
});

test('the default order puts the worst status first, the other orders put missing numbers last', () => {
  const order = (sort: 'attention' | 'cost' | 'storage' | 'fresh') =>
    sortRows(rows(), sort).map(row => row.sourceId);
  assert.deepEqual(order('attention'), ['c', 'b', 'e', 'a', 'd']);
  assert.deepEqual(order('cost'), ['b', 'e', 'a', 'd', 'c']);
  assert.deepEqual(order('storage'), ['d', 'e', 'a', 'b', 'c']);
  assert.deepEqual(order('fresh'), ['c', 'b', 'a', 'd', 'e']);
});

test('groups follow the first row of each site and add up only what is known', () => {
  const groups = groupBySite(sortRows(rows(), 'attention'));
  assert.deepEqual(
    groups.map(group => [group.name, group.rows.length, group.attention, group.costUsd, group.storageBytes]),
    [
      ['HSReplay', 2, 1, 1, 2048],
      ['HSGuru', 3, 2, 9, 2648],
    ],
  );
  assert.equal(sumKnown([null, null]), null);
  assert.equal(sumKnown([null, 2, 3]), 5);
});

test('filter lists come from the data: sites by name, statuses worst first with the module’s own words', () => {
  assert.deepEqual(siteOptions(rows()), [
    { value: 'hsguru', label: 'HSGuru' },
    { value: 'hsreplay', label: 'HSReplay' },
  ]);
  assert.deepEqual(
    statusOptions(rows()).map(option => option.label),
    ['Нет данных', 'Устарело', 'Предварительные данные', 'Работает', 'Отключён'],
  );
});

test('freshness reads as time left or time overdue; spans are in words', () => {
  const now = Date.parse('2026-11-19T11:00:00+00:00');
  const [a, b] = rows();
  assert.equal(expiryLabel(a, now), 'Устареет через 23 часа');
  assert.equal(expiryLabel(b, now), 'Срок свежести истёк 8 дней назад');
  assert.equal(expiryLabel({ ...a, staleAfterHours: null }, now), null);
  assert.equal(expiryLabel({ ...a, lastSuccessAt: null }, now), null);
  assert.equal(spanLabel(30 * 60000), '30 минут');
  assert.equal(spanLabel(5 * 3600000), '5 часов');
  assert.equal(spanLabel(72 * 3600000), '3 дня');
});

test('toOutside: collectors outside the registry, by name, with the share of the total spend', () => {
  const outside = toOutside({
    requests: 940,
    failed: 20,
    traffic_bytes: 3000,
    cost_usd: 80,
    items: [
      {
        label: 'HSReplay: составы Полей сражений',
        sources: 1,
        requests: 400,
        failed: 10,
        traffic_bytes: 1000,
        cost_usd: 60,
        share: 0.744,
      },
      {
        label: 'Прочие сборщики',
        sources: 3,
        requests: 240,
        failed: 5,
        traffic_bytes: 500,
        cost_usd: 5,
        share: 0.062,
      },
      { label: '', sources: 1, requests: 1, cost_usd: 1 },
      'junk',
    ],
  });
  assert.equal(outside?.costUsd, 80);
  assert.deepEqual(
    outside?.items.map(item => [item.label, item.costUsd, item.share]),
    [
      ['HSReplay: составы Полей сражений', 60, 0.744],
      ['Прочие сборщики', 5, 0.062],
    ],
  );
  assert.equal(outside?.items[1].sources, 3);
  assert.equal(toOutside(null), null);
  assert.equal(toOutside({ items: 'x' })?.items.length, 0);
});

test('shareLabel: a share of the total in words, never 0 % for a small non-zero part', () => {
  assert.equal(shareLabel(0.744), '74,4 %');
  assert.equal(shareLabel(0.0004), 'меньше 0,1 %');
  assert.equal(shareLabel(0), '0 %');
  assert.equal(shareLabel(null), '—');
});

test('toVolume: parts with items, an unmeasured part is named, the total is a number only when complete', () => {
  const volume = toVolume({
    total_bytes: 300,
    complete: true,
    missing: [],
    parts: [
      {
        key: 'media',
        label: 'Картинки и арты',
        bytes: 200,
        measured_at: '2026-12-09T10:00:00+00:00',
        items: [
          { label: 'Арты карт', bytes: 150 },
          { label: 'Золотые карты', bytes: 50 },
        ],
      },
      { key: 'data', label: 'Данные API', bytes: 100, items: [{ label: 'Данные источников', bytes: 100 }] },
      { label: 'Сломанная часть' },
    ],
  });
  assert.equal(volume?.totalBytes, 300);
  assert.deepEqual(
    volume?.parts.map(part => [part.key, part.bytes, part.items.length]),
    [
      ['media', 200, 2],
      ['data', 100, 1],
    ],
  );
  const partial = toVolume({ total_bytes: null, complete: false, missing: ['База каталога'], parts: [] });
  assert.equal(partial?.totalBytes, null);
  assert.deepEqual(partial?.missing, ['База каталога']);
  assert.equal(toVolume(undefined), null);
});

test('withRest: the biggest items and one line for the rest keep the sum', () => {
  const items = [5, 9, 1, 7, 3].map(bytes => ({ label: 'п' + bytes, bytes }));
  assert.deepEqual(withRest(items, 3), [
    { label: 'п9', bytes: 9 },
    { label: 'п7', bytes: 7 },
    { label: 'п5', bytes: 5 },
    { label: 'Ещё 2', bytes: 4 },
  ]);
  assert.equal(withRest(items.slice(0, 2), 3).length, 2);
});

test('withRest: property — the sum never changes and at most limit + 1 lines are shown', () => {
  fc.assert(
    fc.property(
      fc.array(fc.integer({ min: 0, max: 1_000_000 }), { maxLength: 30 }),
      fc.integer({ min: 1, max: 8 }),
      (sizes, limit) => {
        const shown = withRest(
          sizes.map((bytes, index) => ({ label: 'п' + index, bytes })),
          limit,
        );
        assert.equal(
          shown.reduce((sum, item) => sum + item.bytes, 0),
          sizes.reduce((sum, bytes) => sum + bytes, 0),
        );
        assert.ok(shown.length <= limit + 1);
      },
    ),
  );
});

test('volumeBytes: one decimal from a kilobyte, like the KPI cards', () => {
  assert.equal(volumeBytes(512), '512 Б');
  assert.equal(volumeBytes(5120), '5,0 КБ');
  assert.equal(volumeBytes(6 * 1024 ** 3), '6,0 ГБ');
  assert.equal(volumeBytes(915_636_224), '873,2 МБ');
});

test('`source=<id>` is an exact filter: one row, whatever the search would match; it is in the address and resets', () => {
  const all = [
    raw('a', { title: 'Составы Полей сражений HSReplay' }),
    raw('b', { title: 'Составы Полей сражений HSReplay, топ' }),
    raw('c'),
  ];
  const rows = toSourceRows(all);
  const state = readState(new URLSearchParams('action=sources&source=a&rows_q=Составы'));
  assert.equal(state.source, 'a');
  assert.deepEqual(
    filterRows(rows, { ...state, q: '' }).map(row => row.sourceId),
    ['a'],
  );
  assert.deepEqual(filterRows(rows, { ...state, source: 'zzz' }), []);
  assert.equal(isFiltered(state), true);
  assert.equal(isFiltered({ ...defaultState, status: '', source: 'a' }), true);
  assert.equal(
    writeState(new URLSearchParams('action=sources'), {
      ...defaultState,
      status: '',
      source: 'a',
    }).toString(),
    'action=sources&source=a',
  );
  assert.equal(
    writeState(new URLSearchParams('action=sources&source=a'), defaultState).toString(),
    'action=sources',
  );
});

test('a fresh visit starts with «Требуют внимания»; «все» is explicit and lives in the address', () => {
  const fresh = readState(new URLSearchParams('action=sources'));
  assert.equal(fresh.status, 'attention');
  assert.equal(isDefaultState(fresh), true);
  assert.equal(writeState(new URLSearchParams('action=sources'), fresh).toString(), 'action=sources');
  // «Показать все»: the address says so, and reads back as «все».
  const everything = { ...fresh, status: '' };
  const address = writeState(new URLSearchParams('action=sources'), everything);
  assert.equal(address.toString(), 'action=sources&rows=all');
  assert.equal(readState(address).status, '');
  assert.equal(isDefaultState(readState(address)), false);
  // The older addresses keep their meaning.
  assert.equal(readState(new URLSearchParams('action=sources&rows=attention')).status, 'attention');
  assert.equal(readState(new URLSearchParams('action=sources&status=stale')).status, 'stale');
  assert.equal(readState(new URLSearchParams('action=sources&status=all')).status, '');
});

test('a link to something specific (a source, a text, a site) lists all statuses, not only the problems', () => {
  for (const query of ['source=a', 'rows_q=мета', 'q=мета', 'site=hsguru'])
    assert.equal(readState(new URLSearchParams('action=sources&' + query)).status, '', query);
  // A search typed on the default view keeps «Требуют внимания» and says so in the address.
  const typed = { ...defaultState, q: 'мета' };
  assert.equal(
    writeState(new URLSearchParams('action=sources'), typed).toString(),
    'action=sources&rows_q=%D0%BC%D0%B5%D1%82%D0%B0&rows=attention',
  );
  assert.equal(readState(writeState(new URLSearchParams('action=sources'), typed)).status, 'attention');
});

test('«Требуют внимания» is the module’s own count: the same rows as the KPI', () => {
  const list = rows();
  const shown = filterRows(list, defaultState);
  assert.equal(shown.length, list.filter(isAttention).length);
  assert.ok(shown.every(row => row.status !== 'ok' && row.status !== 'disabled'));
});

test('a group line describes the whole site while the rows are the visible ones', () => {
  const list = rows();
  const visible = filterRows(list, defaultState);
  const [first] = groupBySite(sortRows(visible, 'attention'), list);
  const site = list.filter(row => row.site === 'hsreplay');
  assert.equal(first.total, site.length);
  assert.equal(first.attention, site.filter(isAttention).length);
  assert.ok(first.rows.length <= first.total);
  // The oldest success of the site, and sources that never succeeded are counted apart.
  const all = toSourceRows([
    raw('x', { status: 'stale', last_success_at: '2026-11-01T10:00:00+00:00' }),
    raw('y', { status: 'ok', last_success_at: '2026-11-18T10:00:00+00:00' }),
    raw('z', { status: 'missing', last_success_at: null }),
  ]);
  const [group] = groupBySite(all.filter(isAttention), all);
  assert.equal(group.oldestSuccessAt, '2026-11-01T10:00:00+00:00');
  assert.equal(group.neverSucceeded, 1);
  assert.equal(group.total, 3);
  assert.equal(group.rows.length, 2);
});

test('the reason of a row is the Overview’s sentence; a working row has none', () => {
  const now = Date.parse('2026-11-19T10:00:00+00:00');
  const [ok, stale] = toSourceRows([
    raw('a', { status: 'ok' }),
    raw('b', {
      status: 'stale',
      last_success_at: '2026-11-10T10:00:00+00:00',
      stale_after_hours: 30,
    }),
  ]);
  assert.equal(rowReason(ok, now), null);
  assert.equal(rowReason(stale, now), 'не обновлялось 9 дн. · норма — раз в 30 ч');
});

test('unknown cost and volume are never drawn as zeros', () => {
  const unknown = toSourceRows([
    raw('a', {
      requests_30d: null,
      failed_30d: null,
      traffic_bytes_30d: null,
      cost_usd_30d: null,
      storage_bytes: null,
    }),
  ]);
  assert.deepEqual(accounting(unknown), { cost: false, storage: false });
  assert.equal(usageLine(unknown[0]), '');
  const counted = toSourceRows([raw('a'), raw('b', { storage_bytes: null })]);
  assert.deepEqual(accounting(counted), { cost: true, storage: true });
  // A source that really did nothing says so in words instead of «0 запросов · 0 Б».
  const idle = toSourceRows([raw('a', { requests_30d: 0, traffic_bytes_30d: 0, cost_usd_30d: 0 })]);
  assert.equal(costLabel(idle[0]), 'нет запросов');
  assert.equal(usageLine(idle[0]), '');
  assert.equal(costLabel(unknown[0]), 'нет данных');
  assert.equal(costLabel(counted[0]), '$1.00');
  // Requests that cost nothing (failed ones) are «без расхода», not `$0.00`.
  assert.equal(costLabel(toSourceRows([raw('a', { requests_30d: 49, cost_usd_30d: 0 })])[0]), 'без расхода');
  assert.equal(spendLabel(null), 'нет данных');
  assert.equal(spendLabel(0), 'без расхода');
  assert.equal(storageLabel(0), '—');
  assert.equal(storageLabel(null), '—');
  assert.equal(storageLabel(2048), '2 КБ');
  assert.equal(usageLine(counted[0]), '100 запросов');
});

test('one banner for all the missing accounting, in Russian, with one thing to do', () => {
  const token = 'Служебный токен панели не настроен.';
  const notice = accountingNotice(
    [
      'Данные о расходе провайдеров недоступны: ' + token,
      'Данные об объёме хранения недоступны: ' + token,
      'Данные о длительности последних прогонов недоступны: ' + token,
    ],
    ['Картинки и арты', 'База каталога', 'Данные API'],
  );
  assert.equal(notice?.what, 'Расходы и объём пока не считаются');
  assert.equal(notice?.reason, 'учёт расходов не включён на сервере');
  assert.doesNotMatch(`${notice?.reason} ${notice?.todo}`, /токен/i);
  // Another reason is not repeated three times and an English message is not shown to the owner.
  const other = accountingNotice(
    [
      'Данные о расходе провайдеров недоступны: cURL error 7',
      'Данные об объёме хранения недоступны: cURL error 7',
    ],
    [],
  );
  assert.equal(other?.reason, 'учёт расходов сейчас недоступен');
  assert.equal(accountingNotice([], []), null);
  // Only the volume is missing: still one note, no cost claim.
  assert.match(accountingNotice([], ['База каталога'])?.reason ?? '', /база каталога/);
});
