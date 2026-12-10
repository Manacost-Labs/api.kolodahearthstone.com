import test from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';
import {
  cellKind,
  columnLabel,
  extraLabel,
  classLabel,
  countLabel,
  fieldLabel,
  formatAge,
  formatAgeParts,
  formatDateTime,
  formatLocalDateTime,
  formatNumber,
  formatPercent,
  formatRelative,
  formatSchedule,
  formatValue,
  knownOptionValues,
  normalizeShares,
  inferKind,
  optionLabel,
  paramLabel,
  rowMatches,
  windowLabel,
  parseDate,
  slugLabel,
  statusMeta,
  toneOf,
  tribeLabels,
  yesNo,
} from '../lib/format.ts';

const now = Date.parse('2026-10-08T12:00:00Z');

test('dates accept ISO, MariaDB UTC and Unix seconds', () => {
  assert.equal(parseDate('2026-10-02 12:00:00')?.toISOString(), '2026-10-02T12:00:00.000Z');
  assert.equal(parseDate('2026-10-02T12:00:00Z')?.toISOString(), '2026-10-02T12:00:00.000Z');
  assert.equal(parseDate(1790000000)?.getUTCFullYear(), 2026);
  for (const broken of ['', 'вчера', null, undefined, {}]) assert.equal(parseDate(broken), null);
  assert.match(formatDateTime('2026-10-02T12:05:00Z'), /^02 окт\.? 2026 г\., 12:05 UTC$/u);
  assert.equal(formatDateTime('not a date'), '—');
});

test('relative times read naturally in Russian', () => {
  assert.equal(formatRelative('2026-10-08T11:59:40Z', now), 'только что');
  assert.equal(formatRelative('2026-10-08T11:55:00Z', now), '5 минут назад');
  assert.equal(formatRelative('2026-10-08T12:42:00Z', now), 'через 42 минуты');
  assert.equal(formatRelative('2026-10-08T09:00:00Z', now), '3 часа назад');
  assert.equal(formatRelative('2026-10-07T12:00:00Z', now), 'вчера');
  assert.match(formatRelative('2026-08-01T12:00:00Z', now), /^01 авг\.? 2026 г\.$/u);
});

test('a scheduled moment in the past reads as overdue, not as history', () => {
  assert.deepEqual(formatSchedule('2026-10-08T12:42:00Z', now), { label: 'через 42 минуты', overdue: false });
  assert.deepEqual(formatSchedule('2026-10-08T11:58:00Z', now), { label: 'сейчас', overdue: false });
  assert.deepEqual(formatSchedule('2026-10-08T11:20:00Z', now), {
    label: 'просрочен на 40 минут',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-10-08T09:00:00Z', now), {
    label: 'просрочен на 3 часа',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-09-14T12:00:00Z', now), {
    label: 'просрочен на 24 дня',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-10-07T11:00:00Z', now), {
    label: 'просрочен на 25 часов',
    overdue: true,
  });
  assert.deepEqual(formatSchedule(null, now), { label: '—', overdue: false });
});

test('overdue wording switches units at fixed boundaries', () => {
  assert.deepEqual(formatSchedule('2026-10-08T11:55:01Z', now), { label: 'сейчас', overdue: false });
  assert.deepEqual(formatSchedule('2026-10-08T11:55:00Z', now), {
    label: 'просрочен на 5 минут',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-10-08T10:31:00Z', now), {
    label: 'просрочен на 89 минут',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-10-08T10:30:00Z', now), {
    label: 'просрочен на 2 часа',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-10-07T01:00:00Z', now), {
    label: 'просрочен на 35 часов',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-10-07T00:00:00Z', now), {
    label: 'просрочен на 2 дня',
    overdue: true,
  });
  assert.deepEqual(formatSchedule('2026-10-08T12:00:00Z', now), { label: 'только что', overdue: false });
});

