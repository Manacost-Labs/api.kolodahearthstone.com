// Filters of the statistics tabs (E26 S6b, #241): a tab switch carries format / rank / minimum games where the new tab
// has them and says which ones it dropped; Back and Forward return the previous view; on a phone the filters fold into
// «Фильтры (N)» with chips, the tabs show that they scroll, and the search has its own «Найти».
// Runs like stats-browser.mjs (fixture server and a running panel, see README):
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 PANEL_QA_OUTPUT=/tmp/stats-filters node tests/stats-filters-browser.mjs
// The playwright-cli `run-code` sandbox has no URL, Buffer, process or setTimeout: this function uses only `page`
// methods, plain strings and JSON.
export default async function verify(page, root, output) {
  const checks = {};
  const problems = [];
  page.on('pageerror', error => problems.push(error.message));
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  const shot = name => (output ? page.screenshot({ path: output + '/' + name + '.png' }) : null);
  const search = () => page.evaluate(() => Object.fromEntries(new URLSearchParams(location.search)));
  const open = async (query, width) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(root + '/?action=analytics&' + query);
    await page.getByRole('heading', { level: 1 }).waitFor();
    await page.waitForFunction(() => document.querySelector('.analytics-main')?.getAttribute('data-module'));
    await page.locator('.stats-body[data-busy="false"], .empty').first().waitFor();
  };
  const settled = async stats => {
    await page.waitForFunction(
      name => document.querySelector('.analytics-main')?.getAttribute('data-module') === name,
      stats,
    );
    await page.locator('.stats-body[data-busy="false"], .empty').first().waitFor();
  };
  const tab = name => page.getByRole('tab', { name, exact: true });
  const noScroll = () =>
    page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
  const choose = async (list, option) => {
    await page.getByRole('combobox', { name: list, exact: true }).click();
    await page.getByRole('option', { name: option, exact: true }).click();
  };
  const listText = async name => (await page.getByRole('combobox', { name, exact: true }).innerText()).trim();
  const note = () => page.locator('[data-carry-note]');
  const dump = obj => JSON.stringify(obj);

  try {
    // 1440 ---------------------------------------------------------------------------------------------------------
    await open('stats=meta', 1440);
    await choose('Формат', 'Вольный');
    await page.waitForFunction(() => location.search.includes('format=wild'));
    await choose('Ранг', 'Алмаз 4–1');
    await page.waitForFunction(() => location.search.includes('rank=diamond_4to1'));
    await choose('Минимум игр', '500');
    await page.waitForFunction(() => location.search.includes('min_games=500'));
    await settled('meta');
    await shot('meta-wild-1440');

    await tab('Архетипы HSGuru').click();
    await settled('hsguru_archetypes');
    let now = await search();
    ensure(
      now.stats === 'hsguru_archetypes' && now.format === 'wild' && now.min_games === '500',
      'carried: ' + dump(now),
    );
    ensure(
      !('rank' in now) && !('period' in now) && !('card_rank' in now),
      'a parameter the module lacks is in the address: ' + dump(now),
    );
    ensure((await listText('Формат')) === 'Вольный', 'format field does not read Wild');
    ensure(
      (await page.locator('input[name="min_games"]').inputValue()) === '500',
      'minimum games field does not read 500',
    );
    const said = await note().innerText();
    ensure(/Ранг/.test(said) && /Сохранено: Формат, Минимум игр/.test(said), 'note: ' + said);
    checks.carryToHsguru = true;
    await shot('hsguru-1440');

    // A slow answer: the old module dims while the tab waits (the tabs are aria-busy), then the new one is whole.
    await page.route('**/*_rsc=*', async route => {
      await page.waitForTimeout(1500);
      await route.continue();
    });
    await tab('Архетипы HSReplay').click();
    await page.waitForTimeout(500);
    const dimmed = await page.evaluate(() => ({
      busy: document.querySelector('.stats-tabs')?.getAttribute('aria-busy'),
      opacity: getComputedStyle(document.querySelector('.stats-body')).opacity,
      module: document.querySelector('.analytics-main')?.getAttribute('data-module'),
    }));
    ensure(
      dimmed.busy === 'true' && Number(dimmed.opacity) < 1 && dimmed.module === 'hsguru_archetypes',
      'no loading state while the tab switches: ' + dump(dimmed),
    );
    await shot('tab-loading-1440');
    await settled('archetypes');
    await page.unroute('**/*_rsc=*');
    ensure(
      Number(await page.evaluate(() => getComputedStyle(document.querySelector('.stats-body')).opacity)) ===
        1,
      'the new tab stays dimmed',
    );
    checks.tabLoading = true;
    await page.goBack();
    await settled('hsguru_archetypes');

    await page.goBack();
    await settled('meta');
    now = await search();
    ensure(
      now.stats === 'meta' && now.format === 'wild' && now.rank === 'diamond_4to1' && now.min_games === '500',
      'Back: ' + dump(now),
    );
    ensure(
      (await listText('Формат')) === 'Вольный' && (await listText('Ранг')) === 'Алмаз 4–1',
      'Back: the filters of Мета are not the same',
    );
    ensure((await note().count()) === 0, 'Back: the note of the other tab is still shown');
    await page.goForward();
    await settled('hsguru_archetypes');
    ensure((await search()).format === 'wild', 'Forward: format lost');
    checks.backForward = true;

    // Legend (the module default) is chosen on purpose; «Карты» call the rank another name and take other values.
    await page.goBack();
    await settled('meta');
    await choose('Ранг', 'Легенда');
    await page.waitForFunction(() => location.search.includes('rank=legend'));
    await tab('Карты').click();
    await settled('constructed_cards');
    now = await search();
    ensure(
      now.format === 'wild' && now.card_rank === 'legend' && !('rank' in now) && !('min_games' in now),
      'cards: ' + dump(now),
    );
    ensure(/Минимум игр/.test(await note().innerText()), 'cards: no note about the dropped minimum games');
    checks.renamedRank = true;

    // A module without format: opens, takes nothing along.
    await page.goBack();
    await settled('meta');
    await tab('Колоды').click();
    await settled('decks');
    now = await search();
    ensure(
      dump(Object.keys(now).sort()) === dump(['action', 'stats']),
      'decks: stray parameters ' + dump(now),
    );
    ensure(/Формат/.test(await note().innerText()), 'decks: no note about the dropped format');
    ensure((await page.locator('.analytics-main table tbody tr').count()) > 0, 'decks: no rows');
    checks.moduleWithoutFormat = true;
    ensure(await noScroll(), 'scroll at 1440');

    // 390 ----------------------------------------------------------------------------------------------------------
    await open('stats=meta&format=wild&rank=diamond_4to1&min_games=500', 390);
    await shot('meta-390-before-open');
    const toggle = page.locator('.stats-filters-toggle__button');
    ensure(((await toggle.innerText()) || '').includes('Фильтры (4)'), 'toggle text');
    const chips = (await page.locator('.stats-chips li').allInnerTexts()).join(' | ');
    ensure(
      chips.includes('Вольный') && chips.includes('Алмаз 4–1') && chips.includes('от 500 игр'),
      'chips: ' + chips,
    );
    ensure(
      !(await page.getByRole('combobox', { name: 'Формат', exact: true }).isVisible()),
      'the fields are open without a tap',
    );
    const top = await page
      .locator('.meta-top__row')
      .first()
      .evaluate(node => node.getBoundingClientRect().top + scrollY);
    ensure(top <= 844, 'the first row of the top 10 starts at ' + top + ' px');
    checks.collapsed = true;
    await toggle.click();
    ensure((await toggle.getAttribute('aria-expanded')) === 'true', 'aria-expanded');
    ensure(
      await page.getByRole('combobox', { name: 'Формат', exact: true }).isVisible(),
      'panel does not open',
    );
    await shot('meta-390-open');
    await choose('Формат', 'Стандарт');
    await page.waitForFunction(() => location.search.includes('format=standard'));
    await settled('meta');
    // The page is rebuilt by the new address, the panel is not: still open, focus on its button.
    ensure((await toggle.getAttribute('aria-expanded')) === 'true', 'the panel closed after a choice');
    ensure(
      await page.evaluate(() => document.activeElement?.classList.contains('stats-filters-toggle__button')),
      'the focus is not on «Фильтры» after a choice',
    );
    // Escape right after a choice (no Tab in between): the focus is on the button, which folds the panel too.
    await page.keyboard.press('Escape');
    ensure(
      (await toggle.getAttribute('aria-expanded')) === 'false',
      'Escape right after a choice does not fold the panel',
    );
    ensure(
      await page.evaluate(() => document.activeElement?.classList.contains('stats-filters-toggle__button')),
      'Escape right after a choice: the focus left «Фильтры»',
    );
    await toggle.click();
    await choose('Минимум игр', '250');
    await page.waitForFunction(() => location.search.includes('min_games=250'));
    await settled('meta');
    ensure(
      await page.getByRole('combobox', { name: 'Ранг', exact: true }).isVisible(),
      'closed after the second choice',
    );
    // Escape folds the panel and the focus is on the button.
    await page.getByRole('combobox', { name: 'Ранг', exact: true }).focus();
    await page.keyboard.press('Escape');
    ensure((await toggle.getAttribute('aria-expanded')) === 'false', 'Escape does not fold the panel');
    ensure(
      await page.evaluate(() => document.activeElement?.classList.contains('stats-filters-toggle__button')),
      'Escape: the focus is not on «Фильтры»',
    );
    checks.panelStaysOpen = true;
    // Sorting is not a filter: not in the count, not a chip.
    await open('stats=hsguru_archetypes&sort=winrate', 390);
    // The old page may still be in the DOM for a moment after a route change.
    await page.waitForFunction(() => document.querySelectorAll('.stats-filters-toggle__button').length === 1);
    const sortToggle = await page.locator('.stats-filters-toggle__button').innerText();
    const sortChips = (await page.locator('.stats-chips li').allInnerTexts()).join(' | ');
    ensure(
      /Фильтры \(2\)/.test(sortToggle) && !/Винрейт|убыванию|Сортировка/.test(sortChips),
      'sort counted: ' + sortToggle + ' / ' + sortChips,
    );
    checks.sortNotCounted = true;
    ensure(await noScroll(), 'scroll at 390 (open panel)');
    checks.phoneFilters = true;

    // Tabs: the edge says there is more; the active tab is whole inside the track.
    const track = page.locator('.stats-tabs .ui-tabs__list');
    ensure((await track.getAttribute('data-fade-end')) !== null, 'no scroll mark on the tabs');
    ensure(
      (await page.evaluate(
        () => getComputedStyle(document.querySelector('.stats-tabs'), '::after').content,
      )) !== 'none',
      'no arrow at the edge of the tabs',
    );
    await open('stats=constructed_cards', 390);
    const inside = await page.evaluate(() => {
      const list = document.querySelector('.stats-tabs .ui-tabs__list').getBoundingClientRect();
      const active = document.querySelector('.stats-tabs [aria-selected="true"]').getBoundingClientRect();
      return active.left >= list.left - 1 && active.right <= list.right + 1;
    });
    ensure(inside, 'the active tab is cut by the edge of the track');
    await shot('tabs-390-last');
    checks.phoneTabs = true;

    // Search with a visible button.
    await open('stats=bg_heroes', 390);
    await page.locator('.stats-filters-toggle__button').click();
    const find = page.getByRole('button', { name: 'Найти', exact: true });
    ensure(await find.isVisible(), 'no «Найти»');
    ensure(!/Enter — найти/.test(await page.locator('.stats-filters').innerText()), 'the Enter hint is back');
    await shot('bg-heroes-390-open');
    await page.locator('input[name="q"]').fill('Хиро');
    await find.click();
    await page.waitForFunction(() => new URLSearchParams(location.search).get('q') === 'Хиро');
    checks.searchButton = true;
    // A long search with an emoji right where a cut would fall: the chip keeps the whole text, no hydration errors.
    const consoleErrors = [];
    page.on('console', message => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    const emoji = 'абвгдежзийклмнопрстуфх😀ц';
    await open('stats=bg_heroes&q=' + encodeURIComponent(emoji), 390);
    const chip = page.locator('.stats-chips li[data-chip="q"]');
    ensure((await chip.getAttribute('title')) === '«' + emoji + '»', 'emoji chip title');
    ensure((await chip.textContent()) === '«' + emoji + '»', 'emoji chip text is cut');
    ensure(
      !consoleErrors.some(text => /hydrat|418|did not match/i.test(text)),
      'hydration errors: ' + consoleErrors.join('; '),
    );
    ensure(await noScroll(), 'scroll at 390 (emoji chip)');
    checks.emojiChip = true;
    ensure(await noScroll(), 'scroll at 390 (bg_heroes)');
    await open('stats=bg_heroes', 1440);
    ensure(await noScroll(), 'scroll at 1440 (bg_heroes)');
    ensure(
      (await page.locator('.stats-filters-toggle__button').count()) === 1 &&
        !(await page.locator('.stats-filters-toggle__button').isVisible()),
      'the phone toggle is drawn at 1440',
    );
    checks.noHorizontalScroll = true;
    ensure(problems.length === 0, 'Uncaught browser errors: ' + problems.join('; '));
    checks.noUncaughtErrors = true;
  } finally {
    await page.setViewportSize({ width: 1440, height: 900 });
  }
  return checks;
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-stats-filters-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'stats-filters-browser';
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
    const out = command('run-code', code);
    console.log(out);
    if (/### Error|Error:/.test(out)) process.exitCode = 1;
  } finally {
    command('close');
  }
}
