import test from 'node:test';
import assert from 'node:assert/strict';
import {
  classifyMechanics,
  mechanicLabels,
  setLabel,
  setLabels,
  spellSchoolLabel,
} from '../lib/card-labels.ts';
import { cardTypeLabels, knownLabel, rarityLabels, tribeLabels } from '../lib/format.ts';
import official from './fixtures/card-labels-official.json' with { type: 'json' };
import vocabulary from './fixtures/card-vocabulary.json' with { type: 'json' };

// tests/fixtures/card-labels-official.json: official ru-ru wording (code → name → source), not our own opinion.
test('every set name is the official ru-ru one', () => {
  for (const [code, fact] of Object.entries(official.sets)) assert.equal(setLabels[code], fact.name, code);
});

test('every keyword name is the official ru-ru one', () => {
  for (const [code, fact] of Object.entries(official.mechanics))
    assert.equal(mechanicLabels[code], fact.name, code);
});

test('the dictionaries hold nothing without an official source', () => {
  assert.deepEqual(
    Object.keys(setLabels).filter(code => !(code in official.sets)),
    [],
  );
  assert.deepEqual(
    Object.keys(mechanicLabels).filter(code => !(code in official.mechanics)),
    [],
  );
});

test('codes with no official name are left as codes, not invented', () => {
  for (const code of official.unverified.sets) assert.equal(setLabel(code), null, code);
  assert.deepEqual(classifyMechanics(official.unverified.mechanics).labels, []);
});

test('every set and keyword of the catalogue is named officially or knowingly left as a code', () => {
  assert.deepEqual(
    vocabulary.card_set.filter(code => !setLabel(code) && !official.unverified.sets.includes(code)),
    [],
  );
  const { labels, unknown } = classifyMechanics([...vocabulary.mechanics, ...vocabulary.referenced_tags]);
  assert.deepEqual(
    unknown.filter(code => !official.unverified.mechanics.includes(code)),
    [],
  );
  for (const label of labels) assert.match(label, /^[\u0400-\u04ff\s]+$/u, label);
});

test('every school, tribe, card type and rarity of the catalogue has a Russian name', () => {
  assert.deepEqual(
    vocabulary.spell_school.filter(code => !spellSchoolLabel(code)),
    [],
  );
  assert.deepEqual(
    vocabulary.minion_type.filter(code => !knownLabel(tribeLabels, code)),
    [],
  );
  assert.deepEqual(
    vocabulary.card_type.filter(code => !knownLabel(cardTypeLabels, code)),
    [],
  );
  assert.deepEqual(
    vocabulary.rarity.filter(code => !knownLabel(rarityLabels, code)),
    [],
  );
});

test('keywords read in Russian, engine tags vanish, unknown codes are kept apart', () => {
  assert.deepEqual(classifyMechanics(['DEATHRATTLE', 'SPELLPOWER', 'TRIGGER_VISUAL', 'AURA']), {
    labels: ['Предсмертный хрип', 'Урон от заклинаний'],
    unknown: [],
  });
  assert.deepEqual(
    classifyMechanics(['Divine Shield', 'Боевой клич', 'BRAND_NEW_TAG', 'DEATHRATTLE', 'deathrattle']),
    {
      labels: ['Божественный щит', 'Боевой клич', 'Предсмертный хрип'],
      unknown: ['BRAND_NEW_TAG'],
    },
  );
});

test('the words that were once swapped read right', () => {
  assert.deepEqual(
    classifyMechanics(['CHARGE', 'RUSH', 'STEALTH', 'SECRET', 'DISCOVER', 'EXCAVATE']).labels,
    ['Рывок', 'Натиск', 'Маскировка', 'Секрет', 'Раскопка', 'Добыча'],
  );
});

test('an unknown set has no name', () => {
  assert.equal(setLabel('SOME_NEW_SET'), null);
  assert.equal(setLabel(null), null);
});