// Invariants over any moment: a future plan is never "overdue", a plan more than five minutes late always is.
const minute = 60_000;
const year = 365 * 24 * 60 * minute;
const overdueLabel = /^просрочен на \d[\d\s]* (минуту|минуты|минут|час|часа|часов|день|дня|дней)$/u;
test('a future plan never reads as overdue', () => {
  fc.assert(
    fc.property(fc.integer({ min: 1, max: 3 * year }), ahead => {
      const result = formatSchedule(new Date(now + ahead), now);
      assert.equal(result.overdue, false);
      assert.doesNotMatch(result.label, /просрочен|назад/u);
    }),
  );
});
test('a plan less than five minutes late reads as now', () => {
  fc.assert(
    fc.property(fc.integer({ min: 1, max: 5 * minute - 1 }), late => {
      assert.deepEqual(formatSchedule(new Date(now - late), now), { label: 'сейчас', overdue: false });
    }),
  );
});
test('a plan five minutes or more late is always overdue, never history', () => {
  fc.assert(
    fc.property(fc.integer({ min: 5 * minute, max: 3 * year }), late => {
      const result = formatSchedule(new Date(now - late), now);
      assert.equal(result.overdue, true);
      assert.match(result.label, overdueLabel);
    }),
  );
});

test('numbers, percents and counts use Russian grouping', () => {
  assert.match(formatNumber(1234.567), /^1\s234,57$/u);
  assert.equal(formatNumber('0'), '0');
  assert.equal(formatNumber(null), '—');
  assert.equal(formatPercent(52.3), '52,3\u00a0%');
  assert.equal(formatPercent('12%'), '12,0\u00a0%');
  assert.equal(countLabel(21, { one: 'источник', few: 'источника', many: 'источников' }), '21 источник');
  assert.equal(yesNo(1), 'Да');
  assert.equal(yesNo('0'), 'Нет');
});

test('statuses get Russian labels and a tone, unknown ones keep their wording', () => {
  assert.deepEqual(statusMeta('ok'), { label: 'В норме', tone: 'good' });
  assert.deepEqual(statusMeta('CACHED'), { label: 'Из кэша', tone: 'warning' });
  assert.deepEqual(statusMeta('error'), { label: 'Ошибка', tone: 'bad' });
  assert.deepEqual(statusMeta('running'), { label: 'Выполняется', tone: 'info' });
  assert.deepEqual(statusMeta('upstream_failed_hard'), { label: 'upstream_failed_hard', tone: 'bad' });
  assert.deepEqual(statusMeta(''), { label: '—', tone: 'neutral' });
  assert.equal(toneOf('danger'), 'bad');
  assert.equal(toneOf('whatever'), 'neutral');
});

test('slugs and field names become readable labels', () => {
  assert.equal(slugLabel(tribeLabels, 'murloc'), 'Мурлок');
  assert.equal(slugLabel(tribeLabels, 'MECHANICAL'), 'Механизм');
  assert.equal(slugLabel(tribeLabels, 'unknown_tribe'), 'unknown_tribe');
  assert.equal(fieldLabel('tavern_tier'), 'Уровень таверны');
  assert.equal(fieldLabel('hero_power_text'), 'Hero power text');
});

test('field kinds follow the PHP panel heuristics and keep identifiers verbatim', () => {
  const kinds = Object.fromEntries(
    (
      [
        ['card_type', 'minion'],
        ['creature_type', 'murloc'],
        ['state', 'ok'],
        ['in_pool', 1],
        ['art_image', '/uploads/a.jpg'],
        ['source_url', 'https://example.test'],
        ['updated_at', '2026-10-02T12:00:00Z'],
        ['winrate', 51.2],
        ['dbf', 69000],
        ['card_id', 'BG_1'],
        ['health', 3],
        ['id', 7],
      ] as const
    ).map(([key, value]) => [key, inferKind(key, value)]),
  );
  assert.deepEqual(kinds, {
    card_type: 'card_type',
    creature_type: 'creature_type',
    state: 'status',
    in_pool: 'boolean',
    art_image: 'image',
    source_url: 'link',
    updated_at: 'date',
    winrate: 'percent',
    dbf: 'code',
    card_id: 'code',
    health: 'number',
    id: 'text',
  });
  assert.equal(formatValue('code', 69000), '69000');
  assert.equal(formatValue('card_type', 'minion'), 'Существо');
  assert.equal(formatValue('boolean', 0), 'Нет');
});

