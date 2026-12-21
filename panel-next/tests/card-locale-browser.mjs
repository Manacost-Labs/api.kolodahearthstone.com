// Browser scenario for the card language switch (E23 S8). Needs a running panel on the local
// fixture (see README): PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/card-locale-browser.mjs
// The public card-catalog API is answered from fixtures by `page.route`; nothing leaves the machine.
// PANEL_LOCALE_LIVE=1: only BE_036 is proxied (GET) to the public API, to take screenshots of real text.
// The playwright-cli `run-code` sandbox has no URL, URLSearchParams, Buffer or setTimeout: this function uses
// only `page` methods, plain string parsing and JSON.
export default async function verify(page, root, output, fixtures, live) {
  const checks = {};
  try {
    const pageErrors = [];
    const consoleErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error') consoleErrors.push(message.text());
    });
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    const equal = (actual, expected, message) =>
      ensure(
        actual === expected,
        `${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`,
      );

    // ---- the fake public API -------------------------------------------------------------------
    const requests = []; // { url, cookie }
    const behaviour = { failServer: false, delay: 0 };
    let inflight = 0;
    let peak = 0;
    const names = { plPL: 'PL', esES: 'ES', enUS: 'EN' };
    const synthetic = (locale, id, dbf, extra = {}) => ({
      data: {
        card_id: id,
        dbf,
        name: { ru: 'x', en: 'x' },
        localized: {
          locale,
          requested_locale: locale,
          fallback: false,
          name: `${names[locale]} ${id}`,
          text: `<b>Okrzyk bojowy:</b> Zadaj 21 |4(raz,razy,razy).`,
          flavor: `Flavor ${id}`,
          ...extra,
        },
      },
    });
    await page.context().route('**/uploads/test-render.webp', route =>
      route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#888"/></svg>',
      }),
    );
    // Localised renders (E25 S6): any card-renders address answers with a tiny image.
    await page.context().route('**/uploads/card-renders/**', route =>
      route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#777"/></svg>',
      }),
    );
    // The panel's own pictures answer too: a card has only its art, there is no second link to hide a blocked one.
    await page.route(/\/uploads\/(art|cards)\//, route =>
      route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#666"/></svg>',
      }),
    );
    const renderOf = (locale, id) => `/uploads/card-renders/${locale}/512x/${id}.webp`;
    await page.context().route('**/api/v1/card-catalog/**', async route => {
      const request = route.request();
      const href = request.url();
      const target = href.slice(href.indexOf('/api/v1/'));
      const pathname = target.split('?')[0];
      const headers = await request.allHeaders();
      requests.push({ url: target, cookie: headers.cookie || '' });
      inflight += 1;
      peak = Math.max(peak, inflight);
      await page.waitForTimeout(25 + behaviour.delay);
      inflight -= 1;
      const locale = (/[?&]locale=([A-Za-z]+)/.exec(target) || [])[1];
      const byDbf = pathname.includes('/card-catalog/dbf/');
      const key = decodeURIComponent(pathname.split('/').pop());
      const json = (body, status = 200) =>
        route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
      if (key === 'BE_036') {
        if (live) {
          const real = await route.fetch({
            url: 'https://api.kolodahearthstone.com' + target,
          });
          return route.fulfill({ response: real });
        }
        const body = JSON.parse(JSON.stringify(fixtures[`be036-${locale}`]));
        body.data.localized.render_url = renderOf(locale, 'BE_036');
        return json(body);
      }
      const number = Number(byDbf ? key - 69000 + 1 : key.replace('BG_FIXTURE_', ''));
      const id = byDbf ? 'BG_FIXTURE_' + number : key;
      const dbf = 69000 + number - 1;
      if (number === 3) return json({ error: { code: 'not_found' } }, 404); // not in the catalogue at all
      if (number === 5 && !byDbf) return json({ error: { code: 'not_found' } }, 404); // found by dbf
      if (number === 4 && behaviour.failServer) return json({ error: { code: 'internal' } }, 500);
      if (number === 2)
        return json(
          synthetic('enUS', id, dbf, {
            requested_locale: locale,
            fallback: true,
            name: 'English fallback 2',
            render_url: renderOf('enUS', id),
          }),
        );
      if (number === 6) return json(synthetic(locale, id, dbf, { render_url: '/uploads/test-render.webp' }));
      // Card 1 has a render of its own in every language; the other cards have none.
      if (number === 1) return json(synthetic(locale, id, dbf, { render_url: renderOf(locale, id) }));
      return json(synthetic(locale, id, dbf));
    });

    // ---- helpers -------------------------------------------------------------------------------
    const settled = () =>
      page.waitForFunction(
        // Exactly one list: while the page streams in, its hidden copy is in the document for a moment.
        () => {
          const lists = document.querySelectorAll('.catalog-results');
          return lists.length === 1 && lists[0].getAttribute('aria-busy') === 'false';
        },
      );
    const load = async query => {
      // A navigation still settling from the previous step (history.back) can abort this one: try again.
      await page.goto(root + '/?' + query).catch(() => page.goto(root + '/?' + query));
      await settled();
    };
    const param = name => page.evaluate(n => new URL(location.href).searchParams.get(n), name);
    const choose = async (label, scope = page) =>
      scope.getByRole('radio', { name: label, exact: true }).click();
    const duplicates = () => {
      const seen = new Set();
      for (const { url } of requests) {
        if (seen.has(url)) return url;
        seen.add(url);
      }
      return '';
    };
    const gridArt = id =>
      page
        .locator('.card-tile', { has: page.locator('code', { hasText: new RegExp('^' + id + '$') }) })
        .locator('.card-art img');
    let waitCount = 0;
    const waitNamed = async (...args) => {
      waitCount += 1;
      try {
        return await page.waitForFunction(...args);
      } catch (error) {
        throw Error(`wait #${waitCount}: ${args[0]} ${error.message}`);
      }
    };
    const srcOf = locator => locator.getAttribute('src');
    const gridName = id =>
      page
        .locator('.card-tile', { has: page.locator('code', { hasText: new RegExp('^' + id + '$') }) })
        .locator('.card-name');

    // The saved language is a cookie (the server redirects by it) and localStorage: forget both.
    const forgetLang = async target => {
      await target.context().clearCookies({ name: 'hs_card_lang' });
      await target.evaluate(() => {
        try {
          localStorage.removeItem('hs_card_lang');
        } catch {}
      });
    };
    // The run-code sandbox has no URL: read a query parameter with plain string parsing.
    const urlParam = (address, name) => {
      const match = new RegExp('[?&]' + name + '=([^&#]*)').exec(address);
      return match ? decodeURIComponent(match[1]) : null;
    };
    const cookieLang = async target =>
      (await target.context().cookies(root)).find(cookie => cookie.name === 'hs_card_lang')?.value ?? null;

    await page.setViewportSize({ width: 1440, height: 900 });

    // ---- Russian: no requests, no parameter -----------------------------------------------------
    await load('card_type=constructed&view=grid');
    equal(await param('lang'), null, 'Russian has no lang parameter');
    await page.waitForTimeout(300);
    // A card never asks for a render: not even BE_036, which has no art.
    equal(JSON.stringify(requests.map(r => r.url)), '[]', 'Russian requests');
    equal(await gridName('BE_036').innerText(), 'МАТРИАРХ', 'panel name');
    ensure((await srcOf(gridArt('BG_FIXTURE_1'))).includes('BG26_146'), 'a card with a picture kept it');
    const panelArt = await srcOf(gridArt('BG_FIXTURE_1'));
    requests.length = 0;
    const group = page.getByRole('radiogroup', { name: 'Язык карт' });
    equal(await group.getByRole('radio').count(), 4, 'four languages');
    for (const name of ['Русский', 'Английский', 'Польский', 'Испанский'])
      ensure(await group.getByRole('radio', { name, exact: true }).isVisible(), 'language option ' + name);
    checks.russianNoRequests = true;

    // ---- Polish in the cards view ----------------------------------------------------------------
    const historyBefore = await page.evaluate(() => history.length);
    await choose('Польский');
    await page.waitForFunction(() =>
      document.querySelector('.card-name')?.textContent?.includes('M.A.T.K.A.'),
    );
    equal(await param('lang'), 'pl', 'lang in the address');
    equal(await page.evaluate(() => history.length), historyBefore, 'switching added a history entry');
    const be = gridName('BE_036');
    equal((await be.innerText()).trim(), 'M.A.T.K.A.', 'Polish name');
    equal(await be.getAttribute('lang'), 'pl', 'lang attribute of the name');
    await page.waitForTimeout(500);
    ensure(requests.length > 0 && requests.every(r => r.url.includes('locale=plPL')), 'only plPL requested');
    ensure(
      requests.every(r => r.cookie === ''),
      'requests carried cookies (credentials must be omit)',
    );
    ensure(peak <= 6, 'more than 6 requests at once: ' + peak);
    equal(duplicates(), '', 'a request was repeated');
    equal(await gridName('BG_FIXTURE_7').innerText(), 'PL BG_FIXTURE_7', 'synthetic Polish name');
    // 404 by card id -> one retry by dbf; both 404 -> the panel name and a note
    ensure(
      requests.some(r => r.url.startsWith('/api/v1/card-catalog/dbf/69004?')),
      'no retry by dbf',
    );
    equal(await gridName('BG_FIXTURE_5').innerText(), 'PL BG_FIXTURE_5', 'name found by dbf');
    ensure(
      (await gridName('BG_FIXTURE_3').innerText()).includes('Нет в каталоге карт — показаны данные панели'),
      'missing note',
    );
    ensure(
      (await gridName('BG_FIXTURE_2').innerText()).includes('Нет перевода на польский — показан английский'),
      'fallback note',
    );
    equal(await gridName('BG_FIXTURE_2').getAttribute('lang'), 'en', 'a fallback name is English');
    await page.screenshot({ path: output + '/locale-grid-pl.png' });
    checks.gridPolish = true;

    // A card keeps its art in every language; the render of the answer is not drawn.
    equal(await srcOf(gridArt('BG_FIXTURE_1')), panelArt, 'a card changed its art with the language');
    equal(await page.locator('img[src*="card-renders"]').count(), 0, 'a card render in the catalogue');
    checks.cardArtStays = true;

    // Heroes, skins, pets and coins keep their localised pictures.
    await load('card_type=coin&view=grid&lang=ru');
    await waitNamed(() =>
      [...document.querySelectorAll('.card-tile')]
        .find(tile => tile.querySelector('code')?.textContent === 'BE_036')
        ?.querySelector('.card-art img')
        ?.getAttribute('src')
        ?.includes('/card-renders/ruRU/512x/BE_036'),
    );
    requests.length = 0;

    // ---- the picture follows the language in the cards and the table ----------------------------------
    for (const [label, locale] of [
      ['Английский', 'enUS'],
      ['Польский', 'plPL'],
      ['Испанский', 'esES'],
    ]) {
      await choose(label, group);
      await waitNamed(
        expected => document.querySelector('.card-art img')?.getAttribute('src')?.includes(expected),
        '/card-renders/' + locale + '/',
      );
      await page.waitForTimeout(600); // all the cards of the page are answered before the next language
      ensure(
        (await srcOf(gridArt('BG_FIXTURE_1'))).includes(`/card-renders/${locale}/512x/BG_FIXTURE_1`),
        label,
      );
      ensure(
        (await srcOf(gridArt('BE_036'))).includes(`/card-renders/${locale}/512x/BE_036`),
        label + ' BE_036',
      );
      // A card whose answer has no render keeps the panel's picture.
      equal(
        await srcOf(gridArt('BG_FIXTURE_7')),
        panelArt,
        'a card without render kept its picture, ' + label,
      );
      equal(await page.locator('.art-empty').count(), 0, 'an empty picture in ' + label);
    }
    // A fallback keeps its mark next to the picture (the English render).
    await choose('Польский', group);
    await waitNamed(() =>
      [...document.querySelectorAll('.card-tile')]
        .find(tile => tile.querySelector('code')?.textContent === 'BG_FIXTURE_2')
        ?.querySelector('.locale-note')
        ?.textContent?.includes('польский'),
    );
    ensure(
      (await srcOf(gridArt('BG_FIXTURE_2'))).includes('/card-renders/enUS/512x/BG_FIXTURE_2'),
      'fallback picture is the English render',
    );
    ensure(
      (await gridName('BG_FIXTURE_2').innerText()).includes('Нет перевода на польский — показан английский'),
      'fallback mark with the picture',
    );
    // Table: the thumbnail and the name change together.
    await page
      .getByRole('radiogroup', { name: 'Вид каталога' })
      .getByRole('radio', { name: 'Таблица' })
      .click();
    await settled();
    await waitNamed(() =>
      [...document.querySelectorAll('.row-thumb img')].some(el =>
        el.getAttribute('src')?.includes('/card-renders/plPL/'),
      ),
    );
    const tableRow = page.locator('tr', {
      has: page.locator('.row-name strong', { hasText: /^PL BG_FIXTURE_1(?!\d)/ }),
    });
    ensure(
      (await srcOf(tableRow.locator('.row-thumb img'))).includes('/card-renders/plPL/512x/BG_FIXTURE_1'),
      'table thumb',
    );
    await page.screenshot({ path: output + '/locale-table-pl-art.png' });
    // Tiles: the name changes, the horizontal art does not.
    await page
      .getByRole('radiogroup', { name: 'Вид каталога' })
      .getByRole('radio', { name: 'Плитки' })
      .click();
    await settled();
    await waitNamed(() =>
      [...document.querySelectorAll('.deck-tile__name')].some(el => el.textContent?.includes('M.A.T.K.A.')),
    );
    equal(await page.locator('.deck-tile img[src*="card-renders"]').count(), 0, 'a tile shows a card render');
    await page
      .getByRole('radiogroup', { name: 'Вид каталога' })
      .getByRole('radio', { name: 'Карточки' })
      .click();
    await settled();
    // Back and forth: no empty picture, no repeated request, the first language comes back from the cache.
    for (const label of ['Русский', 'Английский', 'Русский', 'Польский']) {
      await choose(label, group);
      await page.waitForTimeout(150);
      equal(await page.locator('.art-empty').count(), 0, 'an empty picture after ' + label);
    }
    equal(duplicates(), '', 'a request was repeated while switching back and forth');
    ensure(peak <= 6, 'more than 6 requests at once: ' + peak);
    checks.renderFollowsLanguage = true;
    await load('card_type=constructed&view=grid&lang=pl');
    await page.waitForTimeout(700); // every name is answered: a view switch must not ask again
    requests.length = 0;

    // ---- the three views keep the language ---------------------------------------------------------
    const view = label =>
      page.getByRole('radiogroup', { name: 'Вид каталога' }).getByRole('radio', { name: label });
    await view('Таблица').click();
    await settled();
    equal(await param('lang'), 'pl', 'language lost on the table view');
    await page.waitForFunction(() =>
      [...document.querySelectorAll('.row-name strong')].some(el => el.textContent?.includes('M.A.T.K.A.')),
    );
    const row = page.locator('.row-name', { hasText: 'M.A.T.K.A.' }).first();
    equal(await row.locator('strong').getAttribute('lang'), 'pl', 'table name lang');
    equal((await row.locator('small').innerText()).trim(), 'МАТРИАРХ', 'Russian panel name under it');
    equal(await row.locator('small').getAttribute('lang'), 'ru', 'Russian name lang');
    await page.screenshot({ path: output + '/locale-table-pl.png' });
    await view('Плитки').click();
    await settled();
    equal(await param('lang'), 'pl', 'language lost on the tiles view');
    await page.waitForFunction(() =>
      [...document.querySelectorAll('.deck-tile__name')].some(el => el.textContent?.includes('M.A.T.K.A.')),
    );
    equal(
      await page.locator('.deck-tile', { hasText: 'M.A.T.K.A.' }).getAttribute('lang'),
      'pl',
      'tile lang',
    );
    await page.screenshot({ path: output + '/locale-tiles-pl.png' });
    await view('Карточки').click();
    await settled();
    equal(duplicates(), '', 'a request was repeated after switching views');
    checks.threeViews = true;

    // ---- page, filter, reset and search keep the language -------------------------------------------
    await page
      .getByRole('navigation', { name: 'Страницы каталога' })
      .getByRole('button', { name: 'Страница 2', exact: true })
      .click();
    await settled();
    equal(await param('page'), '2', 'page 2');
    equal(await param('lang'), 'pl', 'language lost on pagination');
    await page.getByRole('searchbox', { name: 'Поиск карт' }).fill('BG_FIXTURE_1');
    await settled();
    equal(await param('q'), 'BG_FIXTURE_1', 'search applied');
    equal(await param('lang'), 'pl', 'language lost on search');
    await load('card_type=constructed&view=grid&lang=pl');
    await page.getByRole('combobox', { name: 'Формат' }).click();
    await page.getByRole('option', { name: 'Стандартный', exact: true }).click();
    await settled();
    equal(await param('constructed_format'), 'standard', 'filter applied');
    equal(await param('lang'), 'pl', 'language lost on filter');
    await page.getByRole('link', { name: 'Сбросить', exact: true }).click();
    await settled();
    equal(await param('lang'), 'pl', 'language lost on «Сбросить»');
    equal(await param('constructed_format'), null, 'reset did not clear the filter');
    checks.stateKept = true;

    // ---- failures: one status line, Retry repeats only the failed request ---------------------------
    behaviour.failServer = true;
    requests.length = 0;
    await load('card_type=constructed&view=grid&lang=es');
    await page.getByText('Не удалось загрузить перевод для 1 карту').waitFor();
    equal(
      await page.locator('.locale-status[role="alert"], .locale-status [role="alert"]').count(),
      0,
      'role=alert is used',
    );
    equal(await gridName('BG_FIXTURE_4').innerText(), 'Рыбный следопыт', 'panel data stays');
    await page.screenshot({ path: output + '/locale-error.png' });
    behaviour.failServer = false;
    const before = requests.length;
    await page.getByRole('button', { name: 'Повторить' }).click();
    await page.getByText('Не удалось загрузить перевод').waitFor({ state: 'detached' });
    await page.waitForFunction(() =>
      [...document.querySelectorAll('.card-name')].some(el => el.textContent?.includes('ES BG_FIXTURE_4')),
    );
    equal(requests.length - before, 1, 'Retry repeated more than the failed request');
    equal(await gridName('BG_FIXTURE_4').innerText(), 'ES BG_FIXTURE_4', 'retried name');
    checks.errorAndRetry = true;

    // A failure that goes away by itself: leave the language and come back, the status line disappears.
    behaviour.failServer = true;
    await load('card_type=constructed&view=grid&lang=pl');
    await page.getByText('Не удалось загрузить перевод для 1 карту').waitFor();
    behaviour.failServer = false;
    const switcher = page.getByRole('radiogroup', { name: 'Язык карт' }).first();
    await choose('Русский', switcher);
    await choose('Польский', switcher);
    await page.waitForFunction(() =>
      [...document.querySelectorAll('.card-name')].some(el => el.textContent?.includes('PL BG_FIXTURE_4')),
    );
    // Not a race with the re-render after the switch: the name is already translated here.
    await page.waitForTimeout(300);
    equal(
      await page.getByText('Не удалось загрузить перевод').count(),
      0,
      'the status line outlived a successful reload',
    );
    checks.errorClearsAfterReload = true;

    const closeInspector = async () => {
      await page.keyboard.press('Escape');
      await page.getByRole('dialog').waitFor({ state: 'detached' });
    };

    // ---- inspector -----------------------------------------------------------------------------------
    await forgetLang(page);
    await load('card_type=constructed&view=grid');
    await gridName('BE_036').click();
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    const inspectorSwitch = dialog.getByRole('radiogroup', { name: 'Язык карт' });
    const title = () => dialog.locator('h2').innerText();
    const lines = () => dialog.locator('.inspector-text').innerText();
    const expectations = {
      Русский: ['МАТРИАРХ', null],
      Английский: ['M.O.T.H.E.R.', 'Battlecry:'],
      Польский: ['M.A.T.K.A.', 'Okrzyk bojowy:'],
      Испанский: ['MADRE', 'Grito de batalla:'],
    };
    for (const [label, [name, bold]] of Object.entries(expectations)) {
      await choose(label, inspectorSwitch);
      await page.waitForFunction(
        expected => document.querySelector('dialog h2')?.textContent === expected,
        name,
      );
      equal(await title(), name, 'inspector title in ' + label);
      const body = await lines();
      ensure(!/[<>]|\[x\]|\$\d/.test(body), 'service markers in the text: ' + body);
      if (bold)
        ensure(
          (await dialog.locator('.inspector-text strong', { hasText: bold }).count()) > 0,
          'no bold keyword in ' + label,
        );
      if (label !== 'Русский') {
        equal(
          (await dialog.locator('.inspector-subtitle').innerText()).trim(),
          'МАТРИАРХ',
          'panel name under the title',
        );
        ensure(body.includes('Боевой клич'), 'Russian panel text is second in ' + label);
      } else
        ensure(
          (await dialog.locator('.inspector-subtitle').innerText()).includes('M.O.T.H.E.R.'),
          'English subtitle',
        );
      equal(await param('card'), 'BE_036', 'card parameter lost');
      equal(
        await param('lang'),
        label === 'Русский' ? null : { Английский: 'en', Польский: 'pl', Испанский: 'es' }[label],
        'inspector lang param',
      );
      await page.screenshot({
        path:
          output +
          '/locale-inspector-' +
          { Русский: 'ru', Английский: 'en', Польский: 'pl', Испанский: 'es' }[label] +
          '.png',
      });
    }
    checks.inspectorFourLanguages = true;
    // keyboard: arrows on the focused option move the selection
    await inspectorSwitch.getByRole('radio', { name: 'Русский', exact: true }).focus();
    await page.keyboard.press('ArrowRight');
    await page.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'en');
    checks.keyboard = true;

    // ---- fallback and 404 in the inspector (fixture cards 2 and 3), localised render (6) ---------------
    // Closing the inspector (history.back) keeps the language chosen while it was open.
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
    await page.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'en');
    checks.languageKeptOnClose = true;
    if (!live) {
      await load('card_type=constructed&view=grid&lang=pl');
      await gridName('BG_FIXTURE_2').click();
      await page
        .getByRole('dialog')
        .getByText('Нет перевода на польский — показан английский')
        .first()
        .waitFor();
      await page.screenshot({ path: output + '/locale-inspector-fallback.png' });
      await closeInspector();
      await gridName('BG_FIXTURE_3').click();
      await page
        .getByRole('dialog')
        .getByText('Нет в каталоге карт — показаны данные панели')
        .first()
        .waitFor();
      await closeInspector();
      await load('card_type=coin&view=grid&lang=pl');
      await gridName('BG_FIXTURE_6').click();
      await page.waitForFunction(() =>
        document.querySelector('.inspector-art img')?.getAttribute('src')?.includes('test-render.webp'),
      );
      await closeInspector();
      await gridName('BG_FIXTURE_7').click();
      await page.getByRole('dialog').waitFor();
      await page.waitForFunction(
        () => document.querySelector('dialog h2')?.textContent === 'PL BG_FIXTURE_7',
      );
      ensure(
        !(await page.locator('.inspector-art img').first().getAttribute('src'))?.includes('test-render.webp'),
        'a card without render_url used the render',
      );
      checks.inspectorNotesAndRender = true;
    }

    // ---- cache: back to a visited language makes no requests ------------------------------------------
    await closeInspector();
    await load('card_type=constructed&view=grid&lang=pl');
    await page.waitForTimeout(700);
    await choose('Русский', page.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await page.waitForTimeout(300);
    const settledCount = requests.length;
    await choose('Польский', page.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await choose('Русский', page.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await choose('Польский', page.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await page.waitForTimeout(300);
    equal(requests.length, settledCount, 'a repeated language made new requests');
    checks.cache = true;

    // ---- preference in localStorage ----------------------------------------------------------------------
    await choose('Испанский', page.getByRole('radiogroup', { name: 'Язык карт' }).first());
    const second = await page.context().newPage();
    await second.goto(root + '/?card_type=constructed');
    await second.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'es');
    await second.goto(root + '/?card_type=constructed&lang=en');
    await second.waitForTimeout(400);
    equal(
      await second.evaluate(() => localStorage.getItem('hs_card_lang')),
      'es',
      'a shared link changed the preference',
    );
    await second.goto(root + '/?card_type=constructed&lang=xx');
    await second.waitForFunction(() => !new URL(location.href).searchParams.has('lang'));
    // An unknown language with an open card (catalogue and inspector both read the address): Russian,
    // not the saved choice.
    await second.goto(root + '/?card_type=constructed&view=grid&card=BE_036&lang=xx');
    await second.getByRole('dialog').waitFor();
    await second.waitForFunction(() => !new URL(location.href).searchParams.has('lang'));
    await second.waitForTimeout(500);
    equal(
      await second.evaluate(() => new URL(location.href).searchParams.get('lang')),
      null,
      'unknown lang with a card brought the saved language back',
    );
    equal(
      await second.evaluate(() => new URL(location.href).searchParams.get('card')),
      'BE_036',
      'card lost',
    );
    equal(
      await second.locator('dialog h2').innerText(),
      'МАТРИАРХ',
      'unknown lang with a card is not Russian',
    );
    checks.unknownLangWithCard = true;
    // Unknown lang → a valid language → Back to the same address without lang: the saved choice returns
    // (the mark of the dropped address must not outlive the valid choice).
    await forgetLang(second);
    await second.goto(root + '/?card_type=constructed&view=grid');
    await second.locator('.card-tile').first().waitFor();
    await second.evaluate(() =>
      history.pushState(null, '', location.pathname + location.search + '&lang=xx'),
    );
    await second.waitForFunction(() => !new URL(location.href).searchParams.has('lang'));
    await choose('Польский', second.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await second.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'pl');
    // Back only after the router committed the choice (the radio follows the address): a Back in the
    // same instant races Next's own history update, which no person can do.
    const polish = second.getByRole('radio', { name: 'Польский', exact: true }).first();
    for (let i = 0; i < 30 && !(await polish.isChecked()); i++) await second.waitForTimeout(100);
    await second.waitForTimeout(500);
    await second.goBack();
    await second.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'pl', null, {
      timeout: 3000,
    });
    checks.unknownThenValidBack = true;
    // Opening and closing a card of a link with ?lang=es does not rewrite the saved preference.
    await second.evaluate(() => localStorage.setItem('hs_card_lang', 'pl'));
    await second.goto(root + '/?card_type=constructed&view=grid&lang=es');
    await second
      .locator('.card-tile', { has: second.locator('code', { hasText: /^BE_036$/ }) })
      .locator('.card-name')
      .click();
    await second.getByRole('dialog').waitFor();
    await second.keyboard.press('Escape');
    await second.getByRole('dialog').waitFor({ state: 'detached' });
    await second.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'es');
    equal(
      await second.evaluate(() => localStorage.getItem('hs_card_lang')),
      'pl',
      'closing a card rewrote the saved language',
    );
    checks.closeKeepsPreference = true;
    await second.close();
    checks.preference = true;

    // ---- the language everywhere (E25 S14): cookie, server redirect, no Russian flash, menu, Ctrl+K ------
    await forgetLang(page);
    await load('card_type=constructed&view=grid');
    equal(await cookieLang(page), null, 'no cookie in Russian');
    await choose('Польский', page.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await page.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'pl');
    equal(await cookieLang(page), 'pl', 'the choice is a cookie');

    // A new tab on a bare catalogue link: the server redirects to lang=pl and no frame draws a Russian name
    // without its «RU» mark (a card that is not in the catalogue legitimately keeps the panel name and mark).
    const tab = await page.context().newPage();
    await tab.addInitScript(() => {
      window.__russianNames = [];
      const nameNodes = '.card-name, .row-name strong, .deck-tile__name';
      const scan = () => {
        for (const node of document.querySelectorAll(nameNodes)) {
          const copy = node.cloneNode(true);
          const marked = copy.querySelector('.locale-note') !== null;
          for (const note of copy.querySelectorAll('.locale-note')) note.remove();
          if (/[А-Яа-яЁё]/.test(copy.textContent) && !marked) window.__russianNames.push(copy.textContent);
        }
      };
      new MutationObserver(scan).observe(document, { childList: true, subtree: true, characterData: true });
    });
    behaviour.delay = 400; // translations arrive late: the placeholder must hold the place
    const opened = await tab.goto(root + '/?action=list');
    // The server decides before it renders the catalogue: its first answer names the redirect target and
    // holds no card names at all (the page streams behind loading.tsx, so the redirect is part of the stream).
    const firstBody = await opened.text();
    ensure(firstBody.includes('lang=pl'), 'the server answer does not redirect to lang=pl');
    ensure(!firstBody.includes('Мурлок-разведчик'), 'the server drew Russian card names before the redirect');
    // The redirect is part of the stream: the catalogue itself is only drawn at the final address.
    await tab.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'pl');
    await tab.locator('.card-tile').first().waitFor();
    ensure((await tab.locator('.name-pending').count()) > 0, 'no placeholder while the translation loads');
    await tab.waitForFunction(() =>
      [...document.querySelectorAll('.card-name')].some(el => el.textContent?.includes('PL BG_FIXTURE')),
    );
    behaviour.delay = 0;
    await tab.screenshot({ path: output + '/locale-redirect-pl.png' });
    // The tiles and the table keep the placeholder too.
    for (const viewName of ['list', 'tiles']) {
      await tab.goto(root + '/?card_type=constructed&view=' + viewName);
      await tab.locator('.row-name, .deck-tile').first().waitFor();
    }
    equal(
      JSON.stringify(await tab.evaluate(() => window.__russianNames)),
      '[]',
      'a Russian name was drawn before the translation',
    );
    checks.redirectNoRussianFlash = true;

    // The menu keeps the language: from the catalogue and from a page that has no lang of its own.
    const menuLinks = () =>
      tab.evaluate(() =>
        [...document.querySelectorAll('.panel-sidebar a[href*="card_type="]')].map(a =>
          a.getAttribute('href'),
        ),
      );
    await tab.goto(root + '/?card_type=constructed&view=grid');
    await tab.locator('.card-tile').first().waitFor();
    ensure(
      (await menuLinks()).length > 3 && (await menuLinks()).every(href => href.includes('lang=pl')),
      'menu links lost lang in the catalogue: ' + (await menuLinks()).join(' '),
    );
    const menuTarget = tab.locator('.panel-sidebar a[href*="card_type="]:not([aria-current="page"])').first();
    const menuType = urlParam(await menuTarget.getAttribute('href'), 'card_type');
    await menuTarget.click();
    await tab.waitForFunction(
      type => new URL(location.href).searchParams.get('card_type') === type,
      menuType,
    );
    equal(urlParam(tab.url(), 'lang'), 'pl', 'the menu lost lang');
    // From the overview (no lang in its address) the catalogue links still carry the saved language.
    await tab.goto(root + '/');
    await tab.waitForFunction(() =>
      [...document.querySelectorAll('.panel-sidebar a[href*="card_type="]')].some(a =>
        a.getAttribute('href').includes('lang=pl'),
      ),
    );
    ensure(urlParam(tab.url(), 'lang') === null, 'a statistics page got a lang');
    equal(
      (await menuLinks()).filter(href => !href.includes('lang=pl')).length,
      0,
      'a catalogue menu link lost lang on the overview',
    );
    checks.menuKeepsLanguage = true;

    // Ctrl+K: links and the card name carry the language.
    const openPalette = async () => {
      await tab.keyboard.press('Control+k');
      await tab.getByRole('dialog', { name: 'Быстрый переход' }).waitFor();
    };
    await tab.goto(root + '/?card_type=constructed&view=grid&lang=pl');
    await tab.locator('.card-tile').first().waitFor();
    await openPalette();
    const palette = tab.getByRole('dialog', { name: 'Быстрый переход' });
    const sectionHrefs = await palette
      .getByRole('option')
      .evaluateAll(options => options.map(option => option.getAttribute('href')));
    ensure(
      sectionHrefs.filter(href => href.includes('card_type=') || href.includes('action=list')).length > 3 &&
        sectionHrefs
          .filter(href => href.includes('card_type=') || href.includes('action=list'))
          .every(href => href.includes('lang=pl')),
      'Ctrl+K catalogue links lost lang: ' + sectionHrefs.join(' '),
    );
    await palette.getByRole('combobox').or(palette.locator('input')).first().fill('BE_036');
    const found = palette.getByRole('option', { name: /M\.A\.T\.K\.A\./ });
    await found.waitFor();
    equal(
      await palette.getByRole('option', { name: /МАТРИАРХ/ }).count(),
      0,
      'Ctrl+K kept the Russian name after the translation loaded',
    );
    ensure((await found.getAttribute('href')).includes('lang=pl'), 'the card link has no lang');
    await found.click();
    await tab.getByRole('dialog').waitFor();
    await tab.waitForFunction(() => document.querySelector('dialog h2')?.textContent === 'M.A.T.K.A.');
    equal(urlParam(tab.url(), 'card'), 'BE_036', 'Ctrl+K opened another card');
    equal(urlParam(tab.url(), 'lang'), 'pl', 'Ctrl+K card lost lang');
    await tab.keyboard.press('Escape');
    // Other category from Ctrl+K keeps lang too.
    await openPalette();
    await tab.getByRole('dialog', { name: 'Быстрый переход' }).locator('input').fill('Герои');
    const category = tab.getByRole('dialog', { name: 'Быстрый переход' }).getByRole('option').first();
    await category.waitFor();
    await category.click();
    await tab.waitForTimeout(500);
    equal(urlParam(tab.url(), 'lang'), 'pl', 'Ctrl+K category lost lang');
    checks.paletteKeepsLanguage = true;

    // Russian: the address has no lang, the cookie is gone, a new bare link stays Russian; an unknown lang is Russian.
    await choose('Русский', tab.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await tab.waitForFunction(() => !new URL(location.href).searchParams.has('lang'));
    equal(await cookieLang(tab), null, 'Russian left the cookie');
    equal(await tab.evaluate(() => localStorage.getItem('hs_card_lang')), null, 'Russian left the storage');
    const fresh = await page.context().newPage();
    const freshErrors = [];
    fresh.on('pageerror', error => freshErrors.push(error.message));
    await fresh.goto(root + '/?action=list');
    equal(urlParam(fresh.url(), 'lang'), null, 'Russian link redirected to a language');
    await fresh.locator('.card-tile').first().waitFor();
    await fresh.goto(root + '/?card_type=constructed&view=grid&lang=xx');
    await fresh.locator('.card-tile').first().waitFor();
    await fresh.waitForFunction(() => !new URL(location.href).searchParams.has('lang'));
    equal(freshErrors.length, 0, 'errors on an unknown lang: ' + freshErrors.join('; '));
    // An unknown lang does not erase a saved language and is not replaced by it.
    await choose('Английский', fresh.getByRole('radiogroup', { name: 'Язык карт' }).first());
    await fresh.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'en');
    await fresh.goto(root + '/?card_type=constructed&view=grid&lang=xx');
    await fresh.waitForTimeout(400);
    equal(urlParam(fresh.url(), 'lang'), null, 'an unknown lang brought the saved one back');
    equal(await cookieLang(fresh), 'en', 'an unknown lang rewrote the cookie');
    await fresh.close();
    await tab.close();
    await forgetLang(page);
    checks.russianAndUnknown = true;

    // ---- storage blocked: Russian, no errors --------------------------------------------------------------
    await forgetLang(page);
    const blocked = await page.context().newPage();
    const blockedErrors = [];
    blocked.on('pageerror', error => blockedErrors.push(error.message));
    blocked.on(
      'console',
      message =>
        message.type() === 'error' &&
        !/Failed to load resource/.test(message.text()) &&
        blockedErrors.push(message.text()),
    );
    await blocked.addInitScript(() => {
      Object.defineProperty(window, 'localStorage', {
        get() {
          throw new Error('blocked');
        },
      });
    });
    await blocked.goto(root + '/?card_type=constructed&view=grid');
    await blocked.getByRole('radio', { name: 'Польский', exact: true }).waitFor();
    await blocked.getByRole('radio', { name: 'Польский', exact: true }).click();
    await blocked.waitForFunction(() => new URL(location.href).searchParams.get('lang') === 'pl');
    equal(blockedErrors.length, 0, 'errors without storage: ' + blockedErrors.join('; '));
    await blocked.close();
    checks.storageBlocked = true;

    // ---- 390 px ---------------------------------------------------------------------------------------------
    await page.setViewportSize({ width: 390, height: 844 });
    await load('card_type=constructed&view=grid&lang=pl&card=BE_036');
    await page.getByRole('dialog').waitFor();
    await page.waitForFunction(() => document.querySelector('dialog h2')?.textContent === 'M.A.T.K.A.');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    ensure(overflow <= 0, 'horizontal scroll at 390px: ' + overflow);
    await page.screenshot({ path: output + '/locale-inspector-pl-390.png' });
    checks.mobile = true;
    for (const [query, name] of [
      ['view=grid&lang=en', 'grid-en'],
      ['view=list&lang=en', 'table-en'],
      ['view=grid', 'grid-ru'],
    ]) {
      await forgetLang(page);
      await load('card_type=constructed&' + query);
      await page.waitForTimeout(400);
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      ensure(wide <= 0, `horizontal scroll at 390px (${name}): ${wide}`);
      await page.screenshot({ path: output + `/locale-${name}-390.png` });
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    for (const [query, name] of [
      ['view=grid&lang=en', 'grid-en'],
      ['view=grid', 'grid-ru'],
    ]) {
      await forgetLang(page);
      await load('card_type=constructed&' + query);
      await page.waitForTimeout(400);
      await page.screenshot({ path: output + `/locale-${name}-1440.png` });
    }
    // The redirected catalogue and the open palette at 390 px: no horizontal scroll.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.context().addCookies([{ name: 'hs_card_lang', value: 'pl', url: root }]);
    await page.goto(root + '/?action=list');
    await settled();
    equal(urlParam(page.url(), 'lang'), 'pl', 'no redirect at 390');
    await page.waitForTimeout(500);
    equal(
      await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth <= 0),
      true,
      'horizontal scroll on the redirected catalogue at 390px',
    );
    await page.keyboard.press('Control+k');
    await page.getByRole('dialog', { name: 'Быстрый переход' }).waitFor();
    equal(
      await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth <= 0),
      true,
      'horizontal scroll with the palette at 390px',
    );
    await page.keyboard.press('Escape');
    await forgetLang(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    checks.mobileCatalogue = true;

    equal(pageErrors.length, 0, 'uncaught errors: ' + pageErrors.join('; '));
    ensure(
      consoleErrors.every(text => /Failed to load resource|net::ERR/.test(text)),
      'console errors: ' + consoleErrors.join('; '),
    );
    checks.noErrors = true;
    await page.evaluate(value => {
      window.localeQaResults = value;
    }, checks);
    return checks;
  } catch (error) {
    // Names the last passed check: a failure inside a run-code script has no stack of its own.
    throw Error('after ' + (Object.keys(checks).pop() || 'start') + ': ' + error.message);
  }
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir, readFile } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4182';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-card-locale-browser';
  await mkdir(output, { recursive: true });
  const live = process.env.PANEL_LOCALE_LIVE === '1';
  const fixtures = {};
  for (const locale of ['ruRU', 'enUS', 'plPL', 'esES'])
    fixtures[`be036-${locale}`] = JSON.parse(
      await readFile(new URL(`./fixtures/card-locale/be036-${locale}.json`, import.meta.url), 'utf8'),
    );
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'card-locale';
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
      await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)},${JSON.stringify(fixtures)},${live});
    }`;
    command('run-code', code);
    console.log(command('eval', '() => window.localeQaResults'));
  } finally {
    command('close');
  }
}
