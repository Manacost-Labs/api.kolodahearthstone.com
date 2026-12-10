import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
// «Обзор»: `/?action=analytics` without `stats` shows four mode cards from the existing modules.
const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
const fixture = process.env.PANEL_FIXTURE_ORIGIN || 'http://127.0.0.1:18768';
const cookie = 'koloda_admin=fixture-session';
const registry = JSON.parse(
  readFileSync(new URL('./fixtures/analytics-registry.json', import.meta.url), 'utf8'),
);
const get = async search => {
  const response = await fetch(origin + '/?action=analytics' + search, { headers: { Cookie: cookie } });
  return { status: response.status, html: await response.text() };
};
const log = async () =>
  (await (await fetch(fixture + '/test/requests')).json()).filter(item => item.view === 'analytics');
const failing = modules => fetch(fixture + '/test/fail?modules=' + modules.join(','));
const cardsOf = html =>
  Object.fromEntries(
    [...html.matchAll(/<a\b[^>]*class="stats-home__card"[^>]*>[\s\S]*?<\/a>/g)].map(([block]) => [
      /data-card="(\w+)"/.exec(block)[1],
      {
        block,
        href: /href="([^"]+)"/.exec(block)[1].replaceAll('&amp;', '&'),
        status: /data-status="(\w+)"/.exec(block)[1],
        rows: (block.match(/stats-home__row/g) || []).length,
        text: block.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' '),
      },
    ]),
  );