test('statistics filters use the PHP panel wording', () => {
  assert.equal(paramLabel('card_period'), 'Период карт');
  assert.equal(paramLabel('unknown_param'), 'Unknown param');
  assert.equal(optionLabel('card_period', '7d'), '7 дней');
  assert.equal(optionLabel('rating', '50'), 'Лучшие 50 %');
  assert.equal(optionLabel('rank', 'not_listed'), 'not_listed');
});

test('reliability windows read as durations', () => {
  assert.equal(windowLabel('24h'), '24 часа');
  assert.equal(windowLabel('7d'), '7 дней');
  assert.equal(windowLabel('1d'), '1 день');
  assert.equal(windowLabel('custom'), 'custom');
});

test('classes read in Russian from Blizzard slugs and HearthstoneJSON codes', () => {
  assert.equal(classLabel('demon-hunter'), 'Охотник на демонов');
  assert.equal(classLabel('DEMONHUNTER'), 'Охотник на демонов');
  assert.equal(classLabel('mage'), 'Маг');
  assert.equal(classLabel('unknown'), 'unknown');
});

test('table rows: attention follows status tones and search folds case and ё', async () => {
  const { cellTone, rowMatches, rowNeedsAttention } = await import('../lib/format.ts');
  const columns = [
    { key: 'source', type: 'code' },
    { key: 'description', type: 'text' },
    { key: 'age', type: 'status' },
  ];
  const stale = { source: 'vs_radars', description: 'Радары колод', age: 'Устарело', age_tone: 'warning' };
  const fresh = { source: 'hsguru', description: 'Мета', age: 'Актуально · 3 ч назад', age_tone: 'neutral' };
  assert.equal(cellTone(stale, 'age'), 'warning');
  assert.equal(cellTone({ state: 'failed' }, 'state'), 'bad');
  assert.equal(rowNeedsAttention(stale, columns), true);
  assert.equal(rowNeedsAttention(fresh, columns), false);
  // Without a declared type the column name decides whether it is a status.
  assert.equal(rowNeedsAttention({ state: 'error' }, [{ key: 'state' }]), true);
  assert.equal(rowMatches(stale, columns, '  РАДАРЫ '), true);
  assert.equal(rowMatches({ description: 'Ёлка' }, columns, 'елка'), true);
  assert.equal(rowMatches(fresh, columns, 'radars'), false);
  assert.equal(rowMatches(fresh, columns, ''), true);
});

// One reading of a share: comma, U+00A0 before the sign, one decimal (two between 0 and 1 %).
const percentShape = /^[-\u2212]?\d{1,3}(\u00a0\d{3})*,\d{1,2}\u00a0%$/u;

test('every percent, as a number or as text, reads in one shape', () => {
  const numbers = fc.double({ min: -100000, max: 100000, noNaN: true });
  fc.assert(
    fc.property(numbers, value => {
      assert.match(formatPercent(value), percentShape);
      assert.match(formatPercent(String(value)), percentShape);
      assert.match(formatPercent(`${value}%`), percentShape);
      assert.match(formatPercent(`${value} %`), percentShape);
    }),
  );
  // The same share in any spelling gives the same text.
  fc.assert(
    fc.property(fc.integer({ min: 0, max: 100000 }), tenths => {
      const value = tenths / 10;
      const text = formatPercent(value);
      assert.equal(formatPercent(`${value}%`), text);
      assert.equal(formatPercent(String(value).replace('.', ',') + ' %'), text);
    }),
  );
});

test('percent decimals: one, two only for a value between 0 and 1 %, never 0,0 for a non-zero share', () => {
  fc.assert(
    fc.property(fc.double({ min: 1, max: 100000, noNaN: true }), value => {
      assert.match(formatPercent(value), /,\d\u00a0%$/u);
    }),
  );
  fc.assert(
    fc.property(fc.double({ min: 0.005, max: 0.994, noNaN: true }), value => {
      assert.match(formatPercent(value), /,\d\d\u00a0%$/u);
      assert.notEqual(formatPercent(value), '0,00\u00a0%');
    }),
  );
  assert.equal(formatPercent('7.98%'), '8,0\u00a0%');
  assert.equal(formatPercent(58.5), '58,5\u00a0%');
  assert.equal(formatPercent('57.70%'), '57,7\u00a0%');
  assert.equal(formatPercent(0.45), '0,45\u00a0%');
  assert.equal(formatPercent(0), '0,0\u00a0%');
  assert.equal(formatPercent(0.001), '0,0\u00a0%');
  assert.equal(formatPercent(null), '—');
  assert.equal(formatPercent('n/a'), '—');
  assert.equal(formatPercent(Number.NaN), '—');
});

