import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyMechanics, setLabel, spellSchoolLabel } from '../lib/card-labels.ts';
import { cardTypeLabels, knownLabel, rarityLabels, tribeLabels } from '../lib/format.ts';
import vocabulary from './fixtures/card-vocabulary.json' with { type: 'json' };

// tests/fixtures/card-vocabulary.json: every value the live constructed catalogue uses.
test('every set of the catalogue has a Russian name', () => {
  assert.deepEqual(
    vocabulary.card_set.filter(code => !setLabel(code)),
    [],
  );
});

test('every keyword of the catalogue is a Russian label or a hidden engine tag', () => {
  const { labels, unknown } = classifyMechanics([...vocabulary.mechanics, ...vocabulary.referenced_tags]);
  assert.deepEqual(unknown, []);
  for (const label of labels) assert.match(label, /^[Ѐ-ӿ\s]+$/u, label);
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

test('an unknown set has no name', () => {
  assert.equal(setLabel('SOME_NEW_SET'), null);
  assert.equal(setLabel(null), null);
});