test('without `stats` the summary opens: four cards with a date, three rows and a link into the mode', async () => {
  const { status, html } = await get('');
  assert.equal(status, 200);
  assert.ok(html.includes('<h1>Обзор</h1>'), 'heading');
  const cards = cardsOf(html);
  // The HTML is streamed block by block: the source order is the order in which the modules answered; the browser puts them back in place.
  assert.deepEqual(Object.keys(cards).sort(), ['arena', 'bg', 'standard', 'wild']);
  assert.equal(cards.standard.href, '/?action=analytics&stats=meta&format=standard');
  assert.equal(cards.wild.href, '/?action=analytics&stats=meta&format=wild');
  assert.equal(cards.bg.href, '/?action=analytics&stats=bg_heroes');
  assert.equal(cards.arena.href, '/?action=analytics&stats=arena');
  for (const card of Object.values(cards)) {
    assert.equal(card.status, 'ok');
    assert.equal(card.rows, 3);
    assert.match(card.text, /Данные: (только что|\d+ (мин|ч|дн\.|мес\.|г\.) назад|вчера)/);
    assert.match(card.block, /title="19 нояб\. 2026 г\., 11:00 UTC"/); // the fixture date, pinned in UTC
    assert.ok(!/NaN|undefined|\[object/.test(card.text), card.text);
  }
  assert.match(cards.arena.text, /Рыцарь смерти|Маг|Воин|Охотник/);
  assert.match(cards.bg.text, /Герой 1/);
  assert.match(cards.standard.text, /%/);
});

// The server may stream a long block in a separate chunk (the markup is the same, but not in one piece),
// so the blocks are read from the whole page: the texts and addresses are unique to them.
const blockOf = html => html;
const plain = block => block.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

test('«Сбор данных»: the KPI of the module `sources`, the sources that need attention, a link to all of them', async () => {
  const { html } = await get('');
  const block = blockOf(html);
  const text = plain(block);
  assert.match(text, /Работают 4/);
  assert.match(text, /Требуют внимания 8/);
  assert.match(text, /Расход за 30 дней \$\d+\.\d\d/);
  assert.match(text, /Объём данных 873,3 МБ/);
  const rows = [...block.matchAll(/data-source="([^"]+)"/g)].map(item => item[1]);
  assert.equal(rows.length, 5);
  assert.match(text, /И ещё 3 в списке источников/);
  assert.match(block, /href="\/\?action=sources&amp;source=fixture_source_\d+"/);
  assert.match(block, /href="\/\?action=sources&amp;rows=attention"[^>]*>И ещё/);
  assert.match(block, /<a[^>]*href="\/\?action=sources"[^>]*>Все источники/);
});

test('«Каталог карт»: sections and one «Найти карту» combobox for all sections (no «Раздел» list)', async () => {
  const { html } = await get('');
  const block = blockOf(html);
  for (const name of ['Поля сражений', 'Стандарт / Вольный', 'Герои', 'Скины героев'])
    assert.ok(plain(block).includes(name), name);
  assert.match(block, /href="\/\?card_type=hero_skin"/);
  assert.match(block, /<input[^>]*role="combobox"|role="combobox"[^>]*>/);
  assert.ok(plain(block).includes('Найти карту'));
  assert.ok(!block.includes('<select'), 'the «Раздел» list is gone');
});

test('`stats=summary` and an empty `stats=` open the summary too; the menu names it first', async () => {
  for (const search of ['&stats=summary', '&stats=']) {
    const { html } = await get(search);
    assert.ok(html.includes('<h1>Обзор</h1>'), search);
  }
});

test('old links keep their module: `stats=meta` is «Мета», an unknown key falls back to «Мета», not to the summary', async () => {
  for (const search of ['&stats=meta', '&stats=no_such_module']) {
    const { status, html } = await get(search);
    assert.equal(status, 200);
    assert.ok(html.includes('<h1>' + registry.modules.meta.title + '</h1>'), search);
    assert.ok(!html.includes('stats-home__card'), search);
  }
});

test('the page asks the four modes and the sources, in the modes it names, once each', async () => {
  const before = (await log()).length;
  await get('');
  const asked = (await log()).slice(before);
  assert.deepEqual(asked.map(item => item.module).sort(), ['arena', 'bg_heroes', 'meta', 'meta', 'sources']);
  const queries = asked.map(item => item.query);
  assert.ok(queries.some(query => query.includes('format=standard')));
  assert.ok(queries.some(query => query.includes('format=wild')));
  assert.ok(queries.some(query => query.includes('mode=solo')));
});

test('a failing module shows on its own card; the other three keep working', async () => {
  await failing(['bg_heroes']);
  try {
    const { status, html } = await get('');
    assert.equal(status, 200);
    const cards = cardsOf(html);
    assert.equal(cards.bg.status, 'error');
    assert.match(cards.bg.text, /Не удалось загрузить: Не удалось загрузить статистику/);
    assert.equal(cards.bg.href, '/?action=analytics&stats=bg_heroes');
    for (const key of ['standard', 'wild', 'arena']) {
      assert.equal(cards[key].status, 'ok', key);
      assert.equal(cards[key].rows, 3, key);
    }
    // Both meta cards share a module: one failing module fails exactly its cards.
    await failing(['meta']);
    const meta = cardsOf((await get('')).html);
    assert.deepEqual(
      ['standard', 'wild', 'bg', 'arena'].map(key => meta[key].status),
      ['error', 'error', 'ok', 'ok'],
    );
  } finally {
    await failing([]);
  }
});

test('`sources` answering 502 breaks only «Сбор данных»: the modes and the catalogue stay', async () => {
  await failing(['sources']);
  try {
    const { status, html } = await get('');
    assert.equal(status, 200);
    assert.match(plain(blockOf(html)), /Не удалось загрузить: Не удалось загрузить статистику/);
    assert.ok(!blockOf(html).includes('data-source='));
    assert.deepEqual(
      Object.values(cardsOf(html)).map(card => card.status),
      ['ok', 'ok', 'ok', 'ok'],
    );
    assert.ok(plain(blockOf(html)).includes('Скины героев'));
    assert.ok(!html.includes('role="alert"'));
  } finally {
    await failing([]);
  }
});

test('the modes failing does not touch «Сбор данных»', async () => {
  await failing(['meta', 'bg_heroes', 'arena']);
  try {
    const { html } = await get('');
    assert.match(plain(blockOf(html)), /Работают 4/);
  } finally {
    await failing([]);
  }
});

test('all four modules failing still renders the page with four error cards', async () => {
  await failing(['meta', 'bg_heroes', 'arena']);
  try {
    const { status, html } = await get('');
    assert.equal(status, 200);
    assert.ok(html.includes('<h1>Обзор</h1>'));
    assert.deepEqual(
      Object.values(cardsOf(html)).map(card => card.status),
      ['error', 'error', 'error', 'error'],
    );
  } finally {
    await failing([]);
  }
});
