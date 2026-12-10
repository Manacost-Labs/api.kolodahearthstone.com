import test from 'node:test';
import assert from 'node:assert/strict';
import { durationLabel, sourceAge, sourceReason, sourcesCount } from '../lib/source-reason.ts';

const now = Date.parse('2026-12-10T12:00:00Z');
const ago = (hours: number) => new Date(now - hours * 3600_000).toISOString();

test('durationLabel: minutes, hours up to two days, days, months', () => {
  assert.equal(durationLabel(10_000), 'меньше минуты');
  assert.equal(durationLabel(5 * 60_000), '5 мин');
  assert.equal(durationLabel(3 * 3600_000), '3 ч');
  assert.equal(durationLabel(47 * 3600_000), '47 ч');
  assert.equal(durationLabel(9 * 24 * 3600_000), '9 дн.');
  assert.equal(durationLabel(120 * 24 * 3600_000), '4 мес.');
  assert.equal(durationLabel(-5), 'меньше минуты');
});

test('sourcesCount declines the noun', () => {
  assert.equal(sourcesCount(1), '1 источник');
  assert.equal(sourcesCount(3), '3 источника');
  assert.equal(sourcesCount(17), '17 источников');
});

test('stale: how long it has not been updated and the norm', () => {
  const row = { status: 'stale', last_success_at: ago(24 * 9), stale_after_hours: 30 };
  assert.deepEqual(sourceReason(row, now), {
    text: 'не обновлялось 9 дн. · норма — раз в 30 ч',
    age: 9 * 24 * 3600_000,
  });
  assert.equal(
    sourceReason({ status: 'stale', last_success_at: ago(100), stale_after_hours: 72 }, now).text,
    'не обновлялось 4 дн. · норма — раз в 3 дн.',
  );
});

test('stale without a moment or a norm says only what the row says', () => {
  assert.deepEqual(sourceReason({ status: 'stale' }, now), { text: 'данные устарели', age: null });
  assert.equal(
    sourceReason({ status: 'stale', last_success_at: ago(5), stale_after_hours: 0 }, now).text,
    'не обновлялось 5 ч',
  );
  assert.equal(
    sourceReason({ status: 'stale', last_success_at: 'мусор', stale_after_hours: '30' }, now).text,
    'данные устарели · норма — раз в 30 ч',
  );
});

test('missing: no data yet, no age', () => {
  assert.deepEqual(sourceReason({ status: 'missing', last_success_at: null }, now), {
    text: 'данных ещё нет',
    age: null,
  });
});

test('degraded: failed last run, the data themselves are from the last success', () => {
  assert.equal(
    sourceReason({ status: 'degraded', last_success_at: ago(3) }, now).text,
    'последний запуск с ошибкой · успешный сбор 3 ч назад',
  );
  assert.equal(sourceReason({ status: 'degraded' }, now).text, 'последний запуск с ошибкой');
});

test('waiting, provisional, ok, disabled and an unknown status', () => {
  assert.equal(
    sourceReason({ status: 'waiting', last_success_at: ago(6) }, now).text,
    'ждём публикацию у источника · обновлялось 6 ч назад',
  );
  assert.equal(sourceReason({ status: 'provisional' }, now).text, 'предварительные данные');
  assert.equal(sourceReason({ status: 'ok', last_success_at: ago(2) }, now).text, 'обновлялось 2 ч назад');
  assert.equal(sourceReason({ status: 'disabled' }, now).text, 'источник отключён');
  assert.equal(sourceReason({ status: 'strange' }, now).text, 'состояние неизвестно');
  assert.equal(sourceReason({}, now).text, 'состояние неизвестно');
});

test('a success in the future is age 0, never negative or NaN', () => {
  assert.equal(sourceAge({ last_success_at: ago(-5) }, now), 0);
  assert.equal(sourceAge({ last_success_at: null }, now), null);
  assert.ok(!/NaN|undefined/.test(sourceReason({ status: 'stale', last_success_at: ago(-5) }, now).text));
});