test('filter values read in Russian, never as slugs', () => {
  assert.equal(optionLabel('period', 'past_day'), '24 часа');
  assert.equal(optionLabel('period', 'past_week'), '7 дней');
  assert.equal(optionLabel('period', 'patch_37.0.2'), 'Патч 37.0.2');
  assert.equal(optionLabel('period', 'black_empire'), 'Чёрная империя');
  assert.equal(optionLabel('period', 'black_empire_ban'), 'Баны');
  assert.equal(optionLabel('rank', 'legend'), 'Легенда');
  assert.equal(optionLabel('rank', 'diamond_4to1'), 'Алмаз 4–1');
  assert.equal(optionLabel('rank', 'top_legend'), 'Топ легенды');
  assert.equal(optionLabel('format', 'standard'), 'Стандарт');
  assert.equal(optionLabel('format', 'STANDARD'), 'Стандарт');
  assert.equal(optionLabel('game_type', 'RANKED_STANDARD'), 'Рейтинговый стандарт');
  assert.equal(optionLabel('rank_range', 'DIAMOND_FOUR_THROUGH_DIAMOND_ONE'), 'Алмаз 4–1');
  assert.equal(optionLabel('min_games', '1000'), '1\u00a0000');
  assert.equal(optionLabel('mode', 'duos'), 'Дуо');
  // Paging is the panel's own affair: it has no wording of limit and offset.
  assert.equal(paramLabel('limit'), 'Limit');
});

test('shares inside text and the finite filter sets read in the common way', () => {
  assert.equal(normalizeShares('98,19%'), '98,2\u00a0%');
  assert.equal(normalizeShares('цель 99% и 7.98 %'), 'цель 99,0\u00a0% и 8,0\u00a0%');
  assert.equal(normalizeShares('Попыток: 1 234'), 'Попыток: 1 234');
  const classes = knownOptionValues('class_name');
  assert.equal(classes[0], '');
  assert.ok(
    classes.includes('DEMONHUNTER') && classes.includes('DEATHKNIGHT') && !classes.includes('NEUTRAL'),
  );
  assert.deepEqual(knownOptionValues('format_name'), ['', 'standard', 'wild']);
  assert.equal(optionLabel('class_name', 'DEMONHUNTER'), 'Охотник на демонов');
  assert.equal(optionLabel('class_name', ''), 'Все');
  assert.equal(optionLabel('format_name', 'wild'), 'Вольный');
});

test('formatTwoDecimals: two decimals with a comma, a dash for a missing value', async () => {
  const { formatTwoDecimals } = await import('../lib/format.ts');
  assert.equal(formatTwoDecimals(3.98), '3,98');
  assert.equal(formatTwoDecimals(4), '4,00');
  assert.equal(formatTwoDecimals('4.1'), '4,10');
  assert.equal(formatTwoDecimals(null), '—');
});

test('the class column is named whatever the backend calls it (#223)', () => {
  for (const key of ['cardClass', 'card_class', 'player_class', 'class', 'class_name'])
    assert.equal(inferKind(key), 'class', key);
  assert.equal(inferKind('class_slug'), 'text');
});

test('a declared kind stays, except text on a class column (#223)', () => {
  assert.equal(cellKind('text', 'cardClass'), 'class');
  assert.equal(cellKind('text', 'name'), 'text');
  assert.equal(cellKind('code', 'class'), 'code');
  assert.equal(cellKind(undefined, 'cardClass'), 'class');
});

test('every spelling of a class reads in Russian, as do rarity and card type (#223)', () => {
  for (const [raw, label] of [
    ['NEUTRAL', 'Нейтральная'],
    ['DRUID', 'Друид'],
    ['DEMONHUNTER', 'Охотник на демонов'],
    ['DEATHKNIGHT', 'Рыцарь смерти'],
    ['Death Knight', 'Рыцарь смерти'],
    ['demon-hunter', 'Охотник на демонов'],
  ])
    assert.equal(formatValue('class', raw), label, raw);
  assert.equal(formatValue('rarity', 'LEGENDARY'), 'Легендарная');
  assert.equal(formatValue('card_type', 'MINION'), 'Существо');
});

