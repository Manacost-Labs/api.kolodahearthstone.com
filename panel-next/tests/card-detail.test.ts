import test from 'node:test';
import assert from 'node:assert/strict';
import {
  cardDetail,
  cardHref,
  cardKey,
  matchesCard,
  parseBattlegroundNotes,
  readableFields,
} from '../lib/card-detail.ts';

test('battlegrounds notes split into Russian text, mechanics and English text', () => {
  assert.deepEqual(
    parseBattlegroundNotes(
      'Боевой клич: дать +1/+1.\r\nМеханики: Боевой клич, Золотая\nEN: Battlecry: Give +1/+1.',
    ),
    { ru: 'Боевой клич: дать +1/+1.', mechanics: ['Боевой клич', 'Золотая'], en: 'Battlecry: Give +1/+1.' },
  );
  assert.deepEqual(parseBattlegroundNotes(null), { ru: '', en: '', mechanics: [] });
});

test('a battlegrounds minion becomes a curated detail', () => {
  const detail = cardDetail(
    {
      id: 7,
      card_id: 'BG_1',
      dbf: 101,
      name: 'Мурлок-разведчик',
      name_en: 'Murloc Scout',
      card_type: 'minion',
      creature_type: 'murloc',
      tavern_tier: 1,
      attack: 0,
      health: 2,
      in_pool: 1,
      duos_only: 0,
      notes: 'Текст.\nМеханики: Боевой клич\nEN: Text.',
      card_image: '/uploads/cards/BG_1.png',
      art_image: '/uploads/art/BG_1.jpg',
      golden_image: '/uploads/golden/BG_1_G.png',
      golden_variant: { card_id: 'BG_1_G', dbf: 201 },
      updated_at: '2026-10-02T12:00:00Z',
    },
    '',
    {},
  );
  assert.equal(detail.name, 'Мурлок-разведчик');
  assert.equal(detail.nameEn, 'Murloc Scout');
  assert.deepEqual(
    detail.stats.map(stat => [stat.label, stat.value]),
    [
      ['Уровень', '1'],
      ['Атака', '0'],
      ['Здоровье', '2'],
    ],
  );
  assert.deepEqual(
    detail.main.map(fact => [fact.label, fact.value]),
    [
      ['Тип', 'Существо'],
      ['Тип существа', 'Мурлок'],
      ['В пуле', 'Да'],
    ],
  );
  assert.deepEqual(detail.text, { ru: 'Текст.', en: 'Text.', flavor: '' });
  assert.deepEqual(detail.mechanics, ['Боевой клич']);
  assert.deepEqual(
    detail.ids.map(id => id.value),
    ['BG_1', '101', 'BG_1_G', '201'],
  );
  assert.equal('images' in detail, false); // the pictures belong to lib/card-media.ts
});

test('constructed cards use their own text, mechanics and formats', () => {
  const detail = cardDetail(
    {
      card_id: 'CORE_1',
      dbf: 5,
      name_ru: 'Огненный шар',
      card_type: 'SPELL',
      rarity: 'COMMON',
      class_slug: 'mage',
      mana_cost: 4,
      text_ru: 'Наносит 6 ед. урона.',
      text_en: 'Deal 6 damage.',
      flavor_ru: 'Классика.',
      mechanics_json: '["Заклинание"]',
      formats: 'standard,wild',
    },
    'constructed',
    {},
  );
  assert.deepEqual(
    detail.stats.map(stat => stat.label),
    ['Стоимость'],
  );
  assert.deepEqual(
    detail.main.map(fact => [fact.label, fact.value]),
    [
      ['Тип', 'Заклинание'],
      ['Класс', 'Маг'],
      ['Редкость', 'Обычная'],
      ['Форматы', 'Стандарт, Вольный'],
    ],
  );
  assert.equal(detail.text.flavor, 'Классика.');
  // Already Russian text is kept, the Latin token is not shown as a keyword.
  assert.deepEqual(detail.mechanics, ['Заклинание']);
});

test('?card= finds a record by card id, internal id or DBF', () => {
  const row = { id: 7, card_id: 'BG_1', dbf: 101 };
  assert.equal(cardKey(row), 'BG_1');
  for (const key of ['BG_1', '7', '101']) assert.equal(matchesCard(row, key), true);
  assert.equal(matchesCard(row, 'BG_10'), false);
  assert.equal(matchesCard(row, ''), false);
});

test('palette links open a card inside its own category', () => {
  assert.equal(cardHref('', 'BG_1'), '/?card=BG_1');
  assert.equal(cardHref('hero', 'TB_BaconShop_HERO_01'), '/?card_type=hero&card=TB_BaconShop_HERO_01');
  assert.equal(cardHref('pet', 'variant:7&x'), '/?card_type=pet&card=variant%3A7%26x');
});

