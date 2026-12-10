// «Обзор» (#110, #199, #234): four mode cards, «Сбор данных», «Каталог карт»; one click into a mode, the catalogue and the sources; a failing module stays in its own card or block.
// The fixture variant (PANEL_FIXTURE_SOURCES=usage-off | hsreplay-17, see fixtures/analytics-data.mjs) is read from the page:
// with accounting the KPI are numbers, without it «нет данных»; 17 stale HSReplay sources are one group line.
// Runs like stats-browser.mjs: PANEL_TEST_ORIGIN=http://127.0.0.1:4180 PANEL_FIXTURE_ORIGIN=http://127.0.0.1:18768 node tests/stats-home-browser.mjs
export default async function verify(page, root, fixture) {
  const checks = {};
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  const card = key => page.locator(`.stats-home__card[data-card="${key}"]`);
  const open = async (width = 1440) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(root + '/?action=analytics');
    await page.getByRole('heading', { level: 1, name: 'Обзор' }).waitFor();
    // The blocks stream in one by one: wait until every placeholder has been replaced by its finished block.
    await page.locator('.stats-home__card').first().waitFor();
    await page.waitForFunction(
      () =>
        document.querySelectorAll('.stats-home__card').length === 4 &&
        !!document.querySelector('[data-block="sources"] h2') &&
        !document.querySelector('[data-skeleton]'),
    );
  };
  const fail = modules => page.request.get(fixture + '/test/fail?modules=' + modules.join(','));

  // 1. Four cards, each with a date and three rows; 2×2 on the desktop.
  await open(1440);
  ensure((await page.locator('.stats-home__card').count()) === 4, 'Four cards');
  for (const key of ['standard', 'wild', 'bg', 'arena']) {
    const text = await card(key).innerText();
    ensure(
      /Данные: (только что|вчера|\d+ (мин|ч|дн\.|мес\.|г\.) назад)/u.test(text),
      key + ': no data date: ' + text,
    );
    const title = (await card(key).locator('time').first().getAttribute('title')) || '';
    ensure(/^19 нояб\.? 2026 г\., 11:00 UTC$/u.test(title), key + ': fixture date in the tooltip: ' + title);
    ensure((await card(key).locator('.stats-home__row').count()) === 3, key + ': not three rows');
    ensure(!/NaN|undefined/.test(text), key + ': broken number');
  }
  // Every tile says which slice it shows and names its two columns (#234).
  for (const [key, slice, first, second] of [
    ['standard', 'Легенда · 24 часа · от 100 игр', 'Доля', 'Винрейт'],
    ['wild', 'Легенда · 24 часа · от 100 игр', 'Доля', 'Винрейт'],
    ['bg', 'Соло · Лучшие 50 %', 'Выбор', 'Ср. место'],
    ['arena', 'классы по частоте выбора', 'Выбор', 'Винрейт'],
  ]) {
    const text = await card(key).innerText();
    ensure(text.includes(slice), key + ': no slice «' + slice + '»: ' + text);
    const cols = await card(key).locator('.stats-home__cols span').allInnerTexts();
    ensure(cols.join('|') === first + '|' + second, key + ': column headers ' + cols);
    ensure(!/Доля · винрейт|Выбор · среднее место/.test(text), key + ': the old legend is back');
  }
  checks.sliceAndColumns = true;
  // The tile link's accessible name keeps the leaders: an aria-label on the list used to replace them (#245 review).
  for (const key of ['standard', 'wild', 'bg', 'arena']) {
    const leader = (await card(key).locator('.stats-home__name b').first().innerText()).trim();
    const named = card(key).and(page.getByRole('link', { name: leader }));
    ensure((await named.count()) === 1, key + ': leader «' + leader + '» is missing from the tile link name');
  }
  checks.tileLinkName = true;
  const boxes = await page
    .locator('.stats-home__card')
    .evaluateAll(items =>
      items.map(item => item.getBoundingClientRect()).map(({ x, y }) => [Math.round(x), Math.round(y)]),
    );
  ensure(
    boxes[0][1] === boxes[1][1] && boxes[2][1] === boxes[3][1] && boxes[2][1] > boxes[0][1],
    '2×2 grid: ' + boxes,
  );
  ensure(boxes[0][0] === boxes[2][0] && boxes[1][0] > boxes[0][0], '2×2 columns: ' + boxes);
  // Numbers stay on one line: a row is as tall as its grid says (min 48 px, two name lines at most).
  const tall = await page
    .locator('.stats-home__row')
    .evaluateAll(rows => rows.filter(row => row.getBoundingClientRect().height > 70).length);
  ensure(tall === 0, 'A row wrapped');
  ensure((await card('standard').locator('img').count()) === 3, 'Class icons in Standard');
  ensure((await card('bg').locator('img').count()) === 0, 'Battlegrounds heroes have no class icon');
  checks.fourCards = true;

  // 2. From the entrance to the mode: the menu item, then a card: no more than three clicks.
  await page.goto(root + '/?action=list');
  const sidebar = page.getByRole('navigation', { name: 'Разделы панели' });
  await sidebar.getByRole('button', { name: 'Статистика', exact: true }).click(); // 1
  await sidebar.getByRole('link', { name: 'Обзор', exact: true }).click(); // 2
  await page.getByRole('heading', { level: 1, name: 'Обзор' }).waitFor();
  await card('wild').click(); // 3
  await page.waitForFunction(
    () => location.search.includes('stats=meta') && location.search.includes('format=wild'),
  );
  await page.getByRole('heading', { level: 1, name: 'Мета: Стандарт и Вольный' }).waitFor();
  const format = page.getByRole('combobox', { name: 'Формат', exact: true });
  await format.waitFor();
  ensure(
    /Вольный|Wild/.test(await format.innerText()),
    'The meta page does not show the Wild format: ' + (await format.innerText()),
  );
  checks.threeClicks = true;
  for (const [key, query, heading] of [
    ['standard', 'stats=meta', 'Мета: Стандарт и Вольный'],
    ['bg', 'stats=bg_heroes', null],
    ['arena', 'stats=arena', null],
  ]) {
    await open(1440);
    await card(key).click();
    await page.waitForFunction(q => location.search.includes(q), query);
    await page.getByRole('heading', { level: 1 }).waitFor();
    if (heading) await page.getByRole('heading', { level: 1, name: heading }).waitFor();
  }
  checks.cardsOpenModes = true;

  // 3. Tab reaches the four cards in order with a visible focus.
  await open(1440);
  await page.locator('#panel-main').evaluate(main => main.querySelector('.stats-home__card')?.focus());
  const focused = [];
  for (let i = 0; i < 4; i++) {
    focused.push(await page.evaluate(() => document.activeElement?.getAttribute('data-card')));
    await page.keyboard.press('Tab');
  }
  ensure(
    JSON.stringify(focused) === JSON.stringify(['standard', 'wild', 'bg', 'arena']),
    'Tab order: ' + focused,
  );
  checks.keyboard = true;

  // 4. One module fails: its card says so, the other three work, the link stays.
  await fail(['bg_heroes']);
  try {
    await open(1440);
    const failed = card('bg');
    await failed.getByRole('status').waitFor();
    ensure(/Не удалось загрузить/.test(await failed.innerText()), 'Error text on the card');
    ensure(
      (await failed.getAttribute('href')).includes('stats=bg_heroes'),
      'The failed card is still a link',
    );
    for (const key of ['standard', 'wild', 'arena'])
      ensure((await card(key).locator('.stats-home__row').count()) === 3, key + ' lost its rows');
    ensure(
      (await page.locator('#panel-main [role="alert"]').count()) === 0,
      'A page-level alert for a card error',
    );
    checks.oneFailure = true;
  } finally {
    await fail([]);
  }

  // 4b. «Сбор данных» and «Каталог карт»: numbers, one click to sources and the catalogue, a card search.
  await open(1440);
  const sourcesBlock = page.getByRole('region', { name: 'Сбор данных' });
  const sourcesText = await sourcesBlock.innerText();
  const noUsage = /Расход за 30 дней\s+нет данных/.test(sourcesText);
  const grouped = (await sourcesBlock.locator('[data-group]').count()) > 0;
  const attention = grouped ? 23 : 8;
  const total = grouped ? 29 : 14;
  for (const expected of [
    /Работают\s+4/,
    new RegExp('Требуют внимания\\s+' + attention),
    noUsage
      ? /Расход за 30 дней\s+нет данных\s+учёт расходов не подключён/u
      : /Расход за 30 дней\s+\$\d+\.\d\d/,
    noUsage ? /Объём данных\s+нет данных\s+объём ещё не измерен/u : /Объём данных\s+873,3 МБ/,
  ])
    ensure(expected.test(sourcesText), 'Sources KPI ' + expected + ': ' + sourcesText);
  if (noUsage) {
    // R2: an unknown figure is never a zero.
    ensure(
      !/\$0\.00|0 запросов|0 Б/.test(await page.locator('#panel-main').innerText()),
      'A zero for an unknown figure',
    );
    await sourcesBlock.getByRole('link', { name: 'Расходы', exact: true }).waitFor();
    await sourcesBlock.getByRole('link', { name: 'Источники', exact: true }).waitFor();
    checks.unknownIsNotZero = true;
  } else checks.knownFigures = true;
  // Every line says why and how long ago, in words; nothing like «— · —».
  const lines = await sourcesBlock
    .locator('.stats-home__issue')
    .evaluateAll(items => items.map(item => item.innerText));
  ensure(lines.length >= 1 && lines.length <= 5, 'Lines that need attention: ' + lines.length);
  for (const line of lines) {
    ensure(
      /данных ещё нет|не обновлялось|ошибкой|ждём|предварительные|самый давний|обновлялось|устарели/.test(
        line,
      ),
      'A line without a reason: ' + line,
    );
    ensure(!/— · —|NaN|undefined/.test(line), 'A broken line: ' + line);
  }
  ensure(!/— · —/.test(sourcesText), 'A dash pair in the block');
  if (grouped) {
    const group = sourcesBlock.locator('[data-group]').first();
    ensure(
      /HSReplay — 17 источников/.test(await group.innerText()),
      'Group line: ' + (await group.innerText()),
    );
    ensure(
      /самый давний \d+ дн\. назад/.test(await group.innerText()),
      'Group age: ' + (await group.innerText()),
    );
    ensure((await sourcesBlock.locator('[data-source]').count()) < 5, 'The group did not collapse the rows');
    await group.click();
    await page.waitForFunction(
      () => location.search.includes('site=hsreplay') && location.search.includes('rows=attention'),
    );
    await page
      .getByRole('main')
      .getByText(/Показано 17 из 29 источников/)
      .waitFor();
    checks.groupLine = true;
    await open(1440);
  } else {
    ensure((await sourcesBlock.locator('[data-source]').count()) === 5, 'Five sources that need attention');
    ensure(/И ещё 3 в списке источников/.test(sourcesText), 'The rest is behind a link');
  }
  // «Запуски» is one click away.
  await sourcesBlock.getByRole('link', { name: 'Запуски', exact: true }).click();
  await page.waitForFunction(
    () => location.search.includes('action=sources') && location.search.includes('tab=runs'),
  );
  checks.runsLink = true;
  await open(1440);
  await sourcesBlock.getByRole('link', { name: 'Все источники', exact: true }).click(); // 1 click
  await page.waitForFunction(() => location.search.includes('action=sources'));
  await open(1440);
  // A row leads to exactly that source on the page «Источники данных» (`source=<id>`): one row, its details open.
  const firstRow = page.getByRole('region', { name: 'Сбор данных' }).locator('[data-source]').first();
  const rowTitle = (await firstRow.locator('b').innerText()).trim();
  await firstRow.click();
  await page.waitForFunction(() => location.search.includes('source='));
  const list = page.getByRole('main');
  await list.getByText(new RegExp('Показано \\d+ из ' + total + ' источников')).waitFor();
  ensure(
    (await list.getByText(new RegExp('Показано 1 из ' + total + ' источников')).count()) === 1,
    'The row link shows more or less than one source',
  );
  ensure(
    (await list.getByRole('button', { name: rowTitle, exact: true }).count()) === 1,
    'No row «' + rowTitle + '»',
  );
  // The details of exactly this source are open at once.
  await page.getByRole('dialog', { name: rowTitle }).waitFor();
  // «И ещё N» opens the filter «Требуют внимания»: all of them, not all sources.
  await open(1440);
  await page
    .getByRole('region', { name: 'Сбор данных' })
    .getByRole('link', { name: /^И ещё \d+/ })
    .click();
  await page.waitForFunction(() => location.search.includes('rows=attention'));
  await page
    .getByRole('main')
    .getByText(new RegExp('Показано ' + attention + ' из ' + total + ' источников'))
    .waitFor();
  ensure((await page.getByRole('main').getByRole('listitem').count()) >= 8, 'The attention list has no rows');
  await open(1440);
  const catalogBlock = page.getByRole('region', { name: 'Каталог карт' });
  await catalogBlock.getByRole('link', { name: 'Скины героев', exact: true }).click(); // 1 click
  await page.waitForFunction(() => location.search.includes('card_type=hero_skin'));
  await open(1440);
  // E26 S1a: one field for all sections; Enter on an ambiguous name opens the list of the best section.
  const homeSearch = catalogBlock.getByRole('combobox', { name: 'Найти карту' });
  await homeSearch.fill('Мурлок');
  await homeSearch.press('Enter');
  await page.waitForFunction(() => location.search.includes('q=%D0%9C'));
  ensure(
    (await page.getByRole('searchbox', { name: 'Поиск карт' }).inputValue()) === 'Мурлок',
    'The catalogue search shows the typed name',
  );
  checks.sourcesAndCatalogue = true;

  // 4c. `sources` answers 502: only «Сбор данных» says so, modes and catalogue stay.
  await fail(['sources']);
  try {
    await open(1440);
    const broken = page.getByRole('region', { name: 'Сбор данных' });
    await broken.getByRole('status').waitFor();
    ensure(/Не удалось загрузить/.test(await broken.innerText()), 'Error text in the sources block');
    ensure((await page.locator('.stats-home__card[data-status="ok"]').count()) === 4, 'Modes lost data');
    ensure(await page.getByRole('region', { name: 'Каталог карт' }).isVisible(), 'Catalogue block');
    ensure((await page.locator('#panel-main [role="alert"]').count()) === 0, 'A page-level alert');
    checks.sourcesFailure = true;
  } finally {
    await fail([]);
  }

  // 5. Phone and narrow desktop: one column on 390, nothing scrolls sideways.
  for (const width of [1280, 390]) {
    await open(width);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    ensure(overflow <= 0, `Sideways scroll at ${width}: ${overflow}`);
  }
  const phone = await page
    .locator('.stats-home__card')
    .evaluateAll(items => items.map(item => Math.round(item.getBoundingClientRect().x)));
  ensure(new Set(phone).size === 1, 'One column on a phone: ' + phone);
  checks.noSidewaysScroll = true;
  // 390: the reason of every line and the explanation of an unknown figure are on screen, words are not torn.
  await open(390);
  const phoneBlock = page.getByRole('region', { name: 'Сбор данных' });
  for (const reason of await phoneBlock.locator('.stats-home__reason').all())
    ensure(await reason.isVisible(), 'A reason is hidden on 390');
  const torn = await page.evaluate(() =>
    [
      ...document.querySelectorAll(
        '.stats-home__issue small, .stats-home__kpi-note, .stats-home__slice, .stats-home__fresh, .stats-home__cols span',
      ),
    ]
      .filter(node => node.scrollWidth > node.clientWidth + 1)
      .map(node => node.textContent),
  );
  ensure(torn.length === 0, 'Text wider than its box on 390: ' + torn.join(' | '));
  checks.phoneContext = true;

  ensure(pageErrors.length === 0, 'Uncaught browser errors: ' + pageErrors.join('; '));
  checks.noUncaughtErrors = true;
  await page.evaluate(value => {
    window.uxQaResults = value;
  }, checks);
  return checks;
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  const fixture = process.env.PANEL_FIXTURE_ORIGIN || 'http://127.0.0.1:18768';
  for (const value of [origin, fixture])
    if (!['127.0.0.1', 'localhost'].includes(new URL(value).hostname))
      throw Error('Browser QA requires a local fixture origin.');
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'stats-home-regression';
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
      await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(fixture)});
    }`;
    command('run-code', code);
    console.log(command('eval', '() => window.uxQaResults'));
  } finally {
    command('close');
  }
}