test('the table search finds a class by the name the reader sees (#223)', () => {
  const columns = [{ key: 'name' }, { key: 'cardClass', type: 'text' }];
  assert.equal(rowMatches({ name: 'Карта', cardClass: 'DRUID' }, columns, 'друид'), true);
  assert.equal(rowMatches({ name: 'Карта', cardClass: 'DRUID' }, columns, 'маг'), false);
});

test('column headers and extra blocks are Russian (#225, #226)', () => {
  assert.equal(columnLabel('card_id', 'card_id'), 'ID карты');
  assert.equal(columnLabel('card_id', 'Card ID'), 'ID карты');
  assert.equal(columnLabel('dbfId', 'dbfId'), 'Код DBF');
  assert.equal(columnLabel('dbf_id', 'dbfId'), 'Код DBF');
  assert.equal(columnLabel('name', 'Карта'), 'Карта');
  assert.equal(columnLabel('weird_key', 'weird_key'), 'weird_key');
  assert.equal(extraLabel('warnings'), 'Предупреждения');
  assert.equal(extraLabel('some_new_key'), 'Дополнительные данные');
});

test('age reads as «2 ч назад» and keeps the clock only when a zone is known', () => {
  assert.equal(formatAge('2026-10-08T11:59:30Z', now), 'только что');
  assert.equal(formatAge('2026-10-08T11:55:00Z', now), '5 мин назад');
  assert.equal(formatAge('2026-10-08T10:00:00Z', now), '2 ч назад');
  assert.equal(formatAge('2026-10-07T10:00:00Z', now, 'Europe/Moscow'), 'вчера, 13:00');
  assert.equal(formatAge('2026-10-07T10:00:00Z', now), '1 дн. назад');
  assert.equal(formatAge('2026-10-04T12:00:00Z', now), '4 дн. назад');
  assert.equal(formatAge('2026-08-08T12:00:00Z', now), '2 мес. назад');
  assert.equal(formatAge('2026-10-08T15:00:00Z', now), 'через 3 ч');
  assert.equal(formatAge('broken', now), '—');
});

test('local time follows the given zone, without «мск» or UTC, and shows the year only when it is not current', () => {
  const moment = '2026-12-09T11:00:00Z';
  const december = Date.parse('2026-12-10T08:00:00Z');
  assert.equal(formatLocalDateTime(moment, 'Asia/Vladivostok', december), '09 дек., 21:00');
  assert.equal(formatLocalDateTime(moment, 'Europe/Moscow', december), '09 дек., 14:00');
  assert.equal(formatLocalDateTime(moment, 'UTC', december), '09 дек., 11:00');
  assert.match(
    formatLocalDateTime(moment, 'Europe/Moscow', Date.parse('2027-01-05T00:00:00Z')),
    /^09 дек\.? 2026 г?\.?,? ?14:00$/u,
  );
  assert.doesNotMatch(formatLocalDateTime(moment, 'Europe/Moscow', december), /мск|UTC/iu);
  assert.equal(formatLocalDateTime('broken', 'UTC'), '—');
});

