import assert from 'node:assert/strict';
import test from 'node:test';
import { cardMedia, chosenIndex, thumbnailOf } from '../lib/card-media.ts';

const base = 'https://api.kolodahearthstone.com/uploads/';
const labels = (row: Record<string, unknown>, render?: { url: string; lang: string } | null) =>
  cardMedia(row, render).map(item => item.label);

test('a card with every version lists them in a fixed order with Russian captions', () => {
  const items = cardMedia({
    card_image: base + 'c.png',
    art_image: base + 'a.jpg',
    crop_image_url: base + 'h.jpg',
    image_gold_url: base + 'g.png',
    image_signature_url: base + 's.png',
    image_diamond_url: base + 'd.png',
    animated_gold_url: base + 'g.webm',
    animated_diamond_url: base + 'd.webm',
  });
  assert.deepEqual(
    items.map(item => item.label),
    [
      'Обычная',
      'Полный арт',
      'Горизонтальный арт',
      'Золотая',
      'Сигнатурная',
      'Бриллиантовая',
      'Золотая · анимация',
      'Бриллиантовая · анимация',
    ],
  );
  assert.equal(items.filter(item => item.golden).length, 2);
});

test('the render of the chosen language comes first and is named after the language', () => {
  const row = { card_image: base + 'c.png', image_gold_url: base + 'g.png' };
  const items = cardMedia(row, { url: base + 'render-en.webp', lang: 'en' });
  assert.deepEqual(
    items.map(item => item.label),
    ['Рендер · EN', 'Обычная', 'Золотая'],
  );
  assert.deepEqual(items[0].urls, [base + 'render-en.webp']);
  assert.deepEqual(labels(row, null), ['Обычная', 'Золотая']);
  assert.deepEqual(labels(row, { url: '', lang: 'en' }), ['Обычная', 'Золотая']);
});

test('a link is shown once, even when several columns hold it', () => {
  const same = base + 'same.png';
  const items = cardMedia(
    {
      card_image: same,
      image_url: same,
      art_image: same,
      image_gold_url: same,
      golden_variant: { card_image: same },
    },
    { url: same, lang: 'ru' },
  );
  assert.deepEqual(
    items.map(item => item.id),
    ['render'],
  );
});

test('a card with one picture has one item; one without pictures has none', () => {
  assert.equal(cardMedia({ card_image: base + 'c.png' }).length, 1);
  assert.deepEqual(cardMedia({ name: 'x' }), []);
  assert.deepEqual(cardMedia({ card_image: 'javascript:alert(1)', art_image: '' }), []);
});

test('fallback links of one kind stay together, in the old order', () => {
  const [card] = cardMedia({
    image_url: base + 'b.png',
    card_image: base + 'a.png',
    local_image_url: base + 'c.png',
  });
  assert.deepEqual(card.urls, [base + 'a.png', base + 'b.png', base + 'c.png']);
  const golden = cardMedia({
    golden_variant: { card_image: base + 'g1.png' },
    image_gold_url: base + 'g2.png',
  });
  assert.deepEqual(golden[0].urls, [base + 'g1.png', base + 'g2.png']);
});

test('an animation is a video with the still frame of its own version as poster', () => {
  const items = cardMedia({
    card_image: base + 'c.png',
    image_diamond_url: base + 'd.png',
    animated_diamond_url: base + 'd.mp4?v=2',
  });
  const clip = items.find(item => item.id === 'diamond-animated');
  assert.ok(clip);
  assert.equal(clip.type, 'video');
  assert.equal(clip.video, base + 'd.mp4?v=2');
  assert.equal(clip.poster, base + 'd.png');
  assert.deepEqual(clip.urls, []);
  assert.equal(thumbnailOf(clip), base + 'd.png');
});

test('an animation of a version without a still frame borrows the plain card; a webp is a picture', () => {
  const items = cardMedia({
    card_image: base + 'c.png',
    animated_signature_url: base + 's.webm',
    animated_gold_url: base + 'g.webp',
  });
  assert.equal(items.find(item => item.id === 'signature-animated')?.poster, base + 'c.png');
  const gold = items.find(item => item.id === 'golden-animated');
  assert.equal(gold?.type, 'image');
  assert.deepEqual(gold?.urls, [base + 'g.webp']);
});

test('the chosen item falls back to the first one when it is gone', () => {
  const items = cardMedia({ card_image: base + 'c.png', image_gold_url: base + 'g.png' });
  assert.equal(chosenIndex(items, 'golden'), 1);
  assert.equal(chosenIndex(items, 'diamond'), 0);
  assert.equal(chosenIndex(items, null), 0);
  assert.equal(chosenIndex([], 'golden'), 0);
});

test('a Battlegrounds record keeps its card, art and golden pictures', () => {
  const items = cardMedia({
    card_image: '/uploads/cards/BG_1.png',
    art_image: '/uploads/art/BG_1.jpg',
    golden_image: '/uploads/golden/BG_1_G.png',
    golden_variant: { card_id: 'BG_1_G', dbf: 201 },
  });
  assert.deepEqual(
    items.map(item => [item.label, item.urls[0]]),
    [
      ['Обычная', '/uploads/cards/BG_1.png'],
      ['Полный арт', '/uploads/art/BG_1.jpg'],
      ['Золотая', '/uploads/golden/BG_1_G.png'],
    ],
  );
});
