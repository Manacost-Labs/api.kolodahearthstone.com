import test from 'node:test';
import assert from 'node:assert/strict';
import { runInitiator } from '../lib/run-initiator.ts';

test('the scheduler reads as «Автоматически»', () => {
  assert.equal(runInitiator('trigger.dev', 'scheduled refresh'), 'Автоматически');
  assert.equal(runInitiator('trigger.dev', 'manual'), 'Автоматически');
  assert.equal(runInitiator('someone', 'scheduled refresh'), 'Автоматически');
});

test('a run without a person reads as «Вручную»', () => {
  assert.equal(runInitiator('admin-api', 'manual'), 'Вручную');
  assert.equal(runInitiator('manual'), 'Вручную');
  assert.equal(runInitiator(''), 'Вручную');
  assert.equal(runInitiator(undefined, undefined), 'Вручную');
});

test('a person is shown by name, without the sign-in prefix', () => {
  assert.equal(runInitiator('github:Zulut30', 'manual'), 'Zulut30');
  assert.equal(runInitiator('UI fixture', 'manual'), 'UI fixture');
});

test('no raw value reaches the table', () => {
  for (const [by, why] of [
    ['trigger.dev', 'scheduled refresh'],
    ['admin-api', 'manual'],
    ['github:Zulut30', 'manual'],
  ]) {
    const shown = runInitiator(by, why);
    assert.doesNotMatch(shown, /trigger\.dev|scheduled refresh|manual|admin-api|github:/);
  }
});
