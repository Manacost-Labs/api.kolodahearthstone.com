// Browser scenario for «Найти карту» on the Overview (E26 S1a): one search over every catalogue section.
// Needs a running panel on the local fixture (see README):
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/card-search-browser.mjs
// The 502 case is simulated by `page.route`; nothing leaves the machine. The playwright-cli `run-code` sandbox
// has no URL, URLSearchParams, Buffer or setTimeout: this function uses only `page` methods and plain strings.
export default async function verify(page, root, output) {
  const checks = {};
  try {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    const searches = []; // card_search requests of the bridge
    const behaviour = { fail: false };
    await page.route('**/api/panel?**', async route => {
      const href = route.request().url();
      if (!href.includes('action=card_search')) return route.continue();
      searches.push(decodeURIComponent((/[?&]q=([^&]*)/.exec(href) || [])[1] || ''));
      if (behaviour.fail)
        return route.fulfill({
          status: 502,
          contentType: 'application/json',
          body: '{"ok":false,"message":"fixture 502"}',
        });
      return route.continue();
    });
    await page.route('https://api.kolodahearthstone.com/uploads/**', route =>
      route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#888"/></svg>',
      }),
    );

    const open = async (width = 1440) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(root + '/');
      await page.getByRole('heading', { level: 1, name: 'Обзор' }).waitFor();
      await field().waitFor();
    };
    const field = () => page.getByRole('combobox', { name: 'Найти карту', exact: true });
    const options = () => page.getByRole('option');
    const type = async text => {
      await field().click();
      await field().fill('');
      await field().pressSequentially(text, { delay: 25 });
    };
    const params = () => (page.url().split('?')[1] || '').split('#')[0];
    const overflow = () =>
      page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

    // 1. The Overview: the field has no «Раздел» list, the sections stay as links below.
    await open();
    ensure(
      (await page.getByRole('combobox', { name: 'Раздел' }).count()) === 0,
      'The «Раздел» list is still there',
    );
    ensure((await page.locator('.stats-home__links a').count()) >= 8, 'The section links are gone');
    ensure((await field().getAttribute('aria-expanded')) === 'false', 'The list is open on an empty field');
    checks.noSectionList = true;

    // 2. Under two characters: no request.
    await type('м');
    await page.waitForTimeout(500);
    ensure(searches.length === 0, 'A request for one character: ' + searches.length);
    checks.noRequestUnderTwo = true;

    // 3. A Standard / Wild card without choosing a section: found with its section; Enter opens it.
    await type('МАТРИАРХ');
    await options().first().waitFor();
    const group = page.getByRole('group', { name: /Стандарт\/Вольный/ });
    ensure((await group.count()) === 1, 'No «Стандарт/Вольный» group');
    ensure((await group.innerText()).includes('МАТРИАРХ'), 'The card is not in its group');
    ensure((await field().getAttribute('aria-expanded')) === 'true', 'aria-expanded is not true');
    ensure(
      (await page.getByRole('status').filter({ hasText: 'Найдено' }).innerText()).includes(
        'Найдено: 1 карта в 1 разделе',
      ),
      'Announcement',
    );
    await page.screenshot({ path: output + '/card-search-1440.png' });
    await field().press('Enter');
    await page.waitForFunction(
      () => location.search.includes('card_type=constructed') && location.search.includes('card=BE_036'),
    );
    ensure(
      params().includes('card_type=constructed') && params().includes('card=BE_036'),
      'URL: ' + page.url(),
    );
    checks.constructedCardByName = true;

    // 4. A Battlegrounds card: the section is «Поля сражений»; no card_type in the address.
    await open();
    await type('Приливный');
    await options().first().waitFor();
    ensure(
      (await page.getByRole('group', { name: /Поля сражений/ }).count()) === 1,
      'No «Поля сражений» group',
    );
    await options().first().click();
    await page.waitForFunction(() => location.search.includes('card=BG_FIXTURE_'));
    ensure(!params().includes('card_type='), 'card_type in the Battlegrounds address: ' + params());
    checks.battlegroundsCard = true;

    // 5. DBF and card_id find the same card.
    for (const query of ['128132', 'BE_036']) {
      await open();
      await type(query);
      await options().first().waitFor();
      const texts = await options().allInnerTexts();
      ensure(texts[0].includes('МАТРИАРХ'), query + ': ' + JSON.stringify(texts));
      await field().press('Enter'); // one card: straight to it
      await page.waitForFunction(() => location.search.includes('card=BE_036'));
    }
    checks.byDbfAndId = true;

    // 6. Nonsense: «не найдена ни в одном разделе», not «Нет записей».
    await open();
    await type('zzzz');
    await page.getByText('не найдена ни в одном разделе').first().waitFor();
    ensure((await page.getByText('Нет записей').count()) === 0, '«Нет записей» on the Overview');
    ensure((await field().getAttribute('aria-expanded')) === 'false', 'aria-expanded on an empty answer');
    checks.nothingFound = true;

    // 7. One name in two sections: both groups, a link to the whole section, keyboard.
    await open();
    await type('мурлок');
    await options().first().waitFor();
    ensure(
      (await page.getByRole('group').count()) === 2,
      'Groups for «мурлок»: ' + (await page.getByRole('group').count()),
    );
    const heads = await page.locator('.home-search__group-head').allInnerTexts();
    ensure(
      heads.some(text => /поля сражений/i.test(text)) && heads.some(text => /герой/i.test(text)),
      'Heads: ' + heads,
    );
    const all = page.getByRole('option', { name: /Все \d+ в разделе «Герой»/ });
    ensure((await all.count()) === 1, 'No link to the whole section');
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
    await field().press('Escape');
    ensure((await options().count()) === 0, 'Escape did not close the list');
    ensure((await field().inputValue()) === 'мурлок', 'Escape changed the text');
    await field().press('ArrowDown');
    await all.click();
    await page.waitForFunction(
      () => location.search.includes('card_type=hero') && location.search.includes('q='),
    );
    checks.twoSections = true;

    // 8. A failing search: «Поиск не ответил» and a working «Повторить».
    await open();
    behaviour.fail = true;
    await type('МАТРИАРХ');
    await page.getByText('Поиск не ответил').waitFor();
    ensure((await options().count()) === 0, 'Options after a 502');
    behaviour.fail = false;
    await page.getByRole('button', { name: 'Повторить' }).click();
    await options().first().waitFor();
    ensure((await page.getByText('Поиск не ответил').count()) === 0, 'The error stays after a retry');
    checks.errorAndRetry = true;

    // 9. 390 px: the list fits the screen, the page does not scroll sideways; the on-screen keyboard is not needed to read it.
    await open(390);
    await type('мурлок');
    await options().first().waitFor();
    ensure((await overflow()) <= 0, 'Horizontal scroll at 390: ' + (await overflow()));
    const box = await page.locator('.home-search__popup').boundingBox();
    ensure(
      box && box.x >= 0 && box.x + box.width <= 390,
      'The list does not fit 390 px: ' + JSON.stringify(box),
    );
    const wide = await page
      .locator('.home-search__option')
      .evaluateAll(items => items.filter(item => item.scrollWidth > item.clientWidth + 1).length);
    ensure(wide === 0, 'Rows wider than the list: ' + wide);
    await page.screenshot({ path: output + '/card-search-390.png' });
    await options().first().click();
    await page.waitForFunction(() => location.search.includes('card='));
    checks.narrow = true;

    ensure(pageErrors.length === 0, 'Page errors: ' + pageErrors.join('; '));
    return checks;
  } catch (error) {
    // Names the last passed check: a failure inside a run-code script has no stack of its own.
    throw Error('after ' + (Object.keys(checks).pop() || 'start') + ': ' + error.message);
  }
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests except the stubbed images.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-card-search-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'card-search';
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
