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
    await load('card_type=coin&view=grid&card=CORE_EX1_012');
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
  await load('card_type=coin&view=grid&q=PLAIN&card=CORE_PLAIN_001');
  const plain = page.getByRole('dialog');
  await plain.waitFor();
  await plain.locator('.inspector-art img').first().waitFor();
  ensure((await plain.getByRole('radiogroup', { name: 'Арты карты' }).count()) === 0, 'One art has a strip');
  ensure((await plain.locator('.card-media__option').count()) === 0, 'One art has thumbnails');
  ensure((await plain.locator('.inspector-art img').count()) === 1, 'One art shows several pictures');
  await page.keyboard.press('Escape');
  await plain.waitFor({ state: 'detached' });
  checks.cardGallery = true;
  // The same record in a card section: only its arts, and no render or clip is requested.
  uploads.length = 0;
  await load('card_type=constructed&view=grid&card=CORE_EX1_012');
  const artOnly = page.getByRole('dialog');
  await artOnly.waitFor();
  await artOnly.locator('.inspector-art img').first().waitFor();
  ensure(
    (
      await artOnly
        .getByRole('radio')
        .filter({ hasText: /арт|Обычная|Золотая|анимация/ })
        .allInnerTexts()
    )
      .map(text => text.trim())
      .join('|') === 'Полный арт|Горизонтальный арт',
    'A card shows more than its arts',
  );
  await artOnly.getByRole('tab', { name: /^Изображения/ }).click();
  await page.waitForTimeout(500);
  ensure(
    uploads.length > 0 && uploads.every(name => /^(art|crop)\//.test(name)),
    'A card requested a finished picture: ' + uploads.join(', '),
  );
  await page.screenshot({ path: output + '/card-arts-1440.png' });
  await page.keyboard.press('Escape');
  await artOnly.waitFor({ state: 'detached' });
  checks.cardArtsOnly = true;
  // ---- Table view (#243): the server orders the whole section, «Колонки», «Карта», «Код DBF» ----
  const tableRows = () =>
    page.evaluate(() =>
      [...document.querySelectorAll('.catalog-table tbody tr')].map(row => ({
        name: row.querySelector('.row-name strong')?.textContent?.trim() ?? '',
        cells: [...row.querySelectorAll('td')].map(cell => cell.textContent?.trim() ?? ''),
      })),
    );
  const columnTexts = () =>
    page.evaluate(() =>
      [...document.querySelectorAll('.catalog-table thead th')].map(th => th.textContent.trim()),
    );
  const sortOf = () =>
    page.evaluate(() => {
      const th = document.querySelector(
        '.catalog-table thead th[aria-sort="ascending"], .catalog-table thead th[aria-sort="descending"]',
      );
      return th ? th.textContent.trim() + ':' + th.getAttribute('aria-sort') : '';
    });
  const tableQuery = 'card_type=constructed&view=list';
  await page.setViewportSize({ width: 1440, height: 900 });
  await load(tableQuery + '&per_page=150');
  const everyName = (await tableRows()).map(row => row.name);
  const collator = new Intl.Collator('ru', { numeric: true });
  const sortedNames = [...everyName].sort(collator.compare);
  await load(tableQuery + '&per_page=5');
  const defaultFirstPage = (await tableRows()).map(row => row.name);
  ensure(everyName.length > 10, 'The fixture section has one page only');
  ensure(
    !defaultFirstPage.includes(sortedNames.at(-1)),
    'The end of the alphabet is on the first page by default: the check proves nothing',
  );
  const headers = await columnTexts();
  ensure(headers[0] === 'Карта', 'The first column is called «Карта»: ' + headers[0]);
  ensure(!headers.includes('DBF'), 'A bare «DBF» header');
  const nameHeader = page.locator('.catalog-table thead th').first().getByRole('button', { name: 'Карта' });
  await nameHeader.click();
  await settled();
  ensure(
    query(page.url()).get('rows_sort') === 'name' && query(page.url()).get('rows_dir') === 'asc',
    'Address after the first click: ' + page.url(),
  );
  ensure((await sortOf()) === 'Карта:ascending', 'aria-sort after the first click: ' + (await sortOf()));
  ensure(
    (await tableRows())[0].name === sortedNames[0],
    'The first page does not start with the start of the alphabet of the whole section',
  );
  await nameHeader.click();
  await settled();
  ensure(query(page.url()).get('rows_dir') === 'desc', 'The second click did not flip the direction');
  ensure((await sortOf()) === 'Карта:descending', 'aria-sort after the second click');
  ensure(
    (await tableRows())[0].name === sortedNames.at(-1),
    'Descending does not start with the end of the whole alphabet: ' + (await tableRows())[0].name,
  );
  ensure(
    (await page.locator('.catalog-table thead th[aria-sort="descending"] svg').count()) === 1,
    'No arrow on the sorted header',
  );
  ensure(
    (await page.locator('.catalog-table thead th[aria-sort="none"]').count()) > 3,
    'Other headers are not aria-sort none',
  );
  // Reload and Back/Forward keep the order; a page change keeps it too.
  await page.reload();
  await settled();
  ensure((await tableRows())[0].name === sortedNames.at(-1), 'Reload lost the order');
  ensure((await sortOf()) === 'Карта:descending', 'Reload lost aria-sort');
  await page.getByRole('button', { name: 'Следующая страница' }).click();
  await settled();
  ensure(
    query(page.url()).get('rows_sort') === 'name' && query(page.url()).get('page') === '2',
    'Paging dropped the order: ' + page.url(),
  );
  ensure(
    (await tableRows())[0].name === sortedNames.at(-6),
    'Page 2 is not the next five of the descending order',
  );
  // Back is a navigation of its own: wait for the address first, then for the result to settle.
  const sorted = direction =>
    page.waitForFunction(
      value => document.querySelector('.catalog-table thead th[aria-sort="' + value + '"]'),
      direction,
    );
  await page.goBack();
  await page.waitForFunction(() => !location.search.includes('page=2'));
  await settled();
  await sorted('descending');
  ensure((await tableRows())[0].name === sortedNames.at(-1), 'Back lost the order');
  await page.goBack();
  await page.waitForFunction(() => location.search.includes('rows_dir=asc'));
  await settled();
  await sorted('ascending');
  ensure((await tableRows())[0].name === sortedNames[0], 'Back to the ascending click lost the order');
  await page.goForward();
  await page.waitForFunction(() => location.search.includes('rows_dir=desc'));
  await settled();
  await sorted('descending');
  ensure((await tableRows())[0].name === sortedNames.at(-1), 'Forward lost the order');
  checks.tableSortsWholeSection = true;
  // Empty values come last in both directions («Мана»: only the first two cards have one).
  await load(tableQuery + '&per_page=150');
  const manaHeader = page.locator('.catalog-table thead th').filter({ hasText: 'Мана' }).getByRole('button');
  for (const direction of ['asc', 'desc']) {
    await manaHeader.click();
    await settled();
    ensure(query(page.url()).get('rows_dir') === direction, 'Mana click ' + direction + ': ' + page.url());
    const mana = (await tableRows()).map(row => row.cells[3]);
    const filled = mana.filter(value => value !== '—');
    ensure(filled.length > 0 && filled.length < mana.length, 'The fixture needs both filled and empty mana');
    ensure(
      mana.slice(0, filled.length).every(value => value !== '—') &&
        mana.slice(filled.length).every(value => value === '—'),
      'Empty mana is not last when ' + direction + ': ' + mana.join(','),
    );
    const edge = direction === 'asc' ? Math.min(...filled.map(Number)) : Math.max(...filled.map(Number));
    ensure(Number(mana[0]) === edge, 'Mana order ' + direction);
  }
  // A column the server cannot sort has no button, and an unknown rows_sort is ignored.
  ensure(
    (await page
      .locator('.catalog-table thead th')
      .filter({ hasText: 'Форматы' })
      .getByRole('button')
      .count()) === 0,
    'Formats has a sort button',
  );
  await load(tableQuery + '&per_page=5&rows_sort=nope%27%3B--&rows_dir=desc');
  ensure((await sortOf()) === '', 'An unknown sort column is marked as sorted');
  checks.tableEmptyLast = true;
  // «Колонки»: hide and return a column; the first one is not on the list.
  await load(tableQuery);
  const columnsButton = page.getByRole('button', { name: /Колонки/ });
  await columnsButton.click();
  const menuNames = (await page.getByRole('menuitemcheckbox').allInnerTexts()).map(text => text.trim());
  ensure(
    !menuNames.includes('Карта') && menuNames.includes('Обновлено') && menuNames.includes('Мана'),
    'Columns menu: ' + menuNames.join(' | '),
  );
  await page.getByRole('menuitemcheckbox', { name: 'Обновлено' }).click();
  await page.keyboard.press('Escape');
  const afterHide = await columnTexts();
  ensure(!afterHide.includes('Обновлено'), 'The hidden column is still shown');
  ensure(afterHide[0] === 'Карта', 'The first column went missing');
  ensure(/−1/.test(await columnsButton.innerText()), 'The trigger does not count the hidden columns');
  ensure(
    (await columnsButton.getByText('скрыто колонок: 1').count()) === 1,
    'The hidden-columns count has no accessible text',
  );
  ensure(
    (await page.locator('.catalog-table tbody tr').first().locator('td').count()) === afterHide.length - 1,
    'Cells and headers disagree after hiding',
  );
  await columnsButton.click();
  await page.getByRole('menuitemcheckbox', { name: 'Обновлено' }).click();
  await page.keyboard.press('Escape');
  ensure((await columnTexts()).includes('Обновлено'), 'The column did not return');
  checks.tableColumnsMenu = true;
  // Width: «Обновлено» is whole inside the frame at 1440, or the table says it scrolls sideways.
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await load(tableQuery);
    const reach = await page.evaluate(() => {
      const box = document.querySelector('.catalog-table');
      const head = [...box.querySelectorAll('thead th')].find(th => th.textContent.trim() === 'Обновлено');
      return {
        wide: box.scrollWidth > box.clientWidth + 1,
        whole: head.getBoundingClientRect().right <= box.getBoundingClientRect().right + 1,
        hint: Boolean(document.querySelector('.catalog-scroll-hint')),
        page: document.documentElement.scrollWidth > innerWidth,
      };
    });
    ensure(!reach.page, 'The page scrolls sideways at ' + width);
    ensure(
      reach.hint === reach.wide,
      'The scroll hint disagrees with the table at ' + width + ': ' + JSON.stringify(reach),
    );
    ensure(reach.whole || reach.hint, 'Обновлено is cut off and the table does not say it scrolls');
    await page.screenshot({ path: output + '/catalog-table-' + width + '.png' });
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  checks.tableWidth = true;
  // The DBF column of another section is called «Код DBF».
  await load('card_type=pet&view=list');
  ensure((await columnTexts()).includes('Код DBF'), 'Pet columns: ' + (await columnTexts()).join(' | '));
  // A card that is not there leaves no ?tab=history behind that nobody sees.
  await page.goto(root + '/?view=grid&card=NO_SUCH_CARD_999&tab=history');
  await settled();
  await page.waitForFunction(() => !location.search.includes('tab='));
  ensure(
    query(page.url()).get('tab') === null,
    'The history tab stayed in the address of a missing card: ' + page.url(),
  );
  ensure(!(await page.getByRole('dialog').count()), 'A dialog opened for a missing card');
  checks.missingCardTab = true;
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
  const session = process.env.PLAYWRIGHT_SESSION || 'catalog-regression';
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