const thalnos = {
  card_id: 'CORE_EX1_012',
  dbf: 69655,
  name_ru: 'Маг крови Талнос',
  name_en: 'Bloodmage Thalnos',
  card_type: 'MINION',
  rarity: 'LEGENDARY',
  class_slug: 'neutral',
  card_set: 'CORE',
  minion_type: 'UNDEAD',
  mana_cost: 2,
  attack: 1,
  health: 1,
  formats: 'standard,wild',
  mechanics_json: '["DEATHRATTLE","SPELLPOWER","TRIGGER_VISUAL"]',
  flavor_ru: 'Он отвечает за <i>ежегодный</i> кровавый бал_в Монастыре.',
  text_ru: '[x]<b>Урон от заклинаний +1</b>\n<b>Предсмертный хрип:</b> вы берёте карту.',
};

test('a constructed card shows Russian set, rarity and keywords, never the raw codes', () => {
  const detail = cardDetail(thalnos, 'constructed', {});
  assert.deepEqual(
    detail.main.map(fact => [fact.label, fact.value]),
    [
      ['Тип', 'Существо'],
      ['Тип существа', 'Нежить'],
      ['Класс', 'Нейтральная'],
      ['Редкость', 'Легендарная'],
      ['Набор', 'Основные наборы'],
      ['Форматы', 'Стандарт, Вольный'],
    ],
  );
  assert.deepEqual(detail.mechanics, ['Предсмертный хрип', 'Урон от заклинаний']);
  assert.deepEqual(
    detail.ids.map(id => [id.key, id.label, id.value, id.copy]),
    [
      ['card_id', 'ID карты', 'CORE_EX1_012', true],
      ['dbf', 'Код DBF', '69655', true],
    ],
  );
});

test('codes the dictionaries do not know are listed under identifiers, not as facts', () => {
  const detail = cardDetail(
    {
      ...thalnos,
      card_set: 'NEW_SET',
      rarity: 'MYTHIC',
      minion_type: 'GHOST',
      mechanics_json: '["NEW_TAG"]',
    },
    'constructed',
    {},
  );
  assert.deepEqual(
    detail.main.map(fact => fact.label),
    ['Тип', 'Класс', 'Форматы'],
  );
  assert.deepEqual(
    detail.ids.filter(id => !id.copy).map(id => [id.label, id.value]),
    [
      ['Метки (код)', 'NEW_TAG'],
      ['Тип существа (код)', 'GHOST'],
      ['Редкость (код)', 'MYTHIC'],
      ['Набор (код)', 'NEW_SET'],
    ],
  );
});

test('the list of all fields reads in Russian and keeps service columns out', () => {
  const fields = readableFields({
    ...thalnos,
    local_image_path: '/x.png',
    source_hash: 'abc',
    referenced_tags_json: '["TAUNT"]',
    golden_variant: { card_id: 'CORE_EX1_012_G' },
    in_pool: 1,
  });
  const byKey = Object.fromEntries(fields.map(field => [field.key, field]));
  assert.equal(byKey.text_ru.text, 'Урон от заклинаний +1\nПредсмертный хрип: вы берёте карту.');
  assert.equal(byKey.flavor_ru.text, 'Он отвечает за ежегодный кровавый бал\u00a0в Монастыре.');
  assert.equal(byKey.card_set.text, 'Основные наборы');
  assert.equal(byKey.formats.text, 'Стандарт, Вольный');
  assert.equal(byKey.mechanics_json.text, 'Предсмертный хрип, Урон от заклинаний');
  assert.equal(byKey.in_pool.text, 'Да');
  assert.equal(byKey.card_set.label, 'Набор');
  for (const hidden of ['local_image_path', 'source_hash', 'referenced_tags_json', 'golden_variant'])
    assert.equal(hidden in byKey, false, hidden);
});

test('identifiers read in Russian and are told apart by key, not by label', () => {
  const detail = cardDetail(
    { ...thalnos, golden_variant: { card_id: 'CORE_EX1_012_G', dbf: 70000 } },
    'constructed',
    {},
  );
  assert.deepEqual(
    detail.ids.map(id => [id.key, id.label, id.value]),
    [
      ['card_id', 'ID карты', 'CORE_EX1_012'],
      ['dbf', 'Код DBF', '69655'],
      ['golden_card_id', 'Золотая · ID карты', 'CORE_EX1_012_G'],
      ['golden_dbf', 'Золотая · код DBF', '70000'],
    ],
  );
});
