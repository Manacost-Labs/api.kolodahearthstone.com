import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
// Every statistics module must open without the app error screen. Registry = snapshot of analytics_module_registry().
const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
const cookie = 'koloda_admin=fixture-session';
const registry = JSON.parse(
  readFileSync(new URL('./fixtures/analytics-registry.json', import.meta.url), 'utf8'),
);
const crash = 'Сервер данных панели не ответил';
// Server rendering never contains the error screen itself: a failed render leaves the React error marker `$RX(`.
const crashed = html => html.includes(crash) || html.includes('$RX(');
const has = (html, pattern) => pattern.test(text(html));
const page = async (search, action = 'analytics') => {
  const response = await fetch(origin + '/?action=' + action + search, { headers: { Cookie: cookie } });
  return { status: response.status, html: await response.text() };
};
// The registry modules `overview`, `sources` and `providers` live on «Источники данных» (E25 S3, #190); the old
// `?action=analytics&stats=…` addresses answer with a page redirect to it.
const sourcePages = { overview: '', sources: '', providers: '&tab=costs' };
// The page's heading is the name of its tab (as in the menu and the breadcrumb), not the registry title.
const sourceHeadings = { overview: 'Все источники', sources: 'Все источники', providers: 'Расходы' };
const text = html =>
  html
    .replace(/<[^>]+>/g, ' ')
    .replace(/&quot;/g, '"')
    .replace(/&#x27;/g, "'");

test('the registry snapshot lists all 14 modules', () => {
  assert.equal(Object.keys(registry.modules).length, 14);
});

for (const [key, definition] of Object.entries(registry.modules)) {
  if (key === 'card') continue;
  test('stats=' + key + ' opens with its title and no crash screen', async () => {
    const onSources = key in sourcePages;
    const { status, html } = onSources
      ? await page(sourcePages[key], 'sources')
      : await page('&stats=' + key);
    assert.equal(status, 200);
    const title = onSources ? sourceHeadings[key] : definition.title;
    assert.ok(html.includes('<h1') && html.includes('>' + title + '</h1>'), 'heading ' + title);
    assert.ok(!crashed(html), 'crash screen');
  });
}

for (const [key, tab] of Object.entries(sourcePages)) {
  test('the old stats=' + key + ' address redirects to «Источники данных»', async () => {
    const { html } = await page('&stats=' + key + '&days=7');
    const target = '/?action=sources&amp;days=7' + tab.replace('&', '&amp;');
    assert.ok(html.includes('http-equiv="refresh" content="1;url=' + target + '"'), 'redirect to ' + target);
  });
}

test('stats=card without a name shows the card page with a hint and no crash screen', async () => {
  const { status, html } = await page('&stats=card');
  assert.equal(status, 200);
  assert.ok(html.includes('<h1>Статистика карты</h1>'), 'heading');
  assert.ok(has(html, /Введите название карты/), 'hint');
  assert.ok(/name="card_name"/.test(html), 'card field');
  assert.ok(!crashed(html), 'crash screen');
});

test('stats=card&q=Матриарх (inspector button) loads that card', async () => {
  const { status, html } = await page('&stats=card&q=' + encodeURIComponent('Матриарх'));
  assert.equal(status, 200);
  assert.ok(html.includes('<h1>Статистика карты: Матриарх</h1>'), 'heading with card');
  assert.ok(
    /name="card_name"[^>]*value="Матриарх"|value="Матриарх"[^>]*name="card_name"/.test(html),
    'field filled',
  );
  assert.ok(!has(html, /Введите название карты/), 'no hint');
  assert.ok(!crashed(html), 'crash screen');
});

test('a module that answers 502 keeps its page, the message and the menu', async () => {
  const { status, html } = await page('&stats=arena&fixture_fail=1');
  assert.equal(status, 200);
  assert.ok(
    has(html, /Не удалось загрузить: сервис статистики недоступен \(код 502\)/),
    'message with a reason',
  );
  assert.ok(/role="alert"/.test(html), 'alert');
  assert.ok(has(html, /Повторить/), 'retry button');
  assert.ok(!has(html, /Актуальный набор|Измените фильтры|данных нет/), 'a failure is not «no data»');
  assert.ok(html.includes('<h1>Арена</h1>'), 'module heading');
  assert.ok(has(html, /Статистика карты/), 'module menu stays');
  assert.ok(!crashed(html), 'crash screen');
});
