// Statistics filters, pager, KPI and number formats on the 12 modules, asserted through roles and visible text.
export default async function verify(page, root) {
  const checks = {};
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  const modules = [
    'meta',
    'archetypes',
    'hsguru_archetypes',
    'decks',
    'constructed_cards',
    'bg_heroes',
    'bg_minions',
    'arena',
    'arena_cards',
    'card',
    'patches',
    'providers',
  ];
  const open = async (query, width = 1440) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(root + '/?action=analytics&stats=' + query);
    await page.getByRole('heading', { level: 1 }).waitFor();
    await page.waitForFunction(() => document.querySelector('.analytics-main')?.getAttribute('data-module'));
    await page.locator('.stats-body[data-busy="false"], .empty').first().waitFor();
  };
  const settled = () => page.waitForFunction(() => !document.querySelector('.stats-body[data-busy="true"]'));
  // The caption of each open option comes from its own label node: the option text also carries a hint after a
  // line break, and splitting innerText on it raced with the list render (#152).
  const optionLabels = async () => {
    await page.getByRole('option').first().waitFor();
    return (await page.getByRole('option').locator('.ui-menu-item__label').allInnerTexts()).map(text =>
      text.trim(),
    );
  };
  // The cell texts of the column with this header, whatever its position (empty columns are not drawn).
  const columnCells = async header =>
    page.locator('.analytics-main table').evaluate((table, name) => {
      const index = [...table.querySelectorAll('thead th')].findIndex(th => th.textContent.trim() === name);
      return index < 0
        ? null
        : [...table.querySelectorAll('tbody tr')].map(row => row.children[index].textContent.trim());
    }, header);
  const visible = () => page.locator('#panel-main').innerText();
  const percentShape = /^\d{1,3}( \d{3})*,\d{1,2} %$/u;
  const forbidden = [
    /past_day/,
    /\blegend\b/,
    /STANDARD/,
    /RANKED_/,
    /Записей/,
    /Смещение/,
    /<b>/,
    /Options/,
    /Option hints/,
    /option_hints/,
  ];

  // 1. Every module: no raw slugs, no paging fields, every share in one shape.
  for (const key of modules) {
    await open(key + (key === 'card' ? '&card_name=Тестовая карта' : ''));
    const text = await visible();
    for (const word of forbidden) ensure(!word.test(text), `${key}: «${word}» in visible text`);
    // The section name has no English except site brands (#200).
    const title = (await page.getByRole('heading', { level: 1 }).innerText()).replace(
      /HSReplay|HSGuru|Firestone/g,
      '',
    );
    ensure(!/[A-Za-z]/.test(title), `${key}: English in the title «${title}»`);
    const fields = await page.locator('input[name="limit"], input[name="offset"]').count();
    ensure(fields === 0, key + ': limit/offset fields are shown');
    const shares = await page
      .locator('.analytics-main td, .stats-kpis, .reliability')
      .evaluateAll(cells => cells.flatMap(cell => cell.textContent.match(/[\d., ]+\s?%/g) ?? []));
    for (const share of shares)
      ensure(percentShape.test(share.trim()), `${key}: share «${share}» is not in the common shape`);
    ensure(!/\d\.\d+\s?%/.test(shares.join(' ')), key + ': 7.98% style share');
    // A class, rarity, type or format is shown in Russian: no cell of a table is a bare code such as DRUID (#223).
    // Identifier columns (card_id, dbfId) are the one place a code belongs.
    const raw = await page.locator('.analytics-main table').evaluateAll(tables =>
      tables.flatMap(table => {
        const heads = [...table.querySelectorAll('thead th')].map(th => th.textContent.trim());
        return [...table.querySelectorAll('tbody tr')].flatMap(row =>
          [...row.children]
            .filter(
              (cell, index) =>
                !/^(card_id|dbfId|id)$/.test(heads[index] ?? '') &&
                /^[A-Z][A-Z_]{2,}$/.test(cell.textContent.trim()),
            )
            .map(cell => cell.textContent.trim()),
        );
      }),
    );
    ensure(raw.length === 0, `${key}: raw codes in cells: ${[...new Set(raw)].slice(0, 5).join(', ')}`);
    // Column headers and extra blocks are Russian too: no field keys (card_id, dbfId) or English words (#225, #226).
    const heads = await page
      .locator('.analytics-main table thead th, .analytics-main .extra-data summary')
      .evaluateAll(nodes => nodes.map(node => node.textContent.trim()));
    const rawHeads = heads.filter(
      head =>
        /^[a-z][a-z0-9_]*$/.test(head) ||
        /^[a-z]+[A-Z]/.test(head) ||
        /^(Card ID|Warnings|dbfId)$/i.test(head),
    );
    ensure(rawHeads.length === 0, `${key}: raw column headers: ${rawHeads.join(', ')}`);
  }
  checks.thirteenModulesClean = true;

  // 2. Meta: lists with Russian wording, the current patch among the periods.
  await open('meta');
  for (const name of ['Формат', 'Ранг', 'Период', 'Минимум игр'])
    ensure(await page.getByRole('combobox', { name, exact: true }).isVisible(), name + ' is not a list');
  const period = page.getByRole('combobox', { name: 'Период', exact: true });
  ensure((await period.innerText()).trim() === '24 часа', 'Default period: ' + (await period.innerText()));
  await period.click();
  const labels = await optionLabels();
  ensure(labels.includes('Патч 37.0.2') && labels.includes('7 дней'), 'Period list: ' + labels);
  ensure(labels.includes('Чёрная империя') && labels.includes('Баны'), 'Period list: ' + labels);
  await page.getByRole('option', { name: '7 дней', exact: true }).click();
  await settled();
  await page.waitForFunction(() => location.search.includes('period=past_week'));
  checks.metaFilters = true;

  // 2b. The hint of the meta period list comes from the answer's `option_hints`.
  await page.getByRole('combobox', { name: 'Период', exact: true }).click();
  const hinted = await page.getByRole('option', { name: /Патч 37\.0\.2/ }).innerText();
  ensure(/Текущий патч/.test(hinted), 'The current patch has no hint: ' + hinted);
  await page.keyboard.press('Escape');
  checks.periodHints = true;

  // 3. KPI: date, games, archetypes, without echoing the chosen filters.
  const kpi = (await page.locator('.stats-kpis:visible').innerText()).replace(/\s+/g, ' ');
  for (const label of ['Данные на', 'Игр в выборке', 'Архетипов'])
    ensure(kpi.includes(label), `KPI «${label}» is missing: ${kpi}`);
  for (const echo of ['Формат', 'Ранг', 'Период', 'Стандарт', '7 дней'])
    ensure(!kpi.includes(echo), `KPI repeats the filter «${echo}»: ${kpi}`);
  ensure(!(await visible()).includes('Обновлено:'), 'The «Обновлено» line repeats «Данные на»');
  checks.metaKpi = true;

  // 4. The old PHP answer (no keyed summary): the panel counts the KPI itself.
  await open('constructed_cards');
  const legacy = (await page.locator('.stats-kpis:visible').innerText()).replace(/\s+/g, ' ');
  // 200 of 1 281 rows came back: the count is the real total and no sum is made over the shown rows.
  for (const label of ['Данные на', 'Карт 1 281'])
    ensure(legacy.includes(label), `fallback KPI «${label}» is missing: ${legacy}`);
  ensure(!legacy.includes('Игр в выборке'), 'A sum over a partial answer: ' + legacy);
  checks.fallbackKpi = true;

  // 4a. «Класс» of the card tables: Russian name with the class icon, for DRUID, DEMONHUNTER and NEUTRAL alike (#223).
  for (const key of ['constructed_cards', 'arena_cards']) {
    await open(key);
    const classes = await columnCells('Класс');
    ensure(classes && classes.length > 0, key + ': no «Класс» column');
    const allowed =
      /^(Нейтральная|Друид|Охотник|Маг|Паладин|Жрец|Разбойник|Шаман|Чернокнижник|Воин|Охотник на демонов|Рыцарь смерти)$/;
    for (const name of classes) ensure(allowed.test(name), `${key}: class cell «${name}»`);
    ensure(
      classes.includes('Нейтральная') && classes.includes('Охотник на демонов'),
      key + ': classes are missing',
    );
    const icons = await page.locator('.analytics-main tbody .class-name__icon').count();
    ensure(icons >= classes.length, key + ': class icons ' + icons + ' of ' + classes.length);
  }
  checks.cardClassesInRussian = true;

  // 4b. The archetype cell takes the class from the row's `class_name`, not only from the name (#107).
  await open('meta');
  const cell = page
    .locator('.analytics-main tbody tr', { hasText: 'Plugh Xyzzy' })
    .locator('.archetype-name__icon');
  const alt = await cell.getAttribute('alt');
  ensure(alt === 'Охотник', 'Archetype icon without a class word in the name: ' + alt);
  checks.archetypeClassFromRow = true;

  // 4c. HSGuru meta: the top and the table show the Russian name, the English one and the class icon.
  await open('hsguru_archetypes');
  const leader = page.locator('.meta-top__row').first();
  ensure((await leader.locator('b').innerText()) === 'Зоолок', 'HSGuru top: ' + (await leader.innerText()));
  ensure(
    (await leader.locator('small').innerText()) === 'Zoolock',
    'HSGuru top, English: ' + (await leader.innerText()),
  );
  ensure((await leader.locator('img').getAttribute('alt')) === 'Чернокнижник', 'HSGuru top icon');
  const zoolock = page
    .locator('.data-table tbody tr', { hasText: 'Зоолок' })
    .locator('.archetype-name__icon');
  ensure((await zoolock.getAttribute('alt')) === 'Чернокнижник', 'HSGuru table icon');
  // nginx sends only /, /api/panel and /_next/ to the panel: an icon outside /_next/ is a 404 on prod (#107).
  const iconPaths = await page
    .locator('.meta-top__icon, .archetype-name__icon, .class-name__icon')
    .evaluateAll(images => images.map(image => new URL(image.src).pathname));
  ensure(
    iconPaths.length > 0 && iconPaths.every(path => path.startsWith('/_next/static/')),
    'Icons outside /_next/static/: ' +
      iconPaths.filter(path => !path.startsWith('/_next/static/')).join(', '),
  );
  const loaded = await page
    .locator('.meta-top__icon')
    .evaluateAll(images => images.every(image => image.complete && image.naturalWidth > 0));
  ensure(loaded, 'A class icon did not load');
  checks.hsguruNamesAndIcons = true;

  // 4d. Battlegrounds and Arena: a chart above the table, no empty squares, the Arena icons are the meta ones (#109).
  await open('bg_heroes');
  ensure(await page.locator('.bg-view--heroes svg').first().isVisible(), 'BG heroes: no chart');
  await page.waitForFunction(() => document.querySelectorAll('.bg-top__row').length === 10).catch(() => {});
  const heroTop = await page.locator('.bg-top__row').count();
  ensure(heroTop === 10, 'BG heroes: top rows ' + heroTop);
  const heroOrder = await page.evaluate(() => {
    const view = document.querySelector('.bg-view--heroes').getBoundingClientRect();
    const table = document.querySelector('.data-table').getBoundingClientRect();
    return view.bottom <= table.top;
  });
  ensure(heroOrder, 'BG heroes: the chart is not above the table');
  // The portraits are blocked here (remote requests abort): the name stays instead of an empty square.
  await page.waitForFunction(() => document.querySelector('.bg-top__row .bg-art[data-state="broken"]'));
  ensure(
    (await page.locator('.bg-top__row .bg-art__ph b').first().innerText()) === 'Герой 1',
    'BG hero placeholder',
  );
  ensure(
    /Данные на/.test(await page.locator('.bg-view--heroes').first().innerText()),
    'BG heroes: no data date',
  );
  await open('bg_minions');
  const cards = await page.locator('.bg-card').count();
  ensure(cards === 12, 'BG minions: cards ' + cards);
  await page.waitForFunction(() => document.querySelector('.bg-card .bg-art[data-state="broken"]'));
  const empty = await page.locator('.bg-card .bg-art').evaluateAll(
    tiles =>
      tiles.filter(tile => {
        const loaded = tile.querySelector('img') && tile.dataset.state === 'ready';
        const placeholder = tile.querySelector('.bg-art__ph');
        return (
          !loaded &&
          (!placeholder ||
            getComputedStyle(placeholder).display === 'none' ||
            !placeholder.textContent.trim())
        );
      }).length,
  );
  ensure(empty === 0, 'BG minions: empty squares ' + empty);
  ensure(
    (await page.locator('.bg-card__tier').first().innerText()).trim().length > 0,
    'BG minions: no tier chip',
  );
  // The tavern tier is a list «Все / 1…7», and the choice goes to the backend as tavern_tier=3.
  const tierSelect = page.getByRole('combobox', { name: 'Уровень таверны', exact: true });
  ensure((await tierSelect.innerText()).trim() === 'Все', 'Tavern tier is not a list with «Все»');
  const tierRequest = page.waitForRequest(request => request.url().includes('tavern_tier=3'));
  await tierSelect.click();
  await page.getByRole('option', { name: '3', exact: true }).click();
  await tierRequest;
  await settled();
  ensure(page.url().includes('tavern_tier=3'), 'The tier is not in the address: ' + page.url());
  await tierSelect.click();
  await page.getByRole('option', { name: 'Все', exact: true }).click();
  await page.waitForFunction(() => !location.search.includes('tavern_tier'));
  await settled();
  const rows = await page.locator('.bg-card').count();
  const cardsAt = async width => {
    await open('bg_minions', width);
    return page.locator('.bg-card').evaluateAll(items => {
      const tops = items.map(item => Math.round(item.getBoundingClientRect().top));
      const counts = {};
      for (const top of tops) counts[top] = (counts[top] ?? 0) + 1;
      return Object.values(counts);
    });
  };
  ensure(rows === 12, 'BG minions after reset: ' + rows);
  for (const width of [1440, 1280]) {
    const perRow = await cardsAt(width);
    ensure(new Set(perRow).size === 1, `BG minions at ${width}: uneven rows ${perRow}`);
  }
  // Slow pictures (the cold S3 mount): the table thumbnails show a monogram, never an empty square (#109).
  // A string body: `Buffer` does not exist in the playwright-cli run-code sandbox.
  const pixel =
    '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"><rect width="1" height="1" fill="#888"/></svg>';
  const slow = async route => {
    await page.waitForTimeout(2500);
    await route.fulfill({ status: 200, contentType: 'image/svg+xml', body: pixel }).catch(() => {});
  };
  await page.route('https://api.kolodahearthstone.com/uploads/**', slow);
  // goto waits for the load event, which waits for the slow pictures: do not wait for it.
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(root + '/?action=analytics&stats=bg_minions', { waitUntil: 'commit' });
  await page.locator('.data-table .value-thumb').first().scrollIntoViewIfNeeded();
  const waiting = await page.locator('.data-table .value-thumb').evaluateAll(links =>
    links.map(link => {
      const ph = link.querySelector('.value-thumb__ph');
      const box = link.getBoundingClientRect();
      return {
        state: link.dataset.state,
        text: ph?.textContent.trim() ?? '',
        alt: link.querySelector('img')?.alt ?? '',
        shown: ph ? getComputedStyle(ph).display !== 'none' : false,
        size: [Math.round(box.width), Math.round(box.height)].join('x'),
      };
    }),
  );
  ensure(waiting.length > 0, 'Slow thumbnails: none in the table');
  ensure(
    waiting.every(item => item.state === 'loading' && item.shown && item.text.length > 0),
    'Slow thumbnails: an empty square ' + JSON.stringify(waiting[0]),
  );
  // The monogram comes from the row's name, not from the column label.
  ensure(
    waiting.every(item => item.alt !== 'Изображение'),
    'A thumbnail alt is the column label: ' + JSON.stringify(waiting[0]),
  );
  const monogramOf = alt => waiting.find(item => item.alt === alt)?.text;
  ensure(monogramOf('Prisonguard 1') === 'P1', 'Monogram of «Prisonguard 1»: ' + monogramOf('Prisonguard 1'));
  ensure(monogramOf('Reef Scout 1') === 'RS', 'Monogram of «Reef Scout 1»: ' + monogramOf('Reef Scout 1'));
  ensure(
    waiting.every(item => item.size === '40x40'),
    'Thumbnail size changed: ' +
      JSON.stringify(waiting.filter(item => item.size !== '40x40').slice(0, 2)) +
      ' of ' +
      waiting.length,
  );
  // After the load: the picture is shown and the monogram is gone (checked in one go, the table can remount).
  await page.waitForFunction(
    () => {
      const links = [...document.querySelectorAll('.data-table .value-thumb')].filter(
        link => link.getBoundingClientRect().top < innerHeight,
      );
      return (
        links.length > 0 &&
        links.every(
          link =>
            link.dataset.state === 'ready' &&
            link.querySelector('img').naturalWidth > 0 &&
            getComputedStyle(link.querySelector('.value-thumb__ph')).display === 'none',
        )
      );
    },
    undefined,
    { timeout: 15000 },
  );
  // A long table scrolled to the bottom: lazy pictures far below load on arrival, none reads «недоступно».
  await page.locator('.data-table .value-thumb').last().scrollIntoViewIfNeeded();
  await page.waitForFunction(
    () =>
      [...document.querySelectorAll('.data-table .value-thumb')].every(
        link => link.dataset.state === 'ready',
      ),
    undefined,
    { timeout: 20000 },
  );
  ensure((await page.locator('.data-table .value-link').count()) === 0, 'A thumbnail reads «недоступно»');
  await page.unroute('https://api.kolodahearthstone.com/uploads/**', slow);
  checks.bgViews = true;
  await open('arena');
  const columns = await page.locator('.arena-col').count();
  ensure(columns > 1, 'Arena: columns ' + columns);
  const arenaOrder = await page.evaluate(() => {
    const view = document.querySelector('.arena-view').getBoundingClientRect();
    const table = document.querySelector('.data-table').getBoundingClientRect();
    return view.bottom <= table.top;
  });
  ensure(arenaOrder, 'Arena: the chart is not above the table');
  // Same bundle icons as the meta (nginx serves only /_next/ to the panel, #157).
  const arenaIcons = await page
    .locator('.arena-col__icon')
    .evaluateAll(images => images.map(image => new URL(image.src).pathname));
  ensure(
    arenaIcons.length > 1 && arenaIcons.every(path => path.startsWith('/_next/static/')),
    'Arena icons outside /_next/static/: ' + arenaIcons.join(', '),
  );
  await page.waitForFunction(() =>
    [...document.querySelectorAll('.arena-col__icon')].every(
      image => image.complete && image.naturalWidth > 0,
    ),
  );
  checks.arenaView = true;

  // 5. Reset only when something differs from the defaults.
  await open('meta');
  const reset = page.getByRole('button', { name: 'Сбросить' });
  ensure(!(await reset.isVisible()), 'Reset is shown at the defaults');
  await page.getByRole('combobox', { name: 'Формат', exact: true }).click();
  await page.getByRole('option', { name: 'Вольный', exact: true }).click();
  await reset.waitFor({ state: 'visible' });
  await reset.click();
  await page.waitForFunction(() => !location.search.includes('format='));
  checks.resetOnlyWhenChanged = true;

  // 6. Pager: «1–50 из 812», page in the URL, back to 1 after a filter change.
  await open('decks');
  const caption = page.locator('.stats-pager__caption');
  ensure((await caption.innerText()) === '1–25 из 812', 'Pager caption: ' + (await caption.innerText()));
  const firstRow = () => page.locator('.analytics-main tbody tr').first().innerText();
  const before = await firstRow();
  await page.locator('.stats-pager__full').getByRole('button', { name: 'Страница 2', exact: true }).click();
  await page.waitForFunction(() => location.search.includes('page=2'));
  await settled();
  await page.waitForFunction(
    () => document.querySelector('.stats-pager__caption')?.textContent === '26–50 из 812',
  );
  ensure((await firstRow()) !== before, 'Page 2 shows the same rows as page 1');
  const search = page.getByRole('searchbox', { name: 'Поиск', exact: true });
  await search.fill('Aggro');
  await search.press('Enter');
  await page.waitForFunction(() => location.search.includes('q=Aggro') && !location.search.includes('page='));
  checks.pager = true;

  // 6b. A direct address past the last page (or past the backend offset limit): the page is honest.
  for (const far of ['402', '99999', '40']) {
    await open('decks&page=' + far);
    await page.getByRole('heading', { name: 'Такой страницы нет' }).waitFor();
    ensure((await page.locator('.stats-pager__caption').count()) === 0, 'A range is printed for page ' + far);
    ensure((await page.locator('table').count()) === 0, 'Rows are shown for page ' + far);
    await page.getByRole('button', { name: 'Перейти на последнюю страницу' }).click();
    await page.waitForFunction(() => location.search.includes('page=33'));
    await page.waitForFunction(
      () => document.querySelector('.stats-pager__caption')?.textContent === '801–812 из 812',
    );
  }
  checks.pageBeyondRange = true;

  // 6d. Server paging only where PHP pages: the rows change with `page`, the KPI do not.
  // The «N часов назад» hint follows the clock, so it is left out of the comparison.
  const kpiText = async () =>
    (await page.locator('.stats-kpis:visible').innerText())
      .replace(/\s+/g, ' ')
      .replace(/\d+ \S+ назад|только что/g, '');
  for (const key of ['decks', 'patches']) {
    await open(key);
    const kpiFirst = await kpiText();
    const rowsFirst = await page.locator('.analytics-main tbody tr').allInnerTexts();
    await open(key + '&page=2');
    ensure(
      (await kpiText()) === kpiFirst,
      `${key}: KPI change with the page: ${kpiFirst} / ${await kpiText()}`,
    );
    const rowsSecond = await page.locator('.analytics-main tbody tr').allInnerTexts();
    ensure(
      rowsSecond.length > 0 && rowsSecond[0] !== rowsFirst[0],
      key + ': page 2 shows the rows of page 1',
    );
    ensure(!rowsSecond.some(row => rowsFirst.includes(row)), key + ': page 2 repeats rows of page 1');
    ensure(!/Показано/.test(kpiFirst), key + ': «Показано» counts one page');
  }
  ensure(/Всего 322/.test(await kpiText()), 'patches: total is missing in the KPI');
  // The rest ask for everything at once: no server pager, the table reaches the last rows, the KPI cover all.
  const whole = {
    bg_minions: ['Страница 10', 'Ember Imp 36', 'Существ 250'],
    bg_heroes: ['Страница 5', 'Герой 116', 'Героев 116'],
    hsguru_archetypes: ['Страница 10', null, 'Архетипов 242'],
    archetypes: ['Страница 2', null, 'Архетипов 47'],
  };
  for (const [key, [lastPage, lastRow, count]] of Object.entries(whole)) {
    await open(key);
    ensure((await page.locator('.stats-pager').count()) === 0, key + ': a server pager is shown');
    ensure((await kpiText()).includes(count), `${key}: KPI «${count}»: ${await kpiText()}`);
    await page.getByRole('button', { name: lastPage, exact: true }).click();
    if (lastRow) await page.locator('.analytics-main tbody tr', { hasText: lastRow }).first().waitFor();
  }
  checks.serverPagingOnlyWherePhpPages = true;

  // 6c. Deck filters: class and format are lists starting with «Все»; the source stays a typed field.
  await open('decks');
  const classList = page.getByRole('combobox', { name: 'Класс', exact: true });
  const formatList = page.getByRole('combobox', { name: 'Формат', exact: true });
  ensure(
    (await classList.innerText()).trim() === 'Все',
    'Class list starts at ' + (await classList.innerText()),
  );
  ensure(
    (await formatList.innerText()).trim() === 'Все',
    'Format list starts at ' + (await formatList.innerText()),
  );
  await classList.click();
  const classLabels = await optionLabels();
  ensure(
    classLabels[0] === 'Все' &&
      classLabels.includes('Охотник на демонов') &&
      classLabels.includes('Рыцарь смерти'),
    'Class list: ' + classLabels,
  );
  ensure(!classLabels.some(label => /^[A-Z_]+$/.test(label)), 'A class slug in the list: ' + classLabels);
  await page.getByRole('option', { name: 'Маг', exact: true }).click();
  await page.waitForFunction(() => location.search.includes('class_name=MAGE'));
  await settled();
  ensure(
    (await page.getByRole('combobox', { name: 'Класс', exact: true }).innerText()).trim() === 'Маг',
    'Class not kept',
  );
  await page.getByRole('combobox', { name: 'Класс', exact: true }).click();
  await page.getByRole('option', { name: 'Все', exact: true }).click();
  await page.waitForFunction(() => !location.search.includes('class_name='));
  const sourceList = page.getByRole('combobox', { name: 'Источник', exact: true });
  ensure(
    (await sourceList.innerText()).trim() === 'Все',
    'Source list starts at ' + (await sourceList.innerText()),
  );
  await sourceList.click();
  const sourceLabels = await optionLabels();
  ensure(
    sourceLabels.join('|') === 'Все|Hearthstone-Decks|MetaStats|Vicious Syndicate',
    'Source list: ' + sourceLabels,
  );
  await page.getByRole('option', { name: 'MetaStats', exact: true }).click();
  await page.waitForFunction(() => location.search.includes('source_id=metastats_decks'));
  await settled();
  const metastats = await columnCells('Источник');
  ensure(
    metastats?.length > 0 && metastats.every(text => text === 'MetaStats'),
    'A source filter shows other sites: ' + metastats?.slice(0, 3),
  );
  checks.deckFilterLists = true;

  // 6e. «Колоды»: no column of dashes, Russian classes and sources, «Открыть» in one line, a button for the code (#200).
  const deckCode = 'AAECAQcC69YHstgHDuPmBqr8Bqv8BqWFB+iHB9KXB7etB+yyB7XAB5XCB5vCB5zCB6ngB/vgBwAA';
  for (const width of [1440, 390]) {
    // A library that fills every column: the server sends only columns it can fill, none is all dashes.
    await open('decks&source_id=hearthstone_decks', width);
    const headers = await page.locator('.analytics-main thead th').allInnerTexts();
    const dashed = await page.locator('.analytics-main tbody').evaluate(body => {
      const rows = [...body.querySelectorAll('tr')];
      const cols = rows[0].children.length;
      return Array.from({ length: cols }, (_, i) =>
        rows.every(row => ['', '—'].includes(row.children[i].textContent.trim())),
      );
    });
    ensure(dashed.length === headers.length, 'Deck headers and cells differ');
    ensure(!dashed.some(Boolean), `Deck columns of dashes: ${headers.filter((_, i) => dashed[i])}`);
    ensure(!headers.includes('Игры') && !headers.includes('Винрейт'), 'An empty column: ' + headers);
    await open('decks', width);
    const classes = await columnCells('Класс');
    const sites = new Set(await columnCells('Источник'));
    ensure(
      classes.includes('Рыцарь смерти') && classes.includes('Охотник на демонов'),
      'Deck classes: ' + classes,
    );
    ensure(!classes.some(text => /[A-Za-z]/.test(text)), 'English class in decks: ' + classes);
    ensure([...sites].join() === 'Hearthstone-Decks,Vicious Syndicate', 'Deck sources: ' + [...sites]);
    const deckText = await page.locator('.analytics-main tbody').innerText();
    ensure(
      !/hearthstone_decks|metastats_decks|vicious_syndicate_radars/.test(deckText),
      'A raw source id in decks',
    );
    ensure(!deckText.includes('AAECAQcC'), 'A raw deck code is shown');
    ensure(/Стандарт|Вольный/.test(deckText), 'Deck format is missing');
    // «Открыть» is one line (one text rect), not letters on several lines.
    const wrapped = await page.locator('.analytics-main td a.value-link').evaluateAll(
      links =>
        links.filter(link => {
          const range = document.createRange();
          range.selectNodeContents(link.querySelector('span'));
          return range.getClientRects().length !== 1;
        }).length,
    );
    ensure(wrapped === 0, `${wrapped} «Открыть» links wrap at ${width}`);
    // A date breaks only between the day and the time: two lines, never «день / время / UTC».
    const lines = await page.locator('.analytics-main td time').evaluateAll(times =>
      Math.max(
        ...times.map(time => {
          const tops = new Set(
            [...time.querySelectorAll('.time-part')].map(part =>
              Math.round(part.getBoundingClientRect().top),
            ),
          );
          return time.querySelectorAll('.time-part').length === 2 ? tops.size : 99;
        }),
      ),
    );
    ensure(lines <= 2, `A date takes ${lines} lines at ${width}`);
  }
  // The copy button puts the exact code on the clipboard and announces it.
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: root });
  const copy = page.locator('.analytics-main tbody tr').first().locator('.copy-button--text');
  ensure((await copy.innerText()).trim() === 'Скопировать', 'Copy button text: ' + (await copy.innerText()));
  await copy.click();
  await page.waitForFunction(
    () => document.querySelector('.analytics-main tbody [role="status"]')?.textContent === 'Скопировано',
  );
  ensure(
    (await page.evaluate(() => navigator.clipboard.readText())) === deckCode,
    'The clipboard holds another code',
  );
  ensure(
    (await copy.locator('span').first().innerText()).trim() === 'Скопировано',
    'The button does not say «Скопировано»',
  );
  checks.deckTable = true;

  // 6i. No clipped columns on 1280, 1366 and 1440: «Колоды» and every other module with a date column fit the screen.
  // («Источники данных» is its own page since #197; `overview` redirects there and is not walked here.)
  for (const width of [1280, 1366, 1440])
    for (const key of modules.filter(item => !['providers'].includes(item))) {
      await open(key + (key === 'card' ? '&card_name=Тестовая карта' : ''), width);
      const over = await page.evaluate(() => {
        const scroll = document.querySelector('.analytics-main .table-scroll');
        return scroll ? scroll.scrollWidth - scroll.clientWidth : 0;
      });
      ensure(over <= 0, `${key} at ${width}: the table scrolls sideways by ${over}px`);
    }
  checks.tablesFitDesktop = true;

  // 6g. The set of columns is decided by the module and the filters, never by the loaded page: pages 1-4
  // give the same headers although the first pages hold no win rate and the last one no link (the fixture).
  const headersOf = () => page.locator('.analytics-main thead th').allInnerTexts();
  for (const query of ['decks', 'decks&source_id=metastats_decks']) {
    await open(query);
    const first = (await headersOf()).join('|');
    for (const number of [2, 3, 4]) {
      await open(query + '&page=' + number);
      ensure(
        (await headersOf()).join('|') === first,
        `${query}: columns of page ${number}: ${await headersOf()} / ${first}`,
      );
    }
  }
  // Fixed widths: a column is as wide on page 4 as on page 1 (no reflow with the text of the page).
  const widthsOf = () =>
    page
      .locator('.analytics-main thead th')
      .evaluateAll(cells => cells.map(cell => Math.round(cell.getBoundingClientRect().width)));
  for (const query of ['decks', 'decks&source_id=metastats_decks']) {
    await open(query);
    const firstWidths = (await widthsOf()).join();
    for (const number of [2, 3, 4]) {
      await open(query + '&page=' + number);
      ensure(
        (await widthsOf()).join() === firstWidths,
        `${query}: column widths of page ${number}: ${await widthsOf()} / ${firstWidths}`,
      );
    }
  }
  await open('decks&page=4');
  ensure(
    (await columnCells('Ссылка')).every(text => text === '—'),
    'The fixture page 4 should hold no links',
  );
  ensure(!(await headersOf()).includes('Игры'), 'Games column on decks');
  checks.deckColumnsStable = true;

  // 6f. «Статистика карты»: the source is a site name, never an id.
  await open('card&card_name=Тестовая карта');
  const cardSources = await columnCells('Источник');
  ensure(cardSources.join() === 'HSReplay,Firestone,HSReplay', 'Card sources: ' + cardSources);
  ensure(
    !/[a-z]+_[a-z_]+/.test(await page.locator('.analytics-main tbody').innerText()),
    'A raw id in the card table',
  );
  checks.cardSourceNames = true;

  // 7. Search by Enter; one field, no «Применить».
  ensure(!(await page.getByRole('button', { name: 'Применить' }).count()), '«Применить» is back');
  checks.searchByEnter = true;

  // 8. The card module without a card: the field and the hint, no table.
  await open('card');
  const field = page.getByRole('combobox', { name: 'Карта', exact: true });
  await field.waitFor();
  await page.getByRole('heading', { name: 'Выберите карту' }).waitFor();
  ensure((await page.locator('table').count()) === 0, 'A table without a card');
  await field.fill('Тестовая карта');
  await field.press('Enter');
  await page.waitForFunction(() => location.search.includes('card_name='));
  await page.locator('.analytics-main tbody tr').first().waitFor();
  checks.cardWithoutName = true;

  // 8b. A failed load keeps the period a list with Russian wording, never a slug in a text field.
  await open('meta&fixture_fail=1');
  const failedPeriod = page.getByRole('combobox', { name: 'Период', exact: true });
  ensure(
    (await failedPeriod.innerText()).trim() === '24 часа',
    'Period after a failure: ' + (await failedPeriod.innerText()),
  );
  ensure(!(await page.locator('input[name="period"]').count()), 'The period is a free field after a failure');
  const failedText = await visible();
  for (const word of forbidden) ensure(!word.test(failedText), `failed meta: «${word}» in visible text`);
  await failedPeriod.click();
  const failedLabels = await optionLabels();
  ensure(
    failedLabels.includes('7 дней') && !failedLabels.some(label => /_/.test(label)),
    'Failed period list: ' + failedLabels,
  );
  await page.keyboard.press('Escape');
  checks.failedLoadKeepsLists = true;

  // 9. The phone and the narrow desktop: nothing scrolls sideways, the pager turns compact.
  for (const width of [1280, 390]) {
    for (const key of modules) {
      await open(key + (key === 'card' ? '&card_name=Тестовая карта' : ''), width);
      const overflow = await page.evaluate(() => ({
        page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        filters: document.querySelector('.stats-filters')
          ? document.querySelector('.stats-filters').scrollWidth -
            document.querySelector('.stats-filters').clientWidth
          : 0,
      }));
      ensure(overflow.page <= 0 && overflow.filters <= 0, `${key} at ${width}: ${JSON.stringify(overflow)}`);
    }
  }
  await open('decks', 390);
  ensure(await page.locator('.stats-pager__compact').isVisible(), 'The pager is not compact on a phone');
  ensure(!(await page.locator('.stats-pager__full').isVisible()), 'Both pagers show on a phone');
  checks.noSidewaysScroll = true;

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
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-panel-stats-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'stats-regression-' + process.pid;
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
      await (${verify.toString()})(page,${JSON.stringify(origin)});
    }`;
    command('run-code', code);
    console.log(command('eval', '() => window.uxQaResults'));
  } finally {
    command('close');
  }
}
