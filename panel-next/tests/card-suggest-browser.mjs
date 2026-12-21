// Browser scenario for the card-name suggestions of «Статистика карты» (E25 S9). Needs a running panel on the
// local fixture (see README): PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/card-suggest-browser.mjs
// The public card-catalog API is answered by `page.route`; nothing leaves the machine.
// The playwright-cli `run-code` sandbox has no URL, URLSearchParams, Buffer or setTimeout: this function uses
// only `page` methods, plain string parsing and JSON.
export default async function verify(page, root, output) {
  const checks = {};
  try {
    const pageErrors = [];
    const consoleErrors = [];
    const aborted = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    page.on('requestfailed', request => {
      if (request.url().includes('/api/v1/card-catalog')) aborted.push(request.url());
    });
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };

    // ---- the fake public API ------------------------------------------------------------------
    const requests = []; // { q, cookie }
    const behaviour = { fail: false, delay: 0 };
    const card = (ru, en, set) => ({
      card_id: set + '_' + en.replace(/\W/g, ''),
      name: { ru, en },
      card_set: set,
      mana_cost: 2,
      card_type: { slug: 'MINION' },
      images: { card: '/uploads/test-card.svg' },
    });
    const catalog = [
      ['Маг крови Талнос', 'Bloodmage Thalnos', ['CORE', 'EXPERT1', 'VANILLA']],
      ['Талисман бури', 'Storm Talisman', ['CORE']],
      ['Огненный шар', 'Fireball', ['CORE']],
    ];
    await page.context().route('**/uploads/test-card.svg', route =>
      route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#888"/></svg>',
      }),
    );
    await page.context().route('**/api/v1/card-catalog**', async route => {
      const request = route.request();
      const href = request.url();
      const q = decodeURIComponent((/[?&]q=([^&]*)/.exec(href) || [])[1] || '').toLowerCase();
      const headers = await request.allHeaders();
      requests.push({ q, cookie: headers.cookie || '', url: href.slice(href.indexOf('/api/v1/')) });
      if (behaviour.delay) await page.waitForTimeout(behaviour.delay);
      if (behaviour.fail) return route.fulfill({ status: 500, contentType: 'application/json', body: '{}' });
      const data = catalog
        .filter(([ru, en]) => ru.toLowerCase().includes(q) || en.toLowerCase().includes(q))
        .flatMap(([ru, en, sets]) => sets.map(set => card(ru, en, set)));
      return route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({ data, pagination: { total: data.length } }),
      });
    });

    // ---- helpers ------------------------------------------------------------------------------
    const open = async (query, width = 1440) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(root + '/?action=analytics&stats=' + query);
      await page.getByRole('heading', { level: 1 }).waitFor();
      await page.locator('.stats-body[data-busy="false"], .empty').first().waitFor();
    };
    const field = () => page.getByRole('combobox', { name: 'Карта', exact: true });
    const options = () => page.getByRole('option');
    const urlName = () =>
      decodeURIComponent(((/[?&]card_name=([^&]*)/.exec(page.url()) || [])[1] || '').split('+').join(' '));
    const wasCardOpened = async name => {
      await page.waitForFunction(
        expected =>
          decodeURIComponent(
            ((/[?&]card_name=([^&]*)/.exec(location.search) || [])[1] || '').split('+').join(' '),
          ) === expected,
        name,
      );
      await page.locator('.analytics-main tbody tr').first().waitFor();
    };

    // 1. The empty page: a combobox with a name, a hint and examples that open a card.
    await open('card');
    await field().waitFor();
    ensure((await field().getAttribute('aria-expanded')) === 'false', 'The list is open on an empty field');
    ensure((await page.locator('.stats-examples a').count()) >= 3, 'No examples on the empty page');
    ensure(
      (await page.locator('.stats-examples').innerText()).includes('от двух букв'),
      'No hint on the empty page',
    );
    checks.emptyPage = true;

    // 2. Under two characters: no request.
    await field().click();
    await field().pressSequentially('т', { delay: 30 });
    await page.waitForTimeout(500);
    ensure(requests.length === 0, 'A request for one character: ' + requests.length);
    ensure((await options().count()) === 0, 'Options for one character');
    checks.noRequestUnderTwo = true;

    // 3. «тал»: one request per typing pause, the list within 500 ms of the last key, one option per name.
    await field().pressSequentially('ал', { delay: 40 });
    const typedAt = Date.now();
    await options().first().waitFor();
    const took = Date.now() - typedAt;
    ensure(took <= 500, 'The list took ' + took + ' ms');
    ensure(requests.length === 1, 'Requests for one burst: ' + requests.length);
    ensure(requests[0].cookie === '', 'The request carries a cookie: ' + requests[0].cookie);
    ensure(
      requests[0].url.includes('/api/v1/card-catalog?') && requests[0].q === 'тал',
      'Request: ' + requests[0].url,
    );
    const texts = await options().allInnerTexts();
    ensure(texts.length === 2, 'Options: ' + JSON.stringify(texts));
    ensure(
      texts[0].includes('Маг крови Талнос') && texts[0].includes('Bloodmage Thalnos'),
      'Option: ' + texts[0],
    );
    ensure(
      texts.filter(text => text.includes('Маг крови Талнос')).length === 1,
      'The same name three times: ' + JSON.stringify(texts),
    );
    ensure((await field().getAttribute('aria-expanded')) === 'true', 'aria-expanded is not true');
    ensure((await page.getByRole('listbox').count()) === 1, 'No listbox');
    const say = await page.getByRole('status').filter({ hasText: 'Доступно' }).innerText();
    ensure(say.includes('Доступно 2 подсказки'), 'Announcement: ' + say);
    await page.screenshot({ path: output + '/suggest-open.png' });
    checks.suggestionsOnType = true;

    // 4. Keyboard: arrows move the active option, Enter opens the card, focus stays on the field.
    await field().press('ArrowDown');
    const first = await field().getAttribute('aria-activedescendant');
    ensure(
      first && (await page.locator('#' + first).getAttribute('aria-selected')) === 'true',
      'No active option',
    );
    await field().press('ArrowDown');
    ensure((await field().getAttribute('aria-activedescendant')) !== first, 'The arrow did not move');
    await field().press('ArrowUp');
    ensure((await field().getAttribute('aria-activedescendant')) === first, 'ArrowUp did not come back');
    await field().press('Enter');
    await wasCardOpened('Маг крови Талнос');
    ensure(
      (await field().inputValue()) === 'Маг крови Талнос',
      'The field after Enter: ' + (await field().inputValue()),
    );
    ensure((await options().count()) === 0, 'The list stays open after a choice');
    checks.keyboardChoice = true;

    // 5. Escape closes the list; the typed text stays.
    await field().fill('');
    await field().pressSequentially('огн', { delay: 30 });
    await options().first().waitFor();
    await field().press('Escape');
    ensure((await options().count()) === 0, 'Escape did not close the list');
    ensure((await field().inputValue()) === 'огн', 'Escape changed the text');
    checks.escape = true;

    // 6. «bloodm» (Latin) finds the same card; a click chooses it.
    await field().fill('');
    await field().pressSequentially('bloodm', { delay: 30 });
    await options().first().waitFor();
    ensure((await options().count()) === 1, 'bloodm: ' + (await options().count()));
    await options().first().click();
    await wasCardOpened('Маг крови Талнос');
    ensure(urlName() === 'Маг крови Талнос', 'URL name: ' + urlName());
    checks.latinAndMouse = true;

    // 7. A stale request is aborted: type, keep typing while the first answer is still pending.
    requests.length = 0;
    aborted.length = 0;
    behaviour.delay = 400;
    await field().fill('');
    await field().pressSequentially('та', { delay: 20 });
    await page.waitForFunction(() => true);
    while (requests.length < 1) await page.waitForTimeout(20);
    await field().pressSequentially('л', { delay: 20 });
    await options().first().waitFor();
    behaviour.delay = 0;
    ensure(requests.length === 2, 'Requests with a retype: ' + requests.length);
    ensure(aborted.length >= 1, 'The stale request was not aborted');
    ensure((await options().first().innerText()).includes('Талнос'), 'The stale answer won');
    checks.staleAborted = true;

    // 8. Every request went without a cookie.
    ensure(
      requests.every(request => request.cookie === ''),
      'A request with a cookie',
    );
    checks.noCookie = true;

    // 9. A failing API: no list, no page errors, the old field works (type + Enter).
    await open('card');
    behaviour.fail = true;
    const before = consoleErrors.length;
    await field().click();
    await field().pressSequentially('тал', { delay: 30 });
    await page.waitForTimeout(600);
    ensure((await options().count()) === 0, 'Options after a 500');
    await field().fill('Тестовая карта');
    await field().press('Enter');
    await wasCardOpened('Тестовая карта');
    ensure(pageErrors.length === 0, 'Page errors: ' + pageErrors.join('; '));
    const fresh = consoleErrors.slice(before).filter(text => !/Failed to load resource.*500/.test(text));
    ensure(fresh.length === 0, 'Console errors: ' + fresh.join('; '));
    behaviour.fail = false;
    checks.failureKeepsField = true;

    // 10. An example opens its card.
    await open('card');
    await page.getByRole('link', { name: 'Огненный шар', exact: true }).click();
    await wasCardOpened('Огненный шар');
    checks.exampleLink = true;

    // 11. 390 px: the open list does not widen the page.
    await open('card', 390);
    await page.getByRole('button', { name: 'Фильтры', exact: true }).click();
    await field().click();
    await field().pressSequentially('тал', { delay: 30 });
    await options().first().waitFor();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    ensure(overflow <= 0, 'Horizontal scroll at 390: ' + overflow);
    await page.screenshot({ path: output + '/suggest-390.png' });
    checks.narrow = true;

    ensure(pageErrors.length === 0, 'Page errors: ' + pageErrors.join('; '));
    return checks;
  } catch (error) {
    // Names the last passed check: a failure inside a run-code script has no stack of its own.
    throw Error('after ' + (Object.keys(checks).pop() || 'start') + ': ' + error.message);
  }
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4182';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-card-suggest-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = 'card-suggest';
  const command = (...args) => {
    const result = spawnSync(cli, ['-s=' + session, ...args], { encoding: 'utf8' });
    if (result.status !== 0) throw Error(result.stdout + '\n' + result.stderr);
    return result.stdout;
  };
  try {
    command('open', 'about:blank');
    const code = `async page => {
      await page.context().addCookies([{name:'koloda_admin',value:'fixture-session',url:${JSON.stringify(origin)}}]);
      await page.route('https://**',route=>route.abort());
      return JSON.stringify(await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)}));
    }`;
    console.log(command('run-code', code));
  } finally {
    command('close');
  }
}
