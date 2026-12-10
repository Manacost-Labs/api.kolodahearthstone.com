// Operator-facing navigation, page states and form actions, asserted through roles and visible text.
export default async function verify(page, root, output) {
  const checks = {};
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  const sidebar = page.getByRole('navigation', { name: 'Разделы панели' });
  const crumbs = page.getByRole('navigation', { name: 'Расположение' });
  await page.setViewportSize({ width: 1440, height: 900 });

  const crumbText = async () => (await crumbs.innerText()).replace(/\s+/g, ' ').trim();
  const topGroups = async () =>
    (await sidebar.locator('.ui-sidebar__section > ul > li > :is(a, button)').allInnerTexts()).map(text =>
      text.trim(),
    );

  // Home: `/` is the overview with data, not the card editor of Battlegrounds.
  await page.goto(root + '/');
  await page.getByRole('heading', { level: 1, name: 'Статистика · Сводка' }).waitFor();
  ensure(page.url() === root + '/', 'The overview must stay on `/`: ' + page.url());
  ensure((await crumbText()) === 'Статистика Обзор', 'Crumbs of the overview: ' + (await crumbText()));
  ensure((await page.getByRole('searchbox', { name: 'Поиск карт' }).count()) === 0, 'Home is the catalogue');
  ensure(
    (await sidebar.locator('[aria-current="page"]').allInnerTexts()).join() === 'Обзор',
    'Highlight of the overview',
  );
  checks.homeIsOverview = true;

  // Menu: exactly four groups, one «Источники данных», no look-alike items, no English words.
  const groupNames = await topGroups();
  ensure(
    JSON.stringify(groupNames) ===
      JSON.stringify(['Статистика', 'Каталог карт', 'Источники данных', 'Настройки']),
    'Menu groups: ' + groupNames,
  );
  const everyLabel = (await sidebar.locator('a, button').allInnerTexts())
    .map(text => text.trim())
    .filter(Boolean);
  for (const old of ['Источники', 'Реестр источников', 'Провайдеры', 'Мониторинг', 'Управление', 'Каталог'])
    ensure(!everyLabel.includes(old), 'The menu still has «' + old + '»');
  ensure(
    !everyLabel.some(label => /\b(Battlegrounds|Standard|Wild|Arena|Overview)\b/.test(label)),
    'An English word in the menu: ' + everyLabel,
  );
  ensure(
    !(await sidebar.getByRole('link', { name: 'Существа', exact: true }).isVisible()),
    'Catalogue categories stay folded outside the catalogue',
  );
  checks.fourGroups = true;

  // At most two clicks from `/`: the mode meta, the catalogue, «Источники данных», settings.
  const clicksTo = async (name, hrefPart) => {
    await page.goto(root + '/');
    await page.getByRole('heading', { level: 1, name: 'Статистика · Сводка' }).waitFor();
    let clicks = 0;
    const link = sidebar.getByRole('link', { name, exact: true }).first();
    if (!(await link.isVisible())) {
      const group = sidebar.getByRole('button', { name: hrefPart, exact: true });
      await group.click();
      clicks += 1;
    }
    await link.click();
    return clicks + 1;
  };
  const reach = {
    'Стандарт и Вольный': ['Статистика', 'Мета: Стандарт и Вольный'],
    'Поля сражений': ['Статистика', null],
    Арена: ['Статистика', null],
    Существа: ['Каталог карт', null],
    'Источники данных': ['Источники данных', 'Все источники'],
    'API-токены': ['Настройки', null],
  };
  const counts = {};
  for (const [name, [group, heading]] of Object.entries(reach)) {
    counts[name] = await clicksTo(name, group);
    await page
      .getByRole('heading', { level: 1, name: heading ?? undefined })
      .first()
      .waitFor();
    ensure(counts[name] <= 2, name + ' is ' + counts[name] + ' clicks from `/`');
  }
  checks.clicksFromHome = counts;

  // «Источники данных»: three tabs on one page; the old addresses lead there and keep their parameters.
  await page.goto(root + '/?action=sources');
  await page.getByRole('heading', { level: 1, name: 'Все источники', exact: true }).waitFor();
  const sourceTabs = page.getByRole('tablist', { name: 'Источники данных' });
  ensure(
    JSON.stringify((await sourceTabs.getByRole('tab').allInnerTexts()).map(text => text.trim())) ===
      JSON.stringify(['Все источники', 'Расходы', 'Запуски']),
    'Tabs of the sources page',
  );
  ensure(
    (await crumbText()) === 'Источники данных Все источники',
    'Crumbs of sources: ' + (await crumbText()),
  );
  ensure(
    (await sidebar.locator('[aria-current="page"]').allInnerTexts()).join() === 'Источники данных',
    'Highlight of the sources page',
  );
  await sourceTabs.getByRole('tab', { name: 'Запуски', exact: true }).click();
  await page.getByRole('heading', { level: 1, name: 'Запуски', exact: true }).waitFor();
  ensure(page.url().includes('action=sources') && page.url().includes('tab=runs'), 'Runs tab: ' + page.url());
  await sourceTabs.getByRole('tab', { name: 'Расходы', exact: true }).click();
  await page.waitForURL(/tab=costs/);
  await page.getByRole('heading', { level: 1 }).waitFor();
  ensure((await crumbText()) === 'Источники данных Расходы', 'Crumbs of costs: ' + (await crumbText()));

  const old = {
    '/?action=parsers&status=fallback': /action=sources&status=fallback&tab=runs$/,
    '/?action=analytics&stats=overview&rows=attention': /action=sources&rows=attention$/,
    '/?action=analytics&stats=providers&days=7': /action=sources&days=7&tab=costs$/,
  };
  for (const [from, to] of Object.entries(old)) {
    await page.goto(root + from);
    await page.getByRole('heading', { level: 1 }).waitFor();
    ensure(to.test(page.url()), from + ' led to ' + page.url());
    ensure(
      (await sidebar.locator('[aria-current="page"]').allInnerTexts()).join() === 'Источники данных',
      from + ' highlight',
    );
  }
  await page.goto(root + '/?action=parsers');
  await page.getByRole('heading', { level: 1, name: 'Запуски', exact: true }).waitFor();
  ensure(page.url().endsWith('?action=sources&tab=runs'), 'parsers → ' + page.url());
  await page.goto(root + '/?action=analytics&stats=overview');
  await page.getByRole('heading', { level: 1, name: 'Все источники', exact: true }).waitFor();
  ensure(page.url().endsWith('?action=sources'), 'overview → ' + page.url());
  await page.goto(root + '/?action=analytics&stats=providers');
  await page.waitForURL(/action=sources&tab=costs$/);
  checks.sourcesTabsAndRedirects = true;

  // The brand leads to the overview; Ctrl+K knows «Обзор», «Источники данных» and the categories.
  await page.goto(root + '/?action=api_tokens');
  await page.locator('.panel-sidebar .brand').click();
  await page.getByRole('heading', { level: 1, name: 'Статистика · Сводка' }).waitFor();
  ensure(page.url() === root + '/', 'The brand led to ' + page.url());
  await page.keyboard.press('Control+k');
  const palette = page.getByRole('dialog', { name: 'Быстрый переход' });
  await palette.waitFor();
  const options = (await palette.getByRole('option').allInnerTexts()).map(text => text.split('\n')[0].trim());
  for (const name of ['Обзор', 'Источники данных', 'Каталог карт', 'Существа', 'Заклинания'])
    ensure(options.includes(name), 'Ctrl+K has no «' + name + '»: ' + options);
  for (const old of ['Источники', 'Каталог', 'Статистика', 'Провайдеры'])
    ensure(!options.includes(old), 'Ctrl+K still has «' + old + '»');
  await palette.getByRole('option', { name: /^Источники данных/ }).click();
  await page.getByRole('heading', { level: 1, name: 'Все источники', exact: true }).waitFor();
  checks.brandAndPalette = true;

  // Catalogue links: `/?card_type=…` and `/?view=…` open the catalogue, `?action=list` is its canonical address.
  await page.goto(root + '/?card_type=minion&card=BG_FIXTURE_1');
  await page.getByRole('heading', { level: 1, name: /Существа/ }).waitFor();
  await page.getByRole('dialog').first().waitFor();
  await page.keyboard.press('Escape');
  await page.goto(root + '/?action=list');
  await page.getByRole('heading', { level: 1, name: 'Карты Полей сражений' }).waitFor();
  ensure((await crumbText()) === 'Каталог карт Поля сражений', 'Catalogue crumbs: ' + (await crumbText()));
  ensure(
    await sidebar.getByRole('link', { name: 'Существа', exact: true }).isVisible(),
    'Catalogue is folded',
  );
  await page.getByRole('searchbox', { name: 'Поиск карт' }).fill('zzzz');
  await page.getByRole('heading', { name: 'Ничего не найдено' }).waitFor();
  await page.getByRole('searchbox', { name: 'Поиск карт' }).fill('');
  await page
    .getByRole('button', { name: /^Мурлок-разведчик/ })
    .first()
    .waitFor();
  ensure(
    !(await page.getByRole('heading', { name: 'Статистика · Сводка' }).count()),
    'A cleared search left the catalogue',
  );
  checks.catalogueAddresses = true;

  // 390 px: the menu opens and the page does not scroll sideways, on the overview and on the sources page.
  await page.setViewportSize({ width: 390, height: 844 });
  for (const path of ['/', '/?action=sources', '/?action=list']) {
    await page.goto(root + path);
    await page.getByRole('heading', { level: 1 }).first().waitFor();
    await page.getByRole('button', { name: 'Открыть меню' }).click();
    await sidebar.getByRole('link', { name: 'Источники данных', exact: true }).waitFor({ state: 'visible' });
    await page.screenshot({
      path: output + '/menu-390-' + (path.length > 1 ? path.slice(10) : 'home') + '.png',
    });
    await sidebar.getByRole('link', { name: 'Источники данных', exact: true }).click();
    await page.getByRole('heading', { level: 1 }).first().waitFor();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    ensure(overflow <= 0, 'The page scrolls sideways at 390 on ' + path + ': ' + overflow);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  checks.mobileMenu = true;

  // Statistics: five groups; «Мета» is two clicks away and the tabs hold only the modules of the group.
  const groups = ['Стандарт и Вольный', 'Поля сражений', 'Арена', 'Карты', 'Патчи'];
  await page.goto(root + '/');
  await page.getByRole('heading', { level: 1, name: 'Статистика · Сводка' }).waitFor();
  for (const name of ['Обзор', ...groups])
    await sidebar.getByRole('link', { name, exact: true }).waitFor({ state: 'visible' });
  await sidebar.getByRole('link', { name: 'Стандарт и Вольный', exact: true }).click();
  await page.getByRole('heading', { level: 1, name: 'Мета: Стандарт и Вольный' }).waitFor();
  const tabNames = async () => (await page.getByRole('tab').allInnerTexts()).map(text => text.trim());
  ensure(
    JSON.stringify(await tabNames()) ===
      JSON.stringify(['Мета', 'Архетипы HSGuru', 'Архетипы HSReplay', 'Колоды', 'Карты']),
    'Tabs of Standard and Wild: ' + (await tabNames()),
  );
  ensure(
    (await crumbs.innerText()).replace(/\s+/g, ' ').trim() === 'Статистика Стандарт и Вольный',
    'Crumbs of the default statistics page',
  );
  await page.getByRole('tab', { name: 'Колоды', exact: true }).click();
  await page.getByRole('heading', { level: 1, name: 'Колоды', exact: true }).waitFor();
  ensure(page.url().includes('stats=decks'), 'A tab did not set `stats`');
  checks.statsGroupsAndTabs = true;

  // `/?action=analytics` without `stats` opens the summary (#110); the old `stats=<key>` links keep working.
  await page.goto(root + '/?action=analytics');
  await page.getByRole('heading', { level: 1, name: 'Статистика · Сводка' }).waitFor();
  ensure(
    (await crumbs.innerText()).replace(/\s+/g, ' ').trim() === 'Статистика Обзор',
    'Crumbs of the summary: ' + (await crumbs.innerText()),
  );
  await page.goto(root + '/?action=analytics&stats=meta');
  await page.getByRole('heading', { level: 1, name: 'Мета: Стандарт и Вольный' }).waitFor();
  checks.defaultIsSummary = true;

  // All 13 modules: breadcrumb and highlighted item name the same place the menu does.
  const expected = {
    meta: ['Статистика', 'Стандарт и Вольный'],
    hsguru_archetypes: ['Статистика', 'Стандарт и Вольный'],
    archetypes: ['Статистика', 'Стандарт и Вольный'],
    decks: ['Статистика', 'Стандарт и Вольный'],
    constructed_cards: ['Статистика', 'Стандарт и Вольный'],
    bg_heroes: ['Статистика', 'Поля сражений'],
    bg_minions: ['Статистика', 'Поля сражений'],
    arena: ['Статистика', 'Арена'],
    arena_cards: ['Статистика', 'Арена'],
    card: ['Статистика', 'Карты'],
    patches: ['Статистика', 'Патчи'],
    overview: ['Источники данных', 'Все источники'],
    providers: ['Источники данных', 'Расходы'],
  };
  for (const [key, [group, item]] of Object.entries(expected)) {
    await page.goto(root + '/?action=analytics&stats=' + key);
    await page.getByRole('heading', { level: 1 }).waitFor();
    const crumb = (await crumbs.innerText()).replace(/\s+/g, ' ').trim();
    ensure(crumb === group + ' ' + item, key + ' crumbs: ' + crumb);
    const current = await sidebar.locator('[aria-current="page"]').allInnerTexts();
    // The sources page is one menu item; its tabs are the three source tabs.
    const shown = group === 'Источники данных' ? group : item;
    ensure(current.length === 1 && current[0].trim() === shown, key + ' highlight: ' + current);
    const tabs = await page.getByRole('tab').count();
    ensure(group === 'Источники данных' ? tabs === 3 : true, key + ' sources page tabs: ' + tabs);
  }
  checks.breadcrumbsMatchMenu = true;

  // The source registry on desktop and phone: no sideways scrolling of the page, no cut columns.
  for (const width of [1440, 1280, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(root + '/?action=analytics&stats=overview');
    await page.getByRole('heading', { level: 1, name: 'Все источники', exact: true }).waitFor();
    const layout = await page.evaluate(() => {
      const scroll = document.querySelector('.analytics-main .table-scroll');
      return {
        page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        main:
          (document.querySelector('#panel-main') ?? document.body).scrollWidth -
          (document.querySelector('#panel-main') ?? document.body).clientWidth,
        table: scroll ? scroll.scrollWidth - scroll.clientWidth : 0,
      };
    });
    ensure(
      layout.page <= 0 && layout.main <= 0,
      'Page scrolls sideways at ' + width + ': ' + JSON.stringify(layout),
    );
    if (width >= 1280)
      ensure(layout.table <= 0, 'Registry columns are cut at ' + width + ': ' + layout.table);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  checks.registryLayout = true;

  await page.goto(root + '/?action=parsers');
  await page.getByRole('heading', { level: 1, name: 'Запуски', exact: true }).waitFor();
  const hsguru = page.getByRole('row', { name: /^HSGuru/ });
  ensure(
    /просрочен на \d[\d\s]* (день|дня|дней)/u.test(await hsguru.innerText()),
    'An overdue next run is not flagged in the source row',
  );
  checks.overdueRun = true;

  await page.goto(root + '/?view=grid');
  await page.getByRole('heading', { level: 1, name: 'Карты Полей сражений' }).waitFor();
  ensure(
    await sidebar.getByRole('link', { name: 'Существа', exact: true }).isVisible(),
    'Catalogue categories are folded on the catalogue',
  );
  checks.catalogueUnfolds = true;

  await page.goto(root + '/?view=list&q=zzzz');
  await page.getByRole('heading', { name: 'Ничего не найдено' }).waitFor();
  await page.getByText('Нет записей по запросу', { exact: true }).waitFor();
  await page
    .getByText('По запросу «zzzz» записей нет. Проверьте написание или ищите по ID и DBF.', { exact: true })
    .waitFor();
  await page.getByRole('link', { name: 'Сбросить поиск и фильтры' }).click();
  await page
    .getByRole('button', { name: /^Мурлок-разведчик/ })
    .first()
    .waitFor();
  ensure(!/[?&]q=/.test(page.url()), 'Reset kept the search');
  ensure(
    (await page.getByRole('searchbox', { name: 'Поиск карт' }).inputValue()) === '',
    'Reset kept the text',
  );
  checks.queryAwareEmptyState = true;

  await page.goto(root + '/?action=edit&id=2');
  await page.getByRole('heading', { level: 1, name: 'Редактировать карту' }).waitFor();
  await page.getByText('«Мурлок-полководец» · BG_FIXTURE_2', { exact: true }).waitFor();
  ensure(await page.getByRole('group', { name: 'Карта' }).isVisible(), 'Card field group is missing');
  ensure(
    await page.getByRole('group', { name: 'Характеристики и пул' }).isVisible(),
    'Stats group is missing',
  );
  ensure((await page.getByTitle('Обязательное поле').count()) === 2, 'Required fields are not marked');
  await page.setViewportSize({ width: 390, height: 640 });
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
  ensure(
    await page
      .getByRole('button', { name: 'Сохранить изменения' })
      .evaluate(button => button.getBoundingClientRect().bottom <= window.innerHeight),
    'Save is out of reach at the top of a long form',
  );
  await page.screenshot({ path: output + '/editor-mobile-sticky.png' });
  await page.setViewportSize({ width: 1440, height: 900 });
  const remove = page.getByRole('button', { name: 'Удалить карту' });
  await remove.click();
  await page.getByRole('dialog', { name: 'Удалить карту?' }).waitFor();
  await page.keyboard.press('Escape');
  await page.getByRole('dialog', { name: 'Удалить карту?' }).waitFor({ state: 'hidden' });
  ensure(
    await remove.evaluate(button => document.activeElement === button),
    'Focus did not return to Delete',
  );
  await crumbs.getByRole('link', { name: 'Каталог карт' }).click();
  await page.getByRole('heading', { level: 1, name: 'Карты Полей сражений' }).waitFor();
  checks.editorActions = true;

  await page.goto(root + '/?action=new');
  await page.getByRole('heading', { level: 1, name: 'Новая карта' }).waitFor();
  ensure(await page.getByRole('button', { name: 'Создать карту' }).isVisible(), 'Create label is missing');
  ensure((await page.getByRole('button', { name: 'Удалить карту' }).count()) === 0, 'New card offers Delete');
  checks.newCardActions = true;

  await page.goto(root + '/?action=wiki_terms');
  await page.getByText('Словарь EN → RU для терминов Wiki: 1 термин.', { exact: true }).waitFor();
  await page.getByRole('searchbox', { name: 'Поиск термина' }).fill('zzz');
  await page.getByRole('heading', { name: 'Термины не найдены' }).waitFor();
  await page.getByText('По запросу «zzz» ничего нет.', { exact: true }).waitFor();
  await page.getByText('Показано 0 из 1; скрытые термины тоже сохранятся.', { exact: true }).waitFor();
  ensure(
    !(await page.getByRole('textbox', { name: 'Battlecry' }).isVisible()),
    'Filtered term stays visible',
  );
  const [save] = await Promise.all([
    page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/api/panel')),
    page.getByRole('button', { name: 'Сохранить переводы' }).click(),
  ]);
  ensure(
    save.postData().includes('name="terms[mechanic][0][ru]"\r\n\r\nБоевой клич'),
    'A term hidden by the search was not submitted',
  );
  await page.getByRole('status').filter({ hasText: 'Изменения сохранены.' }).waitFor();
  checks.termsSearchAndSave = true;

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
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4182';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-panel-ux-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = 'ux-regression';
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
      await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)});
    }`;
    command('run-code', code);
    console.log(command('eval', '() => window.uxQaResults'));
  } finally {
    command('close');
  }
}
