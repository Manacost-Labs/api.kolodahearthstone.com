import assert from 'node:assert/strict';
import test from 'node:test';
import { artRow, isArtField, showsRenders, withoutRenders } from '../lib/card-artwork.ts';
import { archivedHistoryImage } from '../lib/card-history.ts';
import { cardMedia } from '../lib/card-media.ts';
import { imagesFrom, normalizedCard } from '../lib/model.ts';

const base = 'https://api.kolodahearthstone.com/uploads/';
const card = {
  card_id: 'X',
  in_pool: 1,
  card_image: base + 'cards/X.png',
  image_url: base + 'constructed/X.png',
  local_image_url: base + 'constructed/X2.png',
  image_gold_url: base + 'golden/X.png',
  image_signature_url: base + 'cards/X_s.png',
  animated_gold_url: base + 'animated/X.webm',
  art_image: base + 'art/X.jpg',
  crop_image_url: base + 'crop/X.jpg',
  framed_image: base + 'framed/X.png',
  golden_variant: { card_id: 'X_G', card_image: base + 'golden/X_G.png', art_image: base + 'art/X_G.jpg' },
  // As the panel sends it: the row of `constructed_card_wiki_meta`, its lists are JSON strings.
  wiki: {
    related_cards: [{ image_url: base + 'wiki/Y.png' }],
    gallery_json: JSON.stringify([{ file_url: base + 'wiki/X_full.jpg' }]),
    golden_cards_json: JSON.stringify([{ file_url: base + 'wiki/X_Premium1.png' }]),
    signature_cards_json: JSON.stringify([{ file_url: base + 'wiki/X_Premium3.png' }]),
    diamond_cards_json: JSON.stringify([{ file_url: base + 'wiki/X_Premium2.png' }]),
    diamond_animated_json: JSON.stringify([{ file_url: base + 'wiki/X_Premium2.webm' }]),
  },
};

test('arts, crops, frames and portraits are arts; finished cards are not', () => {
  for (const key of [
    'art_image',
    'full_art_url',
    'local_wiki_full_art_url',
    'crop_image_url',
    'horizontal_image_url',
    'framed_image',
    'portrait_url',
  ])
    assert.equal(isArtField(key), true, key);
  for (const key of [
    'card_image',
    'image_url',
    'golden_image',
    'image_gold_url',
    'animated_diamond_url',
    'artist',
  ])
    assert.equal(isArtField(key), false, key);
});

test('a card keeps its arts and pool flag and loses only the renders, in every card section', () => {
  for (const type of ['', 'minion', 'spell', 'constructed', 'timewarped', 'trinket', 'quest', 'anomaly']) {
    const shown = normalizedCard(card, type, {});
    assert.deepEqual(shown.images, [base + 'art/X.jpg'], type);
    assert.equal(shown.inPool, true);
    // The record itself is untouched: «JSON API» and the fields still have every link.
    assert.equal(shown.row, card);
    assert.deepEqual(
      cardMedia(artRow(card, type)).map(item => item.id),
      ['art', 'horizontal', 'golden'],
    );
    assert.deepEqual(
      imagesFrom(card, type).map(image => image.url),
      ['art/X.jpg', 'crop/X.jpg', 'framed/X.png', 'art/X_G.jpg', 'wiki/X_full.jpg'].map(path => base + path),
    );
  }
});

test('heroes, hero skins, pets and coins keep every picture', () => {
  const skin = { static_image_url: base + 'hero-skins/static/S.png', animated_image_url: base + 's.webm' };
  for (const type of ['hero', 'hero_skin', 'pet', 'coin']) {
    assert.equal(showsRenders(type), true, type);
    assert.equal(artRow(skin, type), skin);
    assert.deepEqual(normalizedCard(skin, type, {}).images, [skin.static_image_url]);
    assert.equal(imagesFrom(skin, type).length, 2);
  }
  assert.equal(imagesFrom(card).length, imagesFrom(card, 'hero').length);
});

test('statistics lose card renders, and the column only when no picture is left', () => {
  const columns = [{ key: 'image_url' }, { key: 'name' }];
  const render = 'https://art.hearthstonejson.com/v1/render/latest/ruRU/256x/A.png';
  const portrait = 'https://art.hearthstonejson.com/v1/256x/HERO.jpg';
  assert.deepEqual(withoutRenders({ rows: [{ name: 'A', image_url: render }], columns }), {
    rows: [{ name: 'A' }],
    columns: [{ key: 'name' }],
  });
  const heroes = { rows: [{ image_url: portrait }], columns };
  assert.equal(withoutRenders(heroes), heroes);
  const minions = withoutRenders({
    rows: [{ image_url: base + 'framed/M.png' }, { image_url: base + 'cards/N.png' }],
    columns,
  });
  assert.deepEqual(minions, { rows: [{ image_url: base + 'framed/M.png' }, {}], columns });
});

test('history shows an archived art of a card but not its render; a skin keeps its picture', () => {
  const sha = 'a'.repeat(64);
  const image = {
    status: 'archived',
    sha256: sha,
    archive_url: `/uploads/card-history-media/${sha}.png`,
    captured_at: '2026-12-01',
  };
  const version = (field: string) => ({
    version_id: 1,
    observed_at: '',
    event: 'changed',
    snapshot: {},
    media: { [field]: image },
  });
  assert.equal(archivedHistoryImage(version('card_image'), 'card'), null);
  assert.equal(archivedHistoryImage(version('art_image'), 'card')?.field, 'art_image');
  assert.equal(archivedHistoryImage(version('image_url'), 'hero_skin')?.field, 'image_url');
});
