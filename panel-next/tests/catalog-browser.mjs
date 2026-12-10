export default async function verify(page, root, output) {
  const checks = {};
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  // The playwright-cli `run-code` sandbox has no URL/URLSearchParams: plain string parsing of the address.
  const query = address => {
    const map = new Map();
    for (const pair of (address.split('#')[0].split('?')[1] ?? '').split('&')) {
      if (!pair) continue;
      const [key, ...rest] = pair.split('=');
      map.set(decodeURIComponent(key), decodeURIComponent(rest.join('=').replace(/\+/g, ' ')));
    }
    return {
      get: name => (map.has(name) ? map.get(name) : null),
      has: name => map.has(name),
    };
  };
  const settled = () =>
    page.waitForFunction(
      () => document.querySelector('.catalog-results')?.getAttribute('aria-busy') === 'false',
    );
  const load = async query => {
    await page.goto(root + '/?' + query);
    await settled();
  };
  await page.setViewportSize({ width: 1440, height: 760 });
  await load('view=grid');
  await page.evaluate(() => {
    window.uxHeader = document.querySelector('.ui-app-shell__header');
    window.uxInput = document.querySelector('input[name=q]');
  });
  const search = page.getByRole('searchbox', { name: 'Поиск карт' });
  await search.fill('BG_FIXTURE_1');
  await page.waitForFunction(
    () => document.querySelector('.catalog-results')?.getAttribute('aria-busy') === 'true',
  );
  ensure((await page.locator('.card-tile').count()) === 15, 'Old results disappeared during refresh');
  ensure(
    await page.evaluate(() => document.activeElement === window.uxInput),
    'Search lost focus while refreshing',
  );
  await search.fill('BG_FIXTURE_2');
  await settled();
  ensure((await search.inputValue()) === 'BG_FIXTURE_2', 'Old response replaced newer search input');
  ensure(
    await page.evaluate(() => window.uxInput === document.querySelector('input[name=q]')),
    'Search node was remounted',
  );
  ensure(query(page.url()).get('q') === 'BG_FIXTURE_2', 'Latest search did not win');
  checks.searchAndStaleResponses = true;
  await load('view=grid');
  await page.getByRole('combobox', { name: 'Уровень таверны' }).click();
  await page.getByRole('option', { name: 'Уровень 2', exact: true }).click();
  await page.getByRole('combobox', { name: 'Тип существа' }).click();
  await page.getByRole('option', { name: 'Зверь', exact: true }).click();
  await settled();
  ensure(
    query(page.url()).get('tier') === '2' && query(page.url()).get('creature_type') === 'beast',
    'Rapid filter changes overwrote one another',
  );
  checks.rapidFilters = true;
  await load('view=grid');
  const searches = [];
  const track = request => {
    const params = query(request.url());
    if (params.get('q') === 'BG_FIXTURE_24' && params.has('_rsc')) searches.push(request.url());
  };
  page.on('request', track);
  await search.fill('BG_FIXTURE_24');
  await search.press('Enter');
  await settled();
  await page.waitForTimeout(450);
  page.off('request', track);
  ensure(searches.length === 1, 'Enter left a duplicate debounced request: ' + searches.length);
  checks.enterCancelsDebounce = true;
  await load('view=grid');
  await page
    .getByRole('navigation', { name: 'Страницы каталога' })
    .getByRole('button', { name: 'Страница 2', exact: true })
    .click();
  await settled();
  ensure(query(page.url()).get('page') === '2', 'Pagination did not navigate');
  await page.goBack();
  await settled();
  ensure(!query(page.url()).has('page'), 'Browser Back did not restore the previous page');
  checks.history = true;
  await page
    .getByRole('navigation', { name: 'Страницы каталога' })
    .getByRole('button', { name: 'Страница 2', exact: true })
    .click();
  await settled();
  await search.fill('UNSENT_SEARCH');
  await page.goBack();
  await settled();
  await page.waitForTimeout(750);
  ensure(
    !query(page.url()).has('q') && !query(page.url()).has('page'),
    'An old debounce overrode browser Back',
  );
  checks.backCancelsDebounce = true;
  await page
    .getByRole('navigation', { name: 'Страницы каталога' })
    .getByRole('button', { name: 'Страница 2', exact: true })
    .click();
  await settled();
  const originalUrl = page.url();
  await page.evaluate(() => {
    window.uxHeader = document.querySelector('.ui-app-shell__header');
    window.scrollTo(0, 380);
  });
  const originalY = await page.evaluate(() => window.scrollY);
  await page
    .getByRole('navigation', { name: 'Разделы панели' })
    .getByRole('link', { name: 'Источники данных' })
    .click();
  await page.waitForFunction(
    () => location.search.includes('action=sources') && document.querySelector('#panel-main h1'),
  );
  ensure(
    await page.evaluate(() => window.uxHeader === document.querySelector('.ui-app-shell__header')),
    'Header remounted between sections',
  );
  await page
    .getByRole('navigation', { name: 'Разделы панели' })
    .getByRole('link', { name: 'Карты БГ (редактор)' })
    .click();
  await settled();
  await page.waitForTimeout(100);
  ensure(page.url() === originalUrl, 'Returning to catalogue lost its URL');
  ensure(
    Math.abs((await page.evaluate(() => window.scrollY)) - originalY) < 3,
    'Returning to catalogue lost scroll position',
  );
  checks.sectionReturn = { scroll: originalY, headerStable: true };
  await search.fill('UNSENT_SEARCH');
  await page
    .getByRole('navigation', { name: 'Разделы панели' })
    .getByRole('link', { name: 'Источники данных' })
    .click();
  await page.waitForFunction(
    () => location.search.includes('action=sources') && document.querySelector('#panel-main h1'),
  );
  await page.waitForTimeout(750);
  ensure(query(page.url()).get('action') === 'sources', 'A search timer overrode section navigation');
  await page
    .getByRole('navigation', { name: 'Разделы панели' })
    .getByRole('link', { name: 'Карты БГ (редактор)' })
    .click();
  await settled();
  checks.sectionChangeCancelsDebounce = true;
  await page.locator('.card-tile').first().click();
  await page.locator('dialog[open]').waitFor();
  const width = await page.evaluate(() => document.documentElement.clientWidth);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog[open]'));
  ensure(
    await page.evaluate(() => document.activeElement.classList.contains('card-tile')),
    'Modal did not restore focus',
  );
  ensure(
    width === (await page.evaluate(() => document.documentElement.clientWidth)),
    'Modal changed page width',
  );
  checks.modalFocusAndWidth = true;
  for (const [name, selector] of [
    ['Плитки', '.deck-tile'],
    ['Таблица', 'tbody tr'],
    ['Карточки', '.card-tile'],
  ]) {
    await page.getByRole('radio', { name, exact: true }).click();
    await settled();
    ensure((await page.locator(selector).count()) > 0, 'View did not change: ' + name);
    const view = query(page.url()).get('view');
    // The bare `/` is the overview since the navigation rework; the catalogue is `/?action=list`.
    await page.goto(root + '/?action=list');
    await settled();
    ensure(query(page.url()).get('view') === view, 'Remembered view did not load: ' + view);
  }
  checks.allViewModesRemembered = true;
  await search.fill('НЕТ_ТАКОЙ_КАРТЫ');
  await settled();
  // Wait until the debounce has actually applied, not merely until the old screen is idle.
  await page.waitForFunction(() => location.search.includes('q=') && document.querySelector('.empty'));
  ensure(await page.locator('.empty').isVisible(), 'Missing empty state');
  await search.fill('М');
  await page.waitForFunction(
    () =>
      new URLSearchParams(location.search).get('q') === 'М' &&
      document.querySelector('.catalog-results').getAttribute('aria-busy') === 'false',
  );
  ensure((await page.locator('.card-tile').count()) > 0, 'Single-character search was ignored');
  checks.emptyAndSingleCharacterSearch = true;
  await page.evaluate(() => localStorage.setItem('hsDataTheme-v3', 'light'));
  await load('view=tiles');
  ensure(
    await page.evaluate(() => document.documentElement.dataset.mode === 'light'),
    'Saved theme not applied',
  );
  await page.evaluate(() => localStorage.setItem('hsDataTheme-v3', 'dark'));
  await load('view=tiles');
  await page.screenshot({ path: output + '/desktop.png' });
  for (const width of [320, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    ensure(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      'Horizontal page overflow at ' + width,
    );
  }
  checks.responsive = true;
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.locator('.deck-tile').first().click();
  await page.locator('dialog[open]').waitFor();
  ensure(
    (await page
      .locator('dialog')
      .first()
      .evaluate(el => getComputedStyle(el).animationName)) === 'none',
    'Reduced motion still animates the dialog',
  );
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog[open]'));
  checks.reducedMotion = true;
  // Closing a shared card uses asynchronous Back; wait for its URL before navigating again.
  await page.waitForFunction(() => !new URLSearchParams(location.search).has('card'));
  // ---- card inspector (E25 S7): groups, Russian values, no tags, all fields open ----------------------
  // Fixture card CORE_EX1_012 carries engine codes (MINION, LEGENDARY, DEATHRATTLE, CORE) and tagged text.
  for (const [width, height] of [
    [1440, 900],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    await load('card_type=constructed&view=grid&card=CORE_EX1_012');
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    await dialog.getByRole('heading', { name: 'Параметры', exact: true }).waitFor();
    for (const group of ['Основное', 'Параметры', 'Текст', 'Идентификаторы', 'Ещё'])
      ensure(
        await dialog.getByRole('heading', { name: group, exact: true }).isVisible(),
        'No group «' + group + '» at ' + width,
      );
    const shown = await dialog.innerText();
    for (const word of [
      'Предсмертный хрип',
      'Урон от заклинаний',
      'Основные наборы',
      'Легендарная',
      'Нежить',
    ])
      ensure(shown.includes(word), 'Card tab misses «' + word + '» at ' + width);
    const codes = shown
      .replaceAll('CORE_EX1_012', '')
      .split(/[^A-Za-z0-9_]+/)
      .filter(token => token !== 'JSON' && /^[A-Z][A-Z0-9_]{3,}$/.test(token));
    ensure(codes.length === 0, 'Latin codes on the card tab at ' + width + ': ' + codes.join(', '));
    ensure(!/[<>]|\[x\]/.test(shown), 'Tags or markers on the card tab at ' + width);
    const keywords = await dialog
      .getByRole('list', { name: 'Механики' })
      .getByRole('listitem')
      .allInnerTexts();
    ensure(keywords.join('|') === 'Предсмертный хрип|Урон от заклинаний', 'Keywords: ' + keywords.join('|'));
    const flavor = dialog.locator('.inspector-flavor');
    ensure(
      (await flavor.innerText()).replace(/\u00a0/g, ' ') ===
        'Он отвечает за ежегодный кровавый бал в Монастыре Алого ордена.',
      'Flavor text: ' + (await flavor.innerText()),
    );
    ensure(
      (await flavor.evaluate(node => getComputedStyle(node).fontStyle)) === 'italic',
      'Flavor is not italic',
    );
    // «Все поля» is open with no click: Russian labels, text without tags; service columns only in JSON.
    const fields = dialog.getByRole('tabpanel', { name: 'Все поля' });
    ensure(await fields.isVisible(), 'All fields are hidden at ' + width);
    const list = await fields.innerText();
    ensure(list.includes('Текст RU') && list.includes('Основные наборы'), 'All fields lack Russian labels');
    ensure(
      list.includes('Предсмертный хрип: вы берёте карту.') && !/[<>]|\[x\]/.test(list),
      'text_ru is not readable in all fields',
    );
    ensure(!list.includes('f3a9c2d1') && !list.includes('referenced_tags'), 'Service columns in all fields');
    await dialog.getByRole('tab', { name: 'JSON API' }).click();
    const json = await dialog.locator('pre').innerText();
    ensure(json.includes('"source_hash": "f3a9c2d1"'), 'Service columns are missing from JSON API');
    ensure(
      !(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)),
      'Horizontal scroll at ' + width,
    );
    await dialog.getByRole('tab', { name: 'Все поля' }).click();
    await page.screenshot({ path: output + '/inspector-' + width + '.png' });
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
  }
  checks.cardInspectorGroups = true;
  // ---- card gallery (E25 S8): all versions of a card, lazily, with a keyboard -----------------------------
  const until = async (label, fn, arg) => {
    try {
      await page.waitForFunction(fn, arg, { timeout: 10000 });
    } catch {
      throw Error('Timed out waiting for: ' + label);
    }
  };
  const uploads = [];
  page.on('request', request => {
    if (request.url().startsWith('https://api.kolodahearthstone.com/uploads/'))
      uploads.push(request.url().split('/uploads/')[1]);
  });
  await page.route('https://api.kolodahearthstone.com/**', route => {
    const url = route.request().url();
    if (/\.(webm|mp4)(\?|$)/.test(url)) return route.fulfill({ status: 404, body: '' });
    return route.fulfill({
      status: 200,
      contentType: 'image/svg+xml',
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="560"><rect width="400" height="560" rx="28" fill="#5b6fb0"/></svg>',
    });
  });
  // Opening a card fetches no clip at all, whatever tab is shown (the «Изображения» tab used to preload them).
  const clips = [];
  page.on('request', request => {
    if (/\.(webm|mp4)(\?|$)/.test(request.url())) clips.push(request.url());
  });
  const kinds = [
    'Обычная',
    'Полный арт',
    'Горизонтальный арт',
    'Золотая',
    'Сигнатурная',
    'Бриллиантовая',
    'Золотая · анимация',
    'Бриллиантовая · анимация',
  ];
  for (const [width, height] of [
    [1440, 900],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    uploads.length = 0;
    clips.length = 0;
    await load('card_type=constructed&view=grid&card=CORE_EX1_012');
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    const group = dialog.getByRole('radiogroup', { name: 'Арты карты' });
    const options = group.getByRole('radio');
    ensure((await options.count()) === kinds.length, 'Gallery thumbnails at ' + width);
    ensure(
      (await options.allInnerTexts()).map(text => text.trim()).join('|') === kinds.join('|'),
      'Gallery captions: ' + (await options.allInnerTexts()).join('|'),
    );
    ensure(
      (await options.first().getAttribute('aria-checked')) === 'true',
      'The first picture is not chosen at ' + width,
    );
    const stage = dialog.locator('.inspector-art');
    const stageSrc = () => stage.locator('img').first().getAttribute('src');
    await stage.locator('img').first().waitFor();
    ensure((await stageSrc()).endsWith('/cards/BG26_146.png'), 'Stage shows ' + (await stageSrc()));
    // Lazy: the gallery has no clip until one is chosen, and no picture is requested twice.
    ensure(clips.length === 0, 'Opening the card requested clips: ' + clips.join(', '));
    ensure((await stage.locator('video').count()) === 0, 'A clip is in the stage before it was chosen');
    const pictures = uploads.filter(name => !/\.(webm|mp4)/.test(name));
    ensure(
      new Set(pictures).size === pictures.length,
      'A picture was requested twice: ' + pictures.join(', '),
    );
    ensure(!(await stage.evaluate(node => node.hasAttribute('data-golden'))), 'Golden background on plain');
    for (const [name, file] of [
      ['Золотая', 'CORE_EX1_012_gold.png'],
      ['Сигнатурная', 'CORE_EX1_012_signature.png'],
      ['Бриллиантовая', 'CORE_EX1_012_diamond.png'],
      ['Горизонтальный арт', 'crop/CORE_EX1_012.jpg'],
    ]) {
      await group.getByRole('radio', { name, exact: true }).click();
      await until(
        'art in the stage after a click',
        file => document.querySelector('.inspector-art img')?.getAttribute('src')?.endsWith(file),
        file,
      );
    }
    await group.getByRole('radio', { name: 'Золотая', exact: true }).click();
    ensure(await stage.evaluate(node => node.hasAttribute('data-golden')), 'Golden has no golden background');
    // A clip: still frame as poster, no autoplay, sound off.
    await group.getByRole('radio', { name: 'Бриллиантовая · анимация', exact: true }).click();
    const video = stage.locator('video');
    await video.waitFor();
    const clip = await video.evaluate(node => ({
      poster: node.getAttribute('poster'),
      src: node.getAttribute('src'),
      muted: node.muted,
      paused: node.paused,
      autoplay: node.autoplay,
      preload: node.preload,
      label: node.getAttribute('aria-label'),
    }));
    ensure(clip.poster.endsWith('CORE_EX1_012_diamond.png'), 'Clip poster: ' + clip.poster);
    ensure(clip.src.endsWith('CORE_EX1_012_diamond.webm'), 'Clip source: ' + clip.src);
    ensure(
      clip.muted && clip.paused && !clip.autoplay && clip.preload === 'none',
      'Clip autoplays or has sound',
    );
    ensure(clip.label.includes('Бриллиантовая · анимация'), 'Clip has no name: ' + clip.label);
    // Arrows inside the strip page through the arts and leave the card list alone ...
    await group.getByRole('radio', { name: 'Обычная', exact: true }).focus();
    await page.keyboard.press('ArrowRight');
    ensure(
      (await group.getByRole('radio', { name: 'Полный арт', exact: true }).getAttribute('aria-checked')) ===
        'true',
      'ArrowRight in the strip does not choose the next art',
    );
    ensure(
      await page.evaluate(() => document.activeElement?.textContent?.includes('Полный арт')),
      'Focus did not follow the chosen art',
    );
    await page.keyboard.press('End');
    ensure(
      (await options.last().getAttribute('aria-checked')) === 'true',
      'End in the strip does not choose the last art',
    );
    await page.keyboard.press('ArrowRight');
    ensure((await options.first().getAttribute('aria-checked')) === 'true', 'The strip does not wrap around');
    ensure(query(page.url()).get('card') === 'CORE_EX1_012', 'Arrows in the strip changed the card');
    ensure(
      (await group.locator('[role=radio][tabindex="0"]').count()) === 1,
      'The strip has not exactly one tab stop',
    );
    // ... and outside the strip they still page through the cards.
    await dialog.getByRole('heading', { name: 'Параметры', exact: true }).click();
    await page.keyboard.press('ArrowRight');
    await until(
      'next card after ArrowRight',
      () =>
        new URLSearchParams(location.search).get('card') !== 'CORE_EX1_012' &&
        document.querySelector('dialog[open]')?.getAttribute('aria-label') !== 'Маг крови Талнос',
    );
    await page.keyboard.press('ArrowLeft');
    await until(
      'back to the card after ArrowLeft',
      () => new URLSearchParams(location.search).get('card') === 'CORE_EX1_012',
    );
    // Large view: a second dialog; arrows page through the arts only; Escape closes just that dialog.
    await dialog
      .last()
      .getByRole('button', { name: /^Открыть крупно/ })
      .click();
    await until('large view opened', () => document.querySelectorAll('dialog[open]').length === 2);
    const zoomed = page.locator('dialog[open]').last();
    const zoomLabel = () => zoomed.getAttribute('aria-label');
    const first = await zoomLabel();
    ensure(first.includes('Обычная'), 'Large view caption: ' + first);
    ensure(await zoomed.locator('img.card-media__full').isVisible(), 'Large view has no picture');
    await page.keyboard.press('ArrowRight');
    ensure((await zoomLabel()).includes('Полный арт'), 'Arrow in the large view: ' + (await zoomLabel()));
    ensure(query(page.url()).get('card') === 'CORE_EX1_012', 'Arrow in the large view moved the card');
    if (width === 1440) await page.screenshot({ path: output + '/gallery-large-' + width + '.png' });
    await page.keyboard.press('Escape');
    await until('only the large view closed', () => document.querySelectorAll('dialog[open]').length === 1);
    ensure(
      !(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)),
      'Gallery: horizontal scroll at ' + width,
    );
    ensure(
      await group.evaluate(node => node.scrollWidth <= node.clientWidth),
      'The strip overflows sideways at ' + width,
    );
    await group.getByRole('radio', { name: 'Бриллиантовая', exact: true }).click();
    await until('diamond in the stage', () =>
      document.querySelector('.inspector-art img')?.getAttribute('src')?.endsWith('_diamond.png'),
    );
    await page.screenshot({ path: output + '/gallery-' + width + '.png' });
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
  }
  // A card with one picture: the picture alone, no empty thumbnails.
  await page.setViewportSize({ width: 1440, height: 900 });
  await load('card_type=constructed&view=grid&q=PLAIN&card=CORE_PLAIN_001');
  const plain = page.getByRole('dialog');
  await plain.waitFor();
  await plain.locator('.inspector-art img').first().waitFor();
  ensure((await plain.getByRole('radiogroup', { name: 'Арты карты' }).count()) === 0, 'One art has a strip');
  ensure((await plain.locator('.card-media__option').count()) === 0, 'One art has thumbnails');
  ensure((await plain.locator('.inspector-art img').count()) === 1, 'One art shows several pictures');
  await page.keyboard.press('Escape');
  await plain.waitFor({ state: 'detached' });
  checks.cardGallery = true;
  await page.goto(root + '/?view=tiles&q=__fixture_error__');
  await page.getByRole('heading', { name: 'Не удалось загрузить панель' }).waitFor();
  ensure(
    await page.locator('.ui-app-shell__header').isVisible(),
    'Server error removed the workspace header',
  );
  await page.getByRole('button', { name: 'Повторить', exact: true }).click();
  await settled();
  ensure(await page.locator('.empty').isVisible(), 'Retry did not recover after a server error');
  checks.errorAndRetry = true;
  await load('view=tiles');
  ensure(pageErrors.length === 0, 'Uncaught browser errors: ' + pageErrors.join('; '));
  checks.noUncaughtErrors = true;
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: output + '/mobile.png' });
  await page.evaluate(value => {
    window.catalogQaResults = value;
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
  const session = 'catalog-regression';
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
    console.log(command('eval', '() => window.catalogQaResults'));
  } finally {
    command('close');
  }
}
