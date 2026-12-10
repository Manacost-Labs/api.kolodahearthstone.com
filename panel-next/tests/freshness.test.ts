import test from 'node:test';
import assert from 'node:assert/strict';
import { freshnessFlags, freshnessNote } from '../lib/freshness.ts';

const now = Date.parse('2026-12-10T12:00:00Z');
const ago = (hours: number) => new Date(now - hours * 3600_000).toISOString();

test('older than the norm: the age in words', () => {
  assert.deepEqual(freshnessNote({ asOf: ago(48), staleAfterHours: 30, now }), {
    label: 'данные 2-дневной давности',
    tone: 'warning',
    stale: true,
  });
  assert.equal(
    freshnessNote({ asOf: ago(31), staleAfterHours: 30, now }).label,
    'данные 31-часовой давности',
  );
  assert.equal(
    freshnessNote({ asOf: ago(0.5), staleAfterHours: 0.25, now }).label,
    'данные 30-минутной давности',
  );
});

test('exactly at the norm is still fresh', () => {
  assert.deepEqual(freshnessNote({ asOf: ago(30), staleAfterHours: 30, now }), {
    label: 'данные свежие',
    tone: 'good',
    stale: false,
  });
});

test('the reserve flag warns by itself and joins the age', () => {
  assert.deepEqual(freshnessNote({ asOf: ago(2), staleAfterHours: 30, fallback: true, now }), {
    label: 'источник на резерве',
    tone: 'warning',
    stale: true,
  });
  assert.equal(
    freshnessNote({ asOf: ago(48), staleAfterHours: 30, fallback: true, now }).label,
    'данные 2-дневной давности · источник на резерве',
  );
});

test('no norm: the panel invents none, so old data alone is not stale', () => {
  for (const staleAfterHours of [null, undefined, 0, -1, NaN]) {
    assert.deepEqual(freshnessNote({ asOf: ago(24 * 20), staleAfterHours, now }), {
      label: 'срок свежести не задан',
      tone: 'neutral',
      stale: false,
    });
  }
});

test('no date: said so; the reserve flag still warns', () => {
  for (const asOf of [null, undefined, '', 'мусор']) {
    assert.deepEqual(freshnessNote({ asOf, staleAfterHours: 30, now }), {
      label: 'дата данных не указана',
      tone: 'neutral',
      stale: false,
    });
  }
  assert.equal(freshnessNote({ asOf: null, staleAfterHours: 30, fallback: true, now }).stale, true);
});

test('a moment in the future is not old', () => {
  assert.equal(freshnessNote({ asOf: ago(-5), staleAfterHours: 1, now }).stale, false);
});

test('the API flag «stale» is «данные устарели», not the reserve; the reserve keeps its own words', () => {
  assert.deepEqual(freshnessNote({ asOf: ago(2), staleAfterHours: 30, flaggedOld: true, now }), {
    label: 'данные устарели',
    tone: 'warning',
    stale: true,
  });
  // The panel's own age already says it: no second phrase.
  assert.equal(
    freshnessNote({ asOf: ago(48), staleAfterHours: 30, flaggedOld: true, now }).label,
    'данные 2-дневной давности',
  );
  assert.equal(
    freshnessNote({ asOf: ago(2), staleAfterHours: 30, flaggedOld: true, fallback: true, now }).label,
    'данные устарели · источник на резерве',
  );
  assert.deepEqual(freshnessFlags({ stale: true }), { fallback: false, flaggedOld: true });
  assert.deepEqual(freshnessFlags({ stale_cache: true }), { fallback: true, flaggedOld: false });
  assert.deepEqual(freshnessFlags(undefined), { fallback: false, flaggedOld: false });
});

test('the date goes through the shared parseDate: a zone-less ISO is UTC, never the zone of the machine', () => {
  const zone = process.env.TZ;
  // In Los Angeles «2026-12-10T10:00:00» read as local time is 18:00 UTC: in the future, so not stale.
  process.env.TZ = 'America/Los_Angeles';
  try {
    for (const asOf of ['2026-12-10T10:00:00', '2026-12-10 10:00:00'])
      assert.equal(freshnessNote({ asOf, staleAfterHours: 1, now }).label, 'данные 2-часовой давности');
  } finally {
    if (zone === undefined) delete process.env.TZ;
    else process.env.TZ = zone;
  }
});
