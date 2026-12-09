// Browser scenario for the card change feed (E25 S8). Needs a running panel on the local fixture:
// PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/card-history-browser.mjs
// `/api/panel?action=card_history` is answered from tests/fixtures/card-history-*.json by `page.route`;
// the public /api/v1/card-history/** is never requested. Runs inside `playwright-cli run-code`: only
// `page` methods, string parsing and JSON (no URL, URLSearchParams, Buffer or setTimeout).
export default async function verify(page, root, output, fixtures) {
  const checks = {};
  try {
    const pageErrors = [];
    const consoleErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    const equal = (actual, expected, message) =>
      ensure(
        actual === expected,
        `${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`,
      );
    const param = (target, name) => (new RegExp('[?&]' + name + '=([^&]*)').exec(target) || [])[1] || '';

    const requests = [];
    let failures = 0;
    await page.route('https://**', route => route.abort());
    await page.route(
      href => String(href).includes('/api/panel') && String(href).includes('action=card_history'),
      route => {
        const target = route.request().url();
        const card = param(target, 'card_id');
        requests.push({ card, page: param(target, 'page'), legacy: param(target, 'legacy') });
        const send = (body, status = 200) =>
          route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
        if (card === 'BG_FIXTURE_1') return send({ ok: true, data: fixtures.eight });
        if (card === 'BG_FIXTURE_1_G')
          return send({
            ok: true,
            data: JSON.parse(JSON.stringify(fixtures.eight).replaceAll('"BG_FIXTURE_1"', '"BG_FIXTURE_1_G"')),
          });
        if (card === 'BG_FIXTURE_2') return send({ ok: true, data: fixtures.single });
        if (card === 'BG_FIXTURE_3')
          return send({
            ok: true,
            data: param(target, 'page') === '2' ? fixtures.paged2 : fixtures.paged1,
          });
        if (card === 'BG_FIXTURE_4' || card === 'BG_FIXTURE_4_G') {
          if (failures++ < 1) return send({ ok: false, message: 'Сервер истории недоступен.' }, 503);
          return send({ ok: true, data: fixtures.single });
        }
        return send({ ok: false, message: 'Нет фикстуры' }, 404);
      },
    );
    // Archived pictures of the fixtures: a grey square instead of the public archive.
    await page.route('**/uploads/card-history-media/**', route =>
      route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#888"/></svg>',
      }),
    );
    const openHistory = async card => {
      await page.goto(root + '/?view=grid&card=' + card);
      await page.getByRole('dialog').waitFor();
      await page.getByRole('tab', { name: 'История изменений' }).click();
    };
    const noOverflow = async name => {
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      ensure(overflow <= 0, 'horizontal scroll at ' + name + ': ' + overflow);
    };

    // ---- 8 versions: the feed ------------------------------------------------------------------
    await page.setViewportSize({ width: 1440, height: 1000 });
    await openHistory('BG_FIXTURE_1');
    await page.locator('.history-feed').waitFor();
    equal(await page.locator('.history-comparison-controls').count(), 0, 'no selects before comparing');
    const days = await page.locator('.history-day h3').allTextContents();
    equal(days.join(','), '15.11.2026,09.11.2026,02.11.2026,11.10.2026,03.10.2026', 'days newest first');
    const feedText = await page.locator('.history-feed').innerText();
    for (const expected of ['Атака', 'Здоровье', 'Название', 'Новая картинка', 'Текст изменён'])
      ensure(feedText.includes(expected), 'feed lacks ' + expected);
    for (const hidden of ['updated_at', 'local_', 'source_hash', 'Обновлено', 'Хеш'])
      ensure(!feedText.includes(hidden), 'service change in feed: ' + hidden);
    const rows = await page.locator('.history-changes li').allInnerTexts();
    ensure(
      rows.some(row => /Атака\s*3\s*→\s*(стало\s*)?4/.test(row)),
      'attack row 3 → 4: ' + rows.join(' | '),
    );
    const textRow = await page.locator('.history-changes li[data-kind="text"]').first().innerText();
    for (const mark of ['<', '[x]', '$', '#', '{0}'])
      ensure(!textRow.includes(mark), 'markup in the text change: ' + mark);
    ensure(textRow.includes('дает 3 здоровья'), 'plain text after: ' + textRow);
    checks.feed = true;
    equal(await page.locator('.history-feed .history-image').count(), 2, 'before and after picture');
    await page.locator('.history-feed .history-image-comparison').scrollIntoViewIfNeeded();
    await page.screenshot({ path: output + '/history-feed-1440.png' });
    checks.images = true;

    // ---- the comparison is still there ---------------------------------------------------------
    await page.getByRole('button', { name: 'Сравнить версии' }).click();
    await page.locator('.history-comparison-controls').waitFor();
    ensure((await page.locator('.history-diff tbody tr').count()) > 0, 'comparison table');
    await page.getByRole('button', { name: 'Скрыть сравнение' }).click();
    equal(await page.locator('.history-comparison-controls').count(), 0, 'comparison hidden');
    checks.compare = true;

    // ---- 390 px --------------------------------------------------------------------------------
    await page.setViewportSize({ width: 390, height: 844 });
    await noOverflow('390 (feed)');
    await page.locator('.history-feed').scrollIntoViewIfNeeded();
    await page.screenshot({ path: output + '/history-feed-390.png' });
    await page.getByRole('button', { name: 'Сравнить версии' }).click();
    await page.locator('.history-comparison-controls').waitFor();
    await noOverflow('390 (compare)');
    await page.setViewportSize({ width: 1440, height: 1000 });
    checks.mobile = true;

    // ---- one version ---------------------------------------------------------------------------
    await openHistory('BG_FIXTURE_2');
    await page.getByText('Изменений не было с 11.10.2026').waitFor();
    equal(await page.locator('select').filter({ hasText: 'Выберите версию' }).count(), 0, 'no empty selects');
    equal(await page.getByRole('button', { name: 'Сравнить версии' }).count(), 0, 'nothing to compare');
    await page.screenshot({ path: output + '/history-single-1440.png' });
    checks.single = true;

    // ---- more pages ----------------------------------------------------------------------------
    await openHistory('BG_FIXTURE_3');
    await page.locator('.history-feed').waitFor();
    const before = await page.locator('.history-changes li').count();
    await page.getByRole('button', { name: 'Показать ещё' }).click();
    await page.waitForFunction(
      count => document.querySelectorAll('.history-changes li').length > count,
      before,
    );
    equal(requests.filter(item => item.card === 'BG_FIXTURE_3').pop().page, '2', 'second page requested');
    checks.more = true;

    // ---- error and retry -----------------------------------------------------------------------
    await openHistory('BG_FIXTURE_4');
    await page.locator('.card-history [role=alert]').getByText('Сервер истории недоступен.').waitFor();
    await page.getByRole('button', { name: 'Повторить' }).click();
    await page.getByText('Изменений не было с 11.10.2026').waitFor();
    equal(await page.locator('.card-history [role=alert]').count(), 0, 'error cleared after retry');
    checks.retry = true;

    // ---- the open comparison survives a switch of the card variant -----------------------------
    await openHistory('BG_FIXTURE_1');
    await page.getByRole('button', { name: 'Сравнить версии' }).click();
    await page.locator('.history-comparison-controls').waitFor();
    await page.getByLabel('Версия карты').selectOption('BG_FIXTURE_1_G');
    await page.waitForFunction(() =>
      document.querySelector('.history-timeline pre')?.textContent.includes('BG_FIXTURE_1_G'),
    );
    equal(await page.locator('.history-comparison-controls').count(), 1, 'comparison kept on variant switch');
    checks.variantKeepsCompare = true;

    // ---- the source of the BG history is kept --------------------------------------------------
    await openHistory('BG_FIXTURE_1');
    await page.locator('.history-feed').waitFor();
    await page.getByLabel('Источник истории').selectOption('legacy');
    await page.waitForFunction(
      () => !document.querySelector('[role=status]')?.textContent.includes('Загружаем'),
    );
    ensure(
      requests.some(item => item.card === 'BG_FIXTURE_1' && item.legacy === '1'),
      'legacy source requested',
    );
    await page.getByLabel('Источник истории').selectOption('catalog');
    await page.locator('.history-feed').waitFor();
    checks.legacySource = true;

    equal(pageErrors.length, 0, 'uncaught errors: ' + pageErrors.join('; '));
    ensure(
      consoleErrors.every(text => /Failed to load resource|net::ERR/.test(text)),
      'console errors: ' + consoleErrors.join('; '),
    );
    checks.noErrors = true;
    await page.evaluate(value => {
      window.historyQaResults = value;
    }, checks);
    return checks;
  } catch (error) {
    throw Error('after ' + (Object.keys(checks).pop() || 'start') + ': ' + error.message);
  }
}

if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir, readFile } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-card-history-browser';
  await mkdir(output, { recursive: true });
  const fixtures = {};
  for (const [key, name] of [
    ['eight', 'eight'],
    ['single', 'single'],
    ['paged1', 'paged-1'],
    ['paged2', 'paged-2'],
  ])
    fixtures[key] = JSON.parse(
      await readFile(new URL(`./fixtures/card-history-${name}.json`, import.meta.url), 'utf8'),
    );
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = 'card-history';
  const command = (...args) => {
    const result = spawnSync(cli, ['-s=' + session, ...args], { encoding: 'utf8' });
    if (result.status !== 0) throw Error(result.stdout + '\n' + result.stderr);
    return result.stdout;
  };
  try {
    command('open', 'about:blank');
    const code = `async page => {
      await page.context().addCookies([{name:'koloda_admin',value:'fixture-session',url:${JSON.stringify(origin)}}]);
      await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)},${JSON.stringify(fixtures)});
    }`;
    command('run-code', code);
    console.log(command('eval', '() => window.historyQaResults'));
  } finally {
    command('close');
  }
}