test('«вчера» and «завтра» follow the calendar day of the zone, not a 24–48 h window', () => {
  const moscow = 'Europe/Moscow';
  const afternoon = Date.parse('2026-12-10T11:00:00Z'); // 10 Dec 14:00 MSK
  assert.equal(formatAge('2026-12-09T05:00:00Z', afternoon, moscow), 'вчера, 08:00');
  assert.equal(formatAge('2026-12-08T17:00:00Z', afternoon, moscow), '2 дн. назад'); // 8 Dec 20:00, 42 h
  // 10 Dec 01:00 MSK against 8 Dec 23:00 MSK: 26 h, but two calendar days
  const night = Date.parse('2026-12-09T22:00:00Z');
  assert.equal(formatAge('2026-12-08T20:00:00Z', night, moscow), '2 дн. назад');
  assert.equal(formatAge('2026-12-09T20:00:00Z', night, moscow), '2 ч назад');
  assert.equal(formatAge('2026-12-08T21:00:00Z', night, moscow), 'вчера, 00:00'); // 9 Dec 00:00 MSK, 25 h
  // the same instants in Vladivostok (+10) fall on other days
  assert.equal(formatAge('2026-12-08T20:00:00Z', night, 'Asia/Vladivostok'), 'вчера, 06:00'); // 9 Dec 06:00 vs now 10 Dec 08:00
  assert.equal(formatAge('2026-12-09T05:00:00Z', night, 'Asia/Vladivostok'), '17 ч назад');
  // future: tomorrow only by the calendar
  assert.equal(formatAge('2026-12-11T12:00:00Z', afternoon, moscow), 'завтра, 15:00');
  assert.equal(formatAge('2026-12-12T20:00:00Z', afternoon, moscow), 'через 2 дн.'); // 12 Dec 23:00 MSK, two calendar days ahead
  // without a zone nothing calendar is claimed
  assert.equal(formatAge('2026-12-09T05:00:00Z', afternoon), '1 дн. назад');
});

test('age units are rounded down: no «60 мин», «24 ч» or «12 мес.» at the edges', () => {
  const at = (seconds: number) => new Date(now - seconds * 1000).toISOString();
  assert.equal(formatAge(at(59 * 60 + 30), now), '59 мин назад');
  assert.equal(formatAge(at(3600), now), '1 ч назад');
  assert.equal(formatAge(at(23 * 3600 + 30 * 60), now), '23 ч назад');
  assert.equal(formatAge(at(86400), now), '1 дн. назад');
  assert.equal(formatAge(at(29 * 86400 + 3600), now), '29 дн. назад');
  assert.equal(formatAge(at(30 * 86400), now), '1 мес. назад');
  assert.equal(formatAge(at(359 * 86400), now), '11 мес. назад');
  assert.equal(formatAge(at(364 * 86400), now), '1 г. назад');
  assert.equal(formatAge(at(365 * 86400), now), '1 г. назад');
});

test('a date-time without a zone is UTC whatever the zone of the machine', () => {
  const naive = '2026-11-03T21:30:16';
  const later = Date.parse('2026-11-20T00:00:00Z');
  const saved = process.env.TZ;
  try {
    for (const machine of ['Asia/Vladivostok', 'Europe/Moscow', 'America/New_York']) {
      process.env.TZ = machine; // Node re-reads the zone on the fly: a local-time parse would shift the result
      assert.equal(parseDate(naive)?.toISOString(), '2026-11-03T21:30:16.000Z', machine);
      assert.equal(parseDate('2026-11-03T21:30:16.250')?.toISOString(), '2026-11-03T21:30:16.250Z', machine);
      assert.equal(parseDate('2026-11-03 21:30:16')?.toISOString(), '2026-11-03T21:30:16.000Z', machine);
      assert.equal(
        parseDate('2026-11-03T21:30:16+03:00')?.toISOString(),
        '2026-11-03T18:30:16.000Z',
        machine,
      );
    }
  } finally {
    if (saved === undefined) delete process.env.TZ;
    else process.env.TZ = saved;
  }
  assert.equal(formatLocalDateTime(naive, 'Asia/Vladivostok', later), '04 нояб., 07:30');
  assert.equal(formatLocalDateTime(naive, 'Europe/Moscow', later), '04 нояб., 00:30');
  assert.equal(formatLocalDateTime(naive, 'Europe/Moscow', later, false), '04 нояб.');
});

test('the age says whether it already carries the clock', () => {
  const afternoon = Date.parse('2026-12-10T11:00:00Z');
  assert.deepEqual(formatAgeParts('2026-12-09T05:00:00Z', afternoon, 'Europe/Moscow'), {
    text: 'вчера, 08:00',
    hasClock: true,
  });
  assert.deepEqual(formatAgeParts('2026-12-10T09:00:00Z', afternoon, 'Europe/Moscow'), {
    text: '2 ч назад',
    hasClock: false,
  });
  assert.deepEqual(formatAgeParts('2026-12-09T05:00:00Z', afternoon), {
    text: '1 дн. назад',
    hasClock: false,
  });
});
