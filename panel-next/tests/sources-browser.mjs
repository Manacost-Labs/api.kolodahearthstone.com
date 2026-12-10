// Browser scenario for «Источники данных» → «Все источники» (E25 S10) on the fixture module `sources`. Needs the fixture
// server and a running panel (see README): PANEL_TEST_ORIGIN=http://127.0.0.1:4180 PANEL_FIXTURE_ORIGIN=http://127.0.0.1:18768 node tests/sources-browser.mjs
// The playwright-cli `run-code` sandbox has no URL, URLSearchParams, Buffer or setTimeout: this function uses
// only `page` methods, plain string parsing and JSON.
export default async function verify(page, root, output, fixture) {
  const checks = {};
  try {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    // The clock stands still a few minutes after the fixture's «Данные на», so relative times are the same every run.
    await page.clock.setFixedTime('2026-11-19T11:05:00Z');
    const open = async (query = '', width = 1440) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(root + '/?action=sources' + query);
      await page.getByRole('heading', { level: 1, name: 'Все источники', exact: true }).waitFor();
      await page.getByRole('search', { name: 'Фильтры источников' }).waitFor();
    };
    const main = () => page.getByRole('main');
    const items = () => main().locator('li.sources-row');
    const overflow = () =>
      page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const kpi = async label => {
      const text = await main().getByText(label, { exact: true }).first().locator('xpath=..').innerText();
      return Number(text.replace(/\D+/g, ' ').trim().split(' ').pop());
    };
    const pick = async (name, option) => {
      await main().getByRole('combobox', { name, exact: true }).click();
      await page.getByRole('option', { name: option, exact: true }).click();
    };

    // 1. The totals and one line per source: site, what, how often, last success, next run, one status, cost, volume.
    await open();
    ensure((await items().count()) === 14, 'Fourteen sources: ' + (await items().count()));
    ensure((await kpi('Источников')) === 14, 'KPI «Источников»');
    ensure(
      (await main().getByText('по всем 14 источников', { exact: false }).count()) === 1,
      'The totals say what they count',
    );
    const statuses = ['Работает', 'Устарело', 'Нет данных', 'Отключён', 'Предварительные данные'];
    for (let index = 0; index < 14; index++) {
      const text = await items().nth(index).innerText();
      ensure(/Последний успех: .+/.test(text) && /Следующий запуск: .+/.test(text), 'Times of row ' + index);
      ensure(
        /\$\d/.test(text) && /\d (Б|КБ|МБ|ГБ)/.test(text),
        'Cost and volume of row ' + index + ': ' + text,
      );
      ensure(
        /Раздел: \S+/.test(text) && /Кажд\S+ |Раз в|Отключён|Расписание/.test(text),
        'Schedule of row ' + index,
      );
      ensure(
        statuses.some(label => text.includes(label)) || /Ждём|свежие/.test(text),
        'Status of row ' + index,
      );
    }
    const sites = await main().getByRole('heading', { level: 2 }).allInnerTexts();
    ensure(
      ['HSGuru', 'HSReplay', 'Firestone', 'Blizzard', 'HearthArena'].every(site => sites.includes(site)),
      'Sites: ' + sites,
    );
    checks.rows = true;

    // 1b. Full spend and volume (S17 #220): collectors outside the registry by name, the parts of the volume, sums that agree.
    const money = text => Number((/\$([\d.,]+)/.exec(text) ?? [])[1]?.replace(/,/g, ''));
    const outside = main().locator('section.sources-outside');
    await outside.getByRole('heading', { level: 2, name: 'Сборщики вне реестра' }).waitFor();
    const collectors = await outside.locator('li').allInnerTexts();
    ensure(collectors.length === 4, 'Four collectors outside the registry: ' + collectors.length);
    ensure(
      [
        'HSReplay: составы Полей сражений',
        'HSGuru: каталог колод',
        'HSReplay: арена по классам',
        'Прочие сборщики',
      ].every((name, index) => collectors[index].includes(name)),
      'Collectors are named and the dearest is first: ' + collectors.join(' | '),
    );
    const outsideSum = collectors.reduce((sum, text) => sum + money(text), 0);
    const groupSum = money(await outside.locator('.sources-group__sum').innerText());
    ensure(
      Math.abs(outsideSum - groupSum) < 0.015,
      'Collectors add up to the group: ' + outsideSum + ' vs ' + groupSum,
    );
    const registrySum = (await items().allInnerTexts()).reduce(
      (sum, text) => sum + money(/Расход за 30 дней[\s\S]*?(\$[\d.,]+)/.exec(text)?.[1] ?? ''),
      0,
    );
    const costKpi = money(
      await main().getByText('Расход за 30 дней, $', { exact: true }).first().locator('xpath=..').innerText(),
    );
    ensure(Math.abs(costKpi - (registrySum + groupSum)) < 0.03, 'KPI cost = rows + outside: ' + costKpi);
    const volumeBlock = main().locator('section.sources-volume');
    await volumeBlock.getByRole('heading', { level: 2, name: /^Из чего состоит объём/ }).waitFor();
    const partNames = await volumeBlock.locator('article h3').allInnerTexts();
    ensure(
      partNames.join() === 'Картинки и арты,База каталога,Данные API',
      'Volume parts: ' + partNames.join(),
    );
    ensure((await volumeBlock.getByText('Арты карт', { exact: true }).count()) === 1, 'Pictures by group');
    ensure(
      (await volumeBlock.getByText('Локализации', { exact: true }).count()) === 1,
      'Database by section',
    );
    ensure(
      (await volumeBlock.getByText('Разобранные матчи', { exact: true }).count()) === 1,
      'API data by store',
    );
    const text = locator => locator.innerText();
    const kpiText = async label =>
      (await text(main().getByText(label, { exact: true }).first().locator('xpath=..')))
        .split('\n')
        .pop()
        .trim();
    const sourcesItem = await text(volumeBlock.locator('li', { hasText: 'Данные источников' }));
    ensure(
      sourcesItem.includes(await kpiText('Объём данных')),
      'The sources item is the KPI «Объём данных»: ' + sourcesItem,
    );
    ensure(
      (await volumeBlock.locator('h2 small').innerText()).includes(await kpiText('Всего занято')),
      'The volume total is the KPI «Всего занято»',
    );
    ensure(
      (await text(
        volumeBlock.locator('article', { hasText: 'Картинки и арты' }).locator('header strong'),
      )) === (await kpiText('Картинки и арты')),
      'The pictures part is the KPI',
    );
    checks.fullCosts = true;

    // 2. The words of the page: no raw ids, no English statuses.
    const visible = await main().innerText();
    ensure(
      !/\b[a-z]+_[a-z0-9_]+\b/.test(visible),
      'A raw id is visible: ' + visible.match(/\b[a-z]+_[a-z0-9_]+\b/),
    );
    ensure(
      !/fetch_error|\b(stale|ok|missing|degraded|provisional|waiting|disabled)\b/.test(visible),
      'A raw status is visible',
    );
    ensure(!/NaN|undefined|null/.test(visible), 'A broken value is visible');
    checks.words = true;

    // 3. The colour of a badge is the tone of the module: green is «Работает», amber is not.
    const colors = await page.evaluate(() =>
      Object.fromEntries(
        [...document.querySelectorAll('main .ui-badge[data-color], #panel-main .ui-badge[data-color]')].map(
          badge => [badge.textContent.trim(), badge.getAttribute('data-color')],
        ),
      ),
    );
    ensure(colors['Работает'] === 'green', 'Working is green: ' + JSON.stringify(colors));
    ensure(
      colors['Устарело'] === 'amber' && colors['Нет данных'] === 'red',
      'Tones: ' + JSON.stringify(colors),
    );
    ensure(
      (await main()
        .getByRole('button', { name: /^Работают/ })
        .getAttribute('data-tone')) === 'good',
      'The KPI «Работают» is green',
    );
    checks.tones = true;

    // 4. «Требуют внимания»: the same number of rows as the KPI; by the card, by the list and by the address.
    const attention = await kpi('Требуют внимания');
    ensure(attention > 0 && attention < 14, 'Attention KPI: ' + attention);
    await main()
      .getByRole('button', { name: /^Требуют внимания/ })
      .click();
    ensure((await items().count()) === attention, 'Attention rows: ' + (await items().count()));
    ensure(page.url().includes('rows=attention'), 'Address: ' + page.url());
    ensure(
      (await main().getByText('Работает', { exact: true }).count()) === 0,
      'A working source in «Требуют внимания»',
    );
    await open('&rows=attention');
    ensure((await items().count()) === attention, 'Attention rows from the address');
    await pick('Статус', 'Все статусы');
    ensure((await items().count()) === 14 && !page.url().includes('rows='), 'Back to all: ' + page.url());
    checks.attention = true;

    // 5. Search (the address knows it as `rows_q`), status and site; they survive a reload; «Сбросить» clears them.
    await main().getByRole('searchbox', { name: 'Поиск', exact: true }).fill('матчапы');
    const found = await items().count();
    ensure(found >= 1 && found < 14, 'Search rows: ' + found);
    ensure(page.url().includes('rows_q='), 'Search is in the address: ' + page.url());
    await page.reload();
    ensure((await items().count()) === found, 'Search survives a reload');
    await main().getByRole('button', { name: 'Сбросить' }).click();
    ensure((await items().count()) === 14, 'Reset');
    await pick('Сайт', 'HSReplay');
    ensure(page.url().includes('site=hsreplay'), 'Site in the address: ' + page.url());
    ensure(
      (await main().getByRole('heading', { level: 2 }).allInnerTexts())
        .filter(name => !name.startsWith('Итоги') && !name.startsWith('Из чего'))
        .join() === 'HSReplay',
      'One site',
    );
    await pick('Статус', 'Требуют внимания');
    ensure(
      (await main()
        .getByText(/Показано \d+ из 14 источников/)
        .count()) === 1 &&
        (await main()
          .getByText(/по выбранным: \$/)
          .count()) === 1,
      'The subtotal of the chosen rows is named',
    );
    await main().getByRole('searchbox', { name: 'Поиск', exact: true }).fill('такого нет');
    await main().getByText('Ничего не найдено').waitFor();
    await main().getByRole('button', { name: 'Сбросить' }).last().click();
    ensure((await items().count()) === 14, 'Reset from the empty state');
    checks.filters = true;

    // 6. The order: by cost the dearest source is first; by default the worst status is first.
    const first = async () => (await items().first().locator('button').first().innerText()).trim();
    const defaultFirst = await first();
    await pick('Порядок', 'По расходу');
    ensure(page.url().includes('sort=cost'), 'Sort in the address: ' + page.url());
    ensure((await first()) === 'Герои Полей сражений, топ 5 %, 7 дней', 'Dearest first: ' + (await first()));
    await pick('Порядок', 'Сначала требуют внимания');
    ensure((await first()) === defaultFirst && !page.url().includes('sort='), 'Default order');
    checks.sort = true;

    // 7. The drawer: what the page is, freshness, runtime and the two ways on; Escape returns the focus.
    const title = 'Герои Полей сражений, топ 5 %, 7 дней';
    const opener = main().getByRole('button', { name: title, exact: true });
    await opener.click();
    const drawer = page.getByRole('dialog', { name: title });
    await drawer.waitFor();
    const details = await drawer.innerText();
    ensure(/Устареет через|Срок свежести истёк/.test(details), 'Freshness: ' + details);
    ensure(/Последний прогон\s+12,8 с/.test(details), 'Duration: ' + details);
    ensure(!/\b[a-z]+_[a-z0-9_]+\b/.test(details), 'A raw id in the drawer');
    const costs = await drawer.getByRole('link', { name: 'Расходы по источнику' }).getAttribute('href');
    ensure(/tab=costs&source_id=fixture_source_03$/.test(costs), 'Costs link: ' + costs);
    ensure(
      (await drawer.getByRole('link', { name: 'Запуски' }).getAttribute('href')) ===
        '/?action=sources&tab=runs',
      'Runs link',
    );
    ensure(
      (await drawer.getByRole('link', { name: 'Открыть страницу источника' }).getAttribute('target')) ===
        '_blank',
      'External link',
    );
    await page.setViewportSize({ width: 390, height: 800 });
    ensure((await overflow()) <= 0, 'Drawer at 390 widens the page: ' + (await overflow()));
    await page.screenshot({ path: output + '/sources-drawer-390.png' });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.keyboard.press('Escape');
    await drawer.waitFor({ state: 'hidden' });
    ensure(await opener.evaluate(node => node === document.activeElement), 'Focus returns to the source');
    await opener.click();
    await drawer.getByRole('link', { name: 'Расходы по источнику' }).click();
    await page.waitForURL(/tab=costs&source_id=fixture_source_03/);
    await page.getByRole('heading', { level: 1, name: 'Расходы', exact: true }).waitFor();
    checks.drawer = true;

    // 7b. `source=<id>`: an exact filter (the search `rows_q` matches substrings). One row, its details open at once,
    // no raw id in the visible text; it is cleared like the other filters.
    await open('&source=fixture_source_03&rows_q=Герои');
    const only = page.getByRole('dialog', { name: title });
    await only.waitFor();
    ensure((await items().count()) === 1, 'One source for source=: ' + (await items().count()));
    ensure(
      (await main()
        .getByText(/Показано 1 из 14 источников/)
        .count()) === 1,
      'The count names the filter',
    );
    const shownText = (await main().innerText()) + (await only.innerText());
    ensure(!/fixture_source_03|\b[a-z]+_[a-z0-9_]+\b/.test(shownText), 'A raw id for source=');
    ensure(page.url().includes('source=fixture_source_03'), 'The address keeps source=');
    await page.keyboard.press('Escape');
    await only.waitFor({ state: 'hidden' });
    ensure((await items().count()) === 1, 'Closing the details keeps the filter');
    await main().getByRole('button', { name: 'Сбросить' }).click();
    ensure(
      (await items().count()) === 14 && !page.url().includes('source='),
      'Reset clears source=: ' + page.url(),
    );
    await open('&source=no_such_source');
    await main().getByText('Ничего не найдено').waitFor();
    checks.sourceFilter = true;

    // 8. One heading per tab, the name of the tab.
    for (const [tab, name] of [
      ['costs', 'Расходы'],
      ['runs', 'Запуски'],
    ]) {
      await page.goto(root + '/?action=sources&tab=' + tab);
      await page.getByRole('heading', { level: 1, name, exact: true }).waitFor();
      ensure((await page.getByRole('heading', { level: 1 }).count()) === 1, 'One h1 in ' + tab);
    }
    await page.goto(root + '/?action=sources&tab=costs');
    const costsOutside = page.getByRole('main').locator('section.sources-outside');
    await costsOutside.getByRole('heading', { level: 2, name: 'Сборщики вне реестра' }).waitFor();
    ensure(
      (await costsOutside.getByText('HSReplay: составы Полей сражений', { exact: true }).count()) === 1,
      'Costs tab names the collectors outside the registry',
    );
    const costsText = await page.getByRole('main').innerText();
    ensure(
      !/\b[a-z]+_[a-z0-9_]+\b/.test(costsText),
      'A raw id on the costs tab: ' + costsText.match(/\b[a-z]+_[a-z0-9_]+\b/),
    );
    checks.tabs = true;

    // 9. A failing module is a message with a way to ask again; the menu stays.
    if (fixture) {
      await page.request.get(fixture + '/test/fail?modules=sources');
      await page.goto(root + '/?action=sources');
      await page
        .getByRole('alert')
        .filter({ hasText: /Не удалось|не ответил/ })
        .waitFor();
      ensure((await page.getByRole('button', { name: 'Обновить' }).count()) === 1, 'Retry button');
      await page.request.get(fixture + '/test/fail?modules=');
      await page.getByRole('button', { name: 'Обновить' }).click();
      await page.getByRole('search', { name: 'Фильтры источников' }).waitFor();
      checks.failure = true;
    }

    // 10. 1280, 1440 and 390: nothing scrolls sideways — not the page, not the list, not a table; the rows are cards on a phone.
    // The widths of the page and of every scroll container inside it, as the owner sees them.
    const sideways = () =>
      page.evaluate(() => {
        const wide = [...document.querySelectorAll('main *, #panel-main *')]
          .filter(
            node =>
              !node.closest('.sr-only, .sources-cell__label, .ui-segmented-control__viewport') &&
              // The wide table of «Расходы» (shared DataTable, 11 columns) scrolls inside its own region; the page must not.
              !(node.classList.contains('table-scroll') && node.closest('.analytics-main')) &&
              getComputedStyle(node).overflowX !== 'visible' &&
              node.scrollWidth > node.clientWidth + 1,
          )
          .map(node => node.tagName + '.' + node.className + ' +' + (node.scrollWidth - node.clientWidth));
        const root = document.documentElement;
        return {
          page: root.scrollWidth - root.clientWidth,
          wide,
          tables: document.querySelectorAll('.table-scroll').length,
        };
      });
    const noSideways = async where => {
      const now = await sideways();
      ensure(
        now.page <= 0 && now.wide.length === 0,
        'Scrolls sideways ' + where + ': ' + JSON.stringify(now),
      );
    };
    for (const width of [1280, 1440, 390]) {
      await open('', width);
      await noSideways('on the list at ' + width);
      const box = await items().first().boundingBox();
      ensure(box.x >= 0 && box.x + box.width <= width, 'Row is inside the screen at ' + width);
      await page.screenshot({ path: output + '/sources-' + width + '.png' });
      await page.screenshot({ path: output + '/sources-' + width + '-full.png', fullPage: true });
      await page.goto(root + '/?action=sources&tab=costs');
      await page.getByRole('heading', { level: 1, name: 'Расходы', exact: true }).waitFor();
      // A real ledger has ids like `hsguru_meta_matrix:standard|diamond|black_empire_ban|on_coin`: the widest case.
      await page.evaluate(() => {
        for (const details of document.querySelectorAll('.provider-breakdowns details')) details.open = true;
        for (const code of document.querySelectorAll('.provider-breakdowns code'))
          code.textContent =
            'hsguru_meta_matrix:standard|diamond|black_empire_ban|on_coin|going_first|past_week';
      });
      await noSideways('on the costs tab at ' + width);
      await page.screenshot({ path: output + '/sources-costs-' + width + '-full.png', fullPage: true });
      await page.goto(root + '/?action=sources&tab=runs');
      await page.getByRole('heading', { level: 1, name: 'Запуски', exact: true }).waitFor();
      await noSideways('on the runs tab at ' + width);
    }
    // The old table of the module (13 columns) is gone: its address opens the list.
    await page.goto(root + '/?action=analytics&stats=sources');
    await page.getByRole('search', { name: 'Фильтры источников' }).waitFor();
    ensure(
      page.url().includes('action=sources') && !page.url().includes('stats='),
      'Old address: ' + page.url(),
    );
    await open('&rows=attention', 390);
    ensure((await overflow()) <= 0, 'Horizontal scroll with the filter at 390');
    checks.noScroll = true;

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
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const fixture = process.env.PANEL_FIXTURE_ORIGIN || '';
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-sources-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'sources-browser';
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
      return JSON.stringify(await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)},${JSON.stringify(fixture)}));
    }`;
    console.log(command('run-code', code));
  } finally {
    command('close');
  }
}
