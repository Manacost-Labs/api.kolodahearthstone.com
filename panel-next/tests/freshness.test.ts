import test from 'node:test';
import assert from 'node:assert/strict';
import { freshnessNote } from '../lib/freshness.ts';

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
