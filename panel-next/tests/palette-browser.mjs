// Browser scenario for Ctrl+K (E26 S2): synonyms, «Расходы»/«Запуски», cards of every section, no accidental
// «Добавить карту», fallback rows, 390 px. Needs a running panel on the local fixture (see README):
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/palette-browser.mjs
// The playwright-cli `run-code` sandbox has no URL, URLSearchParams, Buffer or setTimeout: this function uses only
// `page` methods and plain strings.
export default async function verify(page, root, output) {
  const checks = {};
  try {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    await page.route('https://api.kolodahearthstone.com/uploads/**', route =>
      route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#888"/></svg>',
      }),
    );
    // `slow` delays every card_search by 1.5 s, `fail-first` answers 502 to the query «МАТРИ» only.
    const behaviour = { mode: 'pass' };
    await page.route(/action=card_search/, async route => {
      const url = decodeURIComponent(route.request().url());
      if (behaviour.mode === 'fail-first' && url.includes('q=МАТРИ&'))
        return route.fulfill({ status: 502, contentType: 'application/json', body: '{"ok":false}' });
      if (behaviour.mode === 'slow') await page.waitForTimeout(1500);
      return route.continue();
    });
    const dialog = () => page.getByRole('dialog', { name: 'Быстрый переход' });
    const field = () => dialog().getByRole('combobox');
    const options = () => dialog().getByRole('option');
    const open = async (path = '/', width = 1440) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(root + path);
      await page.getByRole('heading', { level: 1 }).first().waitFor();
      await page.keyboard.press('Control+k');
      await dialog().waitFor();
      await field().waitFor();
    };
    const type = async text => {
      await field().fill('');
      await field().pressSequentially(text, { delay: 20 });
    };
    const search = () => page.url().split('?')[1] || '';
    const overflow = () =>
      page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const firstLabel = async () => (await options().first().locator('strong').innerText()).trim();

    // 1. Synonyms: the first row is the place; Enter opens it.
    for (const [word, label, target] of [
      ['расход', 'Расходы', 'tab=costs'],
      ['стоим', 'Расходы', 'tab=costs'],
      ['деньги', 'Расходы', 'tab=costs'],
      ['запуски', 'Запуски', 'tab=runs'],
      ['ошибки', 'Запуски', 'tab=runs'],
      ['токен', 'API-токены', 'action=api_tokens'],
    ]) {
      await open();
      await type(word);
      await options().first().waitFor();
      ensure((await firstLabel()) === label, word + ' → ' + (await firstLabel()));
      if (word === 'расход') await page.screenshot({ path: output + '/ctrlk-costs-1440.png' });
      await field().press('Enter');
      await page.waitForFunction(t => location.search.includes(t), target);
      checks['synonym:' + word] = true;
    }

    // 2. A card of any section: a row with the section's name; one match → Enter opens the card.
    await open();
    await type('МАТРИАРХ');
    await dialog()
      .getByRole('option', { name: /МАТРИАРХ.*Стандарт\/Вольный/s })
      .waitFor();
    await page.screenshot({ path: output + '/ctrlk-card-1440.png' });
    await field().press('Enter');
    await page.waitForFunction(
      () => location.search.includes('card_type=constructed') && location.search.includes('card=BE_036'),
    );
    checks.constructedCard = true;
    await open('/?action=sources');
    await type('BG_FIXTURE_6');
    await dialog()
      .getByRole('option', { name: /Поля сражений · BG_FIXTURE_6/ })
      .waitFor();
    await field().press('Enter');
    await page.waitForFunction(() => location.search.includes('card=BG_FIXTURE_6'));
    ensure(!search().includes('card_type='), 'card_type in the Battlegrounds address: ' + search());
    checks.battlegroundsCard = true;

    // 3. Enter typed at once, before the answer: waits for the cards instead of opening the catalogue search.
    await open();
    await field().fill('МАТРИАРХ');
    await field().press('Enter');
    await page.waitForFunction(() => location.search.includes('card=BE_036'));
    checks.enterBeforeAnswer = true;

    // 4. Empty palette + Enter: nothing opens, the address stays.
    await open('/?action=sources&tab=runs');
    const before = page.url();
    await field().press('Enter');
    await page.waitForTimeout(400);
    ensure(page.url() === before, 'Empty Enter changed the address: ' + page.url());
    ensure(!page.url().includes('action=new'), 'action=new');
    ensure((await dialog().count()) === 1, 'Empty Enter closed the palette');
    const quick = await dialog()
      .getByRole('group', { name: 'Быстрые действия' })
      .locator('strong')
      .allInnerTexts();
    ensure(quick.at(-1) === 'Добавить карту', 'Add card is not last: ' + quick);
    await page.screenshot({ path: output + '/ctrlk-empty-1440.png' });
    checks.emptyEnter = true;

    // 5. A name that is no card: «Eternus» → a row for the Battlegrounds heroes with this search.
    await open();
    await type('Eternus');
    const row = dialog().getByRole('option', { name: /Найти «Eternus» среди героев БГ/ });
    await row.waitFor();
    ensure(
      (await dialog()
        .getByRole('option', { name: /Найти «Eternus» в архетипах/ })
        .count()) === 1,
      'No row «в архетипах»',
    );
    await row.click();
    await page.waitForFunction(
      () => location.search.includes('stats=bg_heroes') && location.search.includes('rows_q=Eternus'),
    );
    checks.heroesFallback = true;

    // 6. One emoji is one character: no request, no error; two are searched.
    await open();
    const requests = [];
    page.on('request', request => {
      if (request.url().includes('action=card_search')) requests.push(request.url());
    });
    await type('😀');
    await page.waitForTimeout(500);
    ensure(requests.length === 0, 'A request for one emoji: ' + requests.length);
    ensure(
      (await dialog().getByText('Не удалось выполнить поиск карт').count()) === 0,
      'Error for one emoji',
    );
    await type('😀😀');
    await page.waitForTimeout(600);
    ensure(requests.length === 1, 'No request for two emoji: ' + requests.length);
    checks.emojiLength = true;

    // 8. Enter before the answer, then the text is cleared: the old Enter must not fire later.
    behaviour.mode = 'slow';
    await open('/?action=sources&tab=runs');
    const waiting = page.url();
    await field().fill('МАТРИАРХ');
    await field().press('Enter');
    await page.waitForTimeout(100);
    await field().fill('');
    await page.waitForTimeout(2300);
    ensure(page.url() === waiting, 'A stale Enter fired after the text was cleared: ' + page.url());
    ensure((await dialog().count()) === 1, 'The palette closed after the text was cleared');
    checks.staleEnterCleared = true;

    // 9. A row chosen with the arrows before the answer is the row Enter opens.
    await open('/?action=sources&tab=runs');
    await field().fill('МАТРИАРХ');
    await field().press('ArrowDown');
    await field().press('ArrowDown');
    const chosen = (await dialog().locator('[role=option][aria-selected=true]').getAttribute('href')) || '';
    await field().press('Enter');
    await page.waitForTimeout(2300);
    ensure(
      chosen !== '' && page.url().endsWith(chosen),
      'Enter did not open the chosen row: ' + chosen + ' → ' + page.url(),
    );
    checks.arrowChoiceKept = true;

    // 9b. Enter, then the arrows while the cards load: the arrows cancel the deferred Enter.
    await open('/?action=sources&tab=runs');
    const still = page.url();
    await field().fill('МАТРИАРХ');
    await field().press('Enter');
    await field().press('ArrowDown');
    await field().press('ArrowDown');
    await page.waitForTimeout(2300);
    ensure(page.url() === still, 'A row opened by itself after Enter and the arrows: ' + page.url());
    ensure((await dialog().count()) === 1, 'The palette closed after Enter and the arrows');
    checks.arrowsCancelEnter = true;

    // 10. An error of an older text does not end the wait for the new one.
    behaviour.mode = 'fail-first';
    await open('/?action=sources&tab=runs');
    await field().fill('МАТРИ');
    await dialog().getByText('Не удалось выполнить поиск карт').waitFor();
    await field().fill('МАТРИАРХ');
    await field().press('Enter');
    await page.waitForFunction(() => location.search.includes('card=BE_036'));
    checks.staleErrorIgnored = true;
    behaviour.mode = 'pass';

    // 11. A paste over 100 characters is cut to 100: the wait ends.
    await open();
    await field().fill('я'.repeat(150));
    ensure((await field().inputValue()).length === 100, 'The field is not cut to 100 characters');
    checks.maxLength = true;

    // 7. 390 px: full width, no sideways scroll, no cut rows.
    await open('/', 390);
    await type('мурлок');
    await options().first().waitFor();
    await page.waitForTimeout(300);
    ensure((await overflow()) <= 0, 'Horizontal scroll at 390: ' + (await overflow()));
    const box = await page.locator('.palette').boundingBox();
    ensure(
      box && box.x >= 0 && box.x + box.width <= 390 && box.width >= 340,
      'Palette box: ' + JSON.stringify(box),
    );
    const cut = await options().evaluateAll(
      items => items.filter(item => item.scrollWidth > item.clientWidth + 1).length,
    );
    ensure(cut === 0, 'Cut rows: ' + cut);
    await page.screenshot({ path: output + '/ctrlk-card-390.png' });
    await type('расход');
    await options().first().waitFor();
    await page.screenshot({ path: output + '/ctrlk-costs-390.png' });
    checks.narrow = true;

    ensure(pageErrors.length === 0, 'Page errors: ' + pageErrors.join('; '));
    return checks;
  } catch (error) {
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
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-palette-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'palette';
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
