// End-to-end acceptance of the E25 metrics (#187) over every page of the panel (#203). Needs a running panel on the
// fixture server (see README), plus `tests/sources-fixture-proxy.mjs` in front of it for the fixture mode:
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 PANEL_QA_OUTPUT=/tmp/e25 node tests/e25-acceptance-browser.mjs
// `PANEL_FIXTURE_ANALYTICS=live` (set for BOTH the fixture server and this script) takes real data through the PHP CLI
// (GET only, 127.0.0.1:18081); the card catalogue and the card history stay fixtures. Every finding fails the run;
// `E25_AWAITING="word=#issue,…"` lists words that an open issue covers (reported as `pending`, not failing).
// The playwright-cli `run-code` sandbox has no URL, URLSearchParams, Buffer or setTimeout: this function uses only
// `page` methods, plain string parsing and JSON, and no outer variables (it is serialised into the sandbox).
export default async function verify(page, root, output, options) {
  const checks = {};
  try {
    const live = Boolean(options.live);
    const pageErrors = [];
    let where = 'start';
    page.on('pageerror', error => pageErrors.push(where + ': ' + error.message.slice(0, 120)));
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };

    // ---- the fake public API: nothing leaves the machine ---------------------------------------
    const grey =
      '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#888"/></svg>';
    for (const pattern of ['**/uploads/**'])
      await page
        .context()
        .route(pattern, route => route.fulfill({ contentType: 'image/svg+xml', body: grey }));
    const names = { ruRU: 'RU', enUS: 'EN', plPL: 'PL', esES: 'ES' };
    await page.context().route('**/api/v1/card-catalog**', route => {
      const href = route.request().url();
      const target = href.slice(href.indexOf('/api/v1/'));
      const json = body => route.fulfill({ contentType: 'application/json', body: JSON.stringify(body) });
      if (target.split('?')[0].endsWith('/card-catalog')) {
        const q = decodeURIComponent((/[?&]q=([^&+]*)/.exec(target) || [])[1] || '');
        const cards = [
          ['Матриарх Тёмного Ордена', 'Matriarch'],
          ['Маг крови Талнос', 'Bloodmage Thalnos'],
        ].filter(([ru, en]) => (ru + en).toLowerCase().includes(q.toLowerCase()));
        return json({
          data: cards.map(([ru, en], index) => ({
            card_id: 'CS2_00' + index,
            name: { ru, en },
            mana_cost: 3,
            card_type: { slug: 'MINION' },
          })),
          pagination: { total: cards.length },
        });
      }
      const key = decodeURIComponent(target.split('?')[0].split('/').pop());
      const locale = (/[?&]locale=([A-Za-z]+)/.exec(target) || [])[1] || 'ruRU';
      const number = Number(key.replace(/\D/g, '')) || 1;
      return json({
        data: {
          card_id: key,
          dbf: 69000 + number - 1,
          name: { ru: 'x', en: 'x' },
          localized: {
            locale,
            requested_locale: locale,
            fallback: false,
            name: names[locale] + ' ' + key,
            text: '<b>Боевой клич:</b> Нанесите 3 урона.',
            flavor: 'Тестовая карта',
            render_url: '/uploads/card-renders/' + locale + '/512x/' + key + '.webp',
          },
        },
      });
    });
    // The change feed of a card: a captured answer, not the public archive.
    await page.route(
      href => String(href).includes('/api/panel') && String(href).includes('action=card_history'),
      route =>
        route.fulfill({
          contentType: 'application/json',
          body: JSON.stringify({ ok: true, data: options.history }),
        }),
    );

    // ---- helpers --------------------------------------------------------------------------------
    // What the owner reads: the text nodes that are shown. Not `code` (ids that are meant to be copied), not hidden
    // nodes, no attribute values (so no `href`). Placeholders are text the owner sees too.
    const seen = () =>
      page.evaluate(() => {
        const out = [];
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          const text = node.nodeValue.replace(/\s+/g, ' ').trim();
          const element = node.parentElement;
          if (!text || !element || element.closest('code, script, style, noscript, template')) continue;
          if (!element.checkVisibility({ checkVisibilityCSS: true })) continue;
          out.push({
            text,
            cell: Boolean(element.closest('td, th')),
            head: Boolean(element.closest('thead th, summary, legend')),
          });
        }
        for (const field of document.querySelectorAll('input[placeholder], textarea[placeholder]'))
          if (field.checkVisibility())
            out.push({ text: field.getAttribute('placeholder'), cell: false, head: false });
        return out;
      });
    const measure = () =>
      page.evaluate(() => {
        const root = document.documentElement;
        // A scroll container inside the page that has to be scrolled to read it. The visually hidden helpers and the
        // tab strips of the UI kit scroll by design.
        const inner = [...document.querySelectorAll('main *, #panel-main *')]
          .filter(
            node =>
              !node.closest('.sr-only, .ui-sr-only, .ui-segmented-control__viewport, .sources-cell__label') &&
              getComputedStyle(node).overflowX !== 'visible' &&
              getComputedStyle(node).textOverflow !== 'ellipsis' &&
              node.scrollWidth > node.clientWidth + 1,
          )
          .map(
            node =>
              node.tagName.toLowerCase() +
              '.' +
              node.className +
              ' +' +
              (node.scrollWidth - node.clientWidth),
          );
        return { page: root.scrollWidth - root.clientWidth, inner };
      });

    // The rules of the visible text (metric 4). Every exception is listed here with its reason:
    //  - the text of `code` elements and the values of `href`: ids and addresses meant to be copied or followed;
    //  - the values of table cells are not tested for English sentences: the names of Battlegrounds heroes and minions come
    //    from the source in English (left out of the class-label work); the descriptions of sources and pages are tested everywhere else;
    //  - the regexp of the brief matches lower-case `word_word` only, so card ids (`BG_FIXTURE_1`, `BE_036`) are out of it.
    const rawId = /\b[a-z]+_[a-z0-9_]+\b/;
    const rawWords = /fetch_error|past_day|RANKED_|<\/?[a-z][^>]*>|\[[ xX]\]|NaN|\bundefined\b|\[object /;
    // A deck code, a hash or a token written out in a cell (metric 6): a long unbroken run of base64 characters.
    const longCode = /[A-Za-z0-9+/=]{28,}/;
    // Raw upper-case enumerations of the source: classes, rarities, card types, formats.
    const rawEnum =
      /\b(NEUTRAL|DRUID|HUNTER|MAGE|PALADIN|PRIEST|ROGUE|SHAMAN|WARLOCK|WARRIOR|DEMONHUNTER|DEATHKNIGHT|DEATH_KNIGHT|DEMON_HUNTER|COMMON|RARE|EPIC|LEGENDARY|FREE|MINION|SPELL|WEAPON|HERO_POWER|LOCATION|STANDARD|WILD|TWIST)\b/;
    // An English description: a sentence of Latin words with an article, a preposition or a conjunction and no Cyrillic.
    const englishSentence = text =>
      !/[А-Яа-яЁё]/.test(text) &&
      (text.match(/\b[A-Za-z]{2,}\b/g) || []).length >= 4 &&
      /\b(the|and|for|with|from|of|per|by|to|in|on|is|are)\b/i.test(text) &&
      // A description is a sentence; a name from the source (`Timewarped Amalgam of the Deep`) is not.
      (/[.!?]$/.test(text) || text.split(' ').length >= 8);

    // Every finding fails the run. Only an explicit `E25_AWAITING="word=#issue,…"` lists the words that an open issue
    // already covers: they are reported as `pending` and do not fail. Nothing is listed by default.
    const awaitingFor = options.awaiting || {};
    const awaitingBy = {};
    const wait = (issue, item) => {
      if (!awaitingBy[issue]) awaitingBy[issue] = [];
      awaitingBy[issue].push(item);
    };
    const unverified = [];
    const violations = [];
    const brands =
      /^(HSGuru|HSReplay|HearthArena|Firestone|Blizzard|Hearthstone|HSJSON|Scrape\.do|Wiki|API|ID|DBF|RU|EN|PL|ES|[A-Z]{2,3})$/;
    const looksAt = async label => {
      for (const { text, cell, head } of await seen()) {
        // A title (column header, summary, legend) is a word of the owner's language: «card_id» is the key
        // of the field and «Warnings» its English fallback, not names. Brands and codes of languages are the exceptions.
        if (head && !/[А-Яа-яЁё]/.test(text) && /[A-Za-z]/.test(text) && !brands.test(text)) {
          const item = label + ': «' + text + '» — заголовок без русского';
          if (awaitingFor[text]) wait(awaitingFor[text], item);
          else violations.push(item);
          continue;
        }
        const found =
          (rawId.exec(text) || [])[0] ??
          (rawWords.exec(text) || [])[0] ??
          (longCode.exec(text) || [])[0] ??
          (!cell && englishSentence(text) ? 'English: ' + text.slice(0, 60) : null);
        if (found) violations.push(label + ': «' + found + '» в «' + text.slice(0, 80) + '»');
        const raw = rawEnum.exec(text);
        if (raw) {
          const item = label + ': «' + raw[0] + '» в «' + text.slice(0, 80) + '»';
          if (awaitingFor[raw[0]]) wait(awaitingFor[raw[0]], item);
          else violations.push(item);
        }
      }
    };
    const groupByPage = list => {
      const byPage = {};
      for (const item of list) {
        const [name, word] = item.split(': «');
        const key = name.replace(/ @\d+$/, '');
        byPage[key] = [...new Set([...(byPage[key] ?? []), word.split('»')[0]])];
      }
      return byPage;
    };
    const widths = [1440, 390];
    const goto = async (path, width) => {
      where = path + ' @' + width;
      await page.setViewportSize({ width, height: 900 });
      await page.goto(root + path);
      await page.getByRole('heading', { level: 1 }).first().waitFor();
      await page
        .locator('[data-busy="true"]')
        .first()
        .waitFor({ state: 'detached' })
        .catch(() => {});
      await page.waitForTimeout(live ? 1200 : 500);
    };
    const sideways = [];
    const innerAtDesktop = [];
    const innerAtPhone = [];
    const covered = [];
    // One page at both widths: the words, the width, a snapshot.
    // `slug` is the file name of the snapshots: `<slug>-1440.png` and `<slug>-390.png`.
    const visit = async (path, name, slug, extra = {}) => {
      for (const width of widths) {
        await goto(path, width);
        if (extra.before) await extra.before(width);
        await looksAt(name + ' @' + width);
        const size = await measure();
        if (size.page > 0) sideways.push(name + ' @' + width + ': страница шире окна на ' + size.page);
        // Only the tables of the statistics must fit at 1440 (metric of #216); the rest is reported.
        (width === 1440 && name.startsWith('Статистика') ? innerAtDesktop : innerAtPhone).push(
          ...size.inner.map(item => name + ' @' + width + ': ' + item),
        );
        await page.screenshot({ path: output + '/' + slug + '-' + width + '.png', fullPage: true });
      }
      covered.push(name);
    };

    // ---- 1 and 2. `/` is the overview; four groups; two clicks ---------------------------------
    await goto('/', 1440);
    ensure(page.url() === root + '/', 'The overview stays on `/`: ' + page.url());
    ensure((await page.getByRole('heading', { level: 1, name: 'Обзор' }).count()) === 1, 'Home is «Обзор»');
    ensure(
      (await page.getByRole('searchbox', { name: 'Поиск карт' }).count()) === 0,
      'Home is the card editor',
    );
    const sidebar = page.getByRole('navigation', { name: 'Разделы панели' });
    const groups = (
      await sidebar.locator('.ui-sidebar__section > ul > li > :is(a, button)').allInnerTexts()
    ).map(text => text.trim());
    ensure(groups.length <= 4, 'Menu groups: ' + groups);
    const labels = (await sidebar.locator('a, button').allInnerTexts())
      .map(text => text.trim())
      .filter(Boolean);
    for (const old of ['Источники', 'Реестр источников', 'Провайдеры', 'Мониторинг', 'Управление', 'Каталог'])
      ensure(!labels.includes(old), 'The menu still has «' + old + '»');
    ensure(
      labels.filter(label => label === 'Источники данных').length === 1,
      'One «Источники данных»: ' + labels,
    );
    checks.menu = groups;

    const clicksTo = async (name, group) => {
      await goto('/', 1440);
      const link = sidebar.getByRole('link', { name, exact: true }).first();
      let clicks = 1;
      if (!(await link.isVisible())) {
        await sidebar.getByRole('button', { name: group, exact: true }).click();
        clicks += 1;
      }
      await link.click();
      await page.getByRole('heading', { level: 1 }).first().waitFor();
      return clicks;
    };
    const clicks = {};
    for (const [name, group] of [
      ['Стандарт и Вольный', 'Статистика'],
      ['Статистика БГ', 'Статистика'],
      ['Арена', 'Статистика'],
      ['Существа', 'Каталог карт'],
      ['Источники данных', 'Источники данных'],
    ]) {
      clicks[name] = await clicksTo(name, group);
      ensure(clicks[name] <= 2, name + ' is ' + clicks[name] + ' clicks from `/`');
    }
    checks.clicks = clicks;

    // ---- the pages ------------------------------------------------------------------------------
    await visit('/', 'Обзор', 'overview');
    const sourcesTabs = [
      ['list', 'Источники данных: все источники'],
      ['costs', 'Источники данных: расходы'],
      ['runs', 'Источники данных: запуски'],
    ];
    for (const [tab, name] of sourcesTabs) await visit('/?action=sources&tab=' + tab, name, 'sources-' + tab);

    // The 14 statistics modules: eleven pages of data, and three that lead to the sources page.
    const statistics = [
      'meta',
      'hsguru_archetypes',
      'archetypes',
      'decks',
      'constructed_cards',
      'bg_heroes',
      'bg_minions',
      'arena',
      'arena_cards',
      'card&card_name=Огненный шар',
      'patches',
    ];
    for (const key of statistics)
      await visit(
        '/?action=analytics&stats=' + key,
        'Статистика: ' + key.split('&')[0],
        'stats-' + key.split('&')[0],
      );
    for (const key of ['overview', 'providers', 'sources']) {
      await goto('/?action=analytics&stats=' + key, 1440);
      ensure(
        page.url().includes('action=sources') && !page.url().includes('stats='),
        'stats=' + key + ' leads to the sources page: ' + page.url(),
      );
      covered.push('Статистика: ' + key + ' → источники');
    }
    checks.statisticsModules = statistics.length + 3;

    // The catalogue: three views × four languages.
    for (const view of ['grid', 'list', 'tiles'])
      for (const lang of ['ru', 'en', 'pl', 'es'])
        await visit(
          '/?card_type=constructed&view=' + view + '&lang=' + lang,
          'Каталог: ' + view + ' ' + lang,
        );

    // The card and its history.
    for (const lang of ['ru', 'en']) {
      await visit('/?view=grid&card=BG_FIXTURE_1&lang=' + lang, 'Карточка карты ' + lang, 'card-' + lang, {
        before: async () => {
          await page.getByRole('dialog').waitFor();
          await page.waitForTimeout(600);
        },
      });
    }
    await visit('/?view=grid&card=BG_FIXTURE_1&lang=ru', 'История карты', 'card-history', {
      before: async () => {
        await page.getByRole('dialog').waitFor();
        await page.getByRole('tab', { name: 'История изменений' }).click();
        await page.locator('.history-feed').waitFor();
      },
    });
    checks.pages = covered.length;

    // ---- 3. every source line has its seven facts ----------------------------------------------
    // E26 #237: the page opens on «Требуют внимания» with folded groups; every source is `rows=all` with groups open.
    await goto('/?action=sources&rows=all', 1440);
    const folded = page.getByRole('main').locator('button.sources-group__head[aria-expanded="false"]');
    while ((await folded.count()) > 0) await folded.first().click();
    const rows = page.getByRole('main').locator('li.sources-row');
    const rowTexts = await rows.allInnerTexts();
    const noAccounting = (await page.getByRole('main').locator('.sources-cell--cost').count()) === 0;
    ensure(rowTexts.length >= 10, 'Source rows: ' + rowTexts.length);
    const incomplete = rowTexts.filter(
      text =>
        !(
          /Последний успех: .+/.test(text) &&
          /Следующий запуск: .+/.test(text) &&
          /Раздел: \S+/.test(text) &&
          // A source with no spend or no stored data says «—», but the two facts are always on the line.
          // Without accounting the cost and volume columns are not drawn (one banner says so); with it an unknown or
          // empty value reads «нет данных» / «нет запросов» / «без расхода» / «—», never a zero.
          (noAccounting ||
            (/Расход за 30 дней\s+(\$\d|нет данных|нет запросов|без расхода)/.test(text) &&
              /Объём данных\s+(\d+(,\d+)? (Б|КБ|МБ|ГБ|ТБ)|—)/.test(text)))
        ),
    );
    ensure(incomplete.length === 0, incomplete.length + ' rows lack a fact: ' + incomplete[0]);
    const total = Number(
      (
        await page
          .getByRole('main')
          .getByText('Источников', { exact: true })
          .first()
          .locator('xpath=..')
          .innerText()
      )
        .replace(/\D+/g, ' ')
        .trim()
        .split(' ')
        .pop(),
    );
    ensure(total === rowTexts.length, 'KPI «Источников» ' + total + ' = rows ' + rowTexts.length);
    // The live panel on a machine without the service token of the panel says so itself («недоступны»): the cost and the
    // volume are then not checked, and the report says that.
    const noToken =
      (await page
        .getByRole('main')
        .getByText(/Расходы и объём пока не считаются/)
        .count()) > 0;
    if (noToken)
      unverified.push('расход, объём хранения и длительность прогонов: нет служебного токена панели');
    else
      ensure(
        rowTexts.some(text => /\$\d/.test(text)) && rowTexts.some(text => /\d (КБ|МБ|ГБ)/.test(text)),
        'No source shows a cost or a volume',
      );
    checks.sourceRows = rowTexts.length;

    // ---- 6. «Колоды» -----------------------------------------------------------------------------
    // The column set is the same on every page (the grid does not jump), so a column of «—» on page 1 is fine while a
    // later page shows a value; it is a defect when no page of the first four has one.
    const dashOnly = {};
    let wrapped = 0;
    let deckRows = 0;
    for (let number = 1; number <= 4; number++) {
      await goto('/?action=analytics&stats=decks&page=' + number, 1440);
      const grid = await page.evaluate(() => {
        const table = document.querySelector('.analytics-main table, main table');
        const heads = [...table.querySelectorAll('thead th')].map(cell => cell.innerText.trim());
        const body = [...table.querySelectorAll('tbody tr')].map(row =>
          [...row.children].map(c => c.innerText.trim()),
        );
        // The lines of text of a link or a button: the distinct tops of the boxes of its text.
        const wrapped = [...table.querySelectorAll('a, button')].filter(node => {
          // Names of decks and heroes may take two lines; the words of the actions («Открыть», «Скопировать») may not.
          if (!/^(Открыть|Скопировать|Скопировано)/.test(node.innerText.trim())) return false;
          const tops = new Set();
          const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
          for (let text = walker.nextNode(); text; text = walker.nextNode()) {
            if (!text.nodeValue.trim()) continue;
            const range = document.createRange();
            range.selectNodeContents(text);
            for (const box of range.getClientRects()) tops.add(Math.round(box.top));
          }
          return tops.size > 1;
        }).length;
        return { heads, body, wrapped };
      });
      grid.heads.forEach((head, index) => {
        const empty = grid.body.every(row => /^[—–-]?$/.test(row[index] ?? ''));
        dashOnly[head] = (dashOnly[head] ?? true) && empty;
      });
      wrapped += grid.wrapped;
      deckRows += grid.body.length;
    }
    const emptyColumns = Object.keys(dashOnly).filter(head => dashOnly[head]);
    ensure(emptyColumns.length === 0, 'Columns made only of «—» on four pages: ' + emptyColumns);
    ensure(wrapped === 0, 'Actions wrap onto a second line: ' + wrapped);
    ensure(
      (await page
        .getByRole('main')
        .getByRole('button', { name: /Скопировать/ })
        .count()) > 0,
      'A deck code is a «Скопировать» button',
    );
    checks.decks = { rows: deckRows };

    // ---- 7. «Статистика карты»: suggestions while typing -----------------------------------------
    await goto('/?action=analytics&stats=card', 1440);
    const field = page.getByRole('combobox', { name: 'Карта', exact: true });
    await field.fill('Мат');
    await page.getByRole('option').first().waitFor();
    ensure((await page.getByRole('option').count()) >= 1, 'No suggestions for «Мат»');
    checks.suggestions = true;

    // ---- 5. the catalogue card: picture, text without tags, history, language --------------------
    await goto('/?view=grid&card=BG_FIXTURE_1&lang=en', 1440);
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    await page.waitForTimeout(600);
    const card = await dialog.innerText();
    ensure((await dialog.locator('img').count()) > 0, 'The card has a picture');
    ensure(!/<\/?b>|\[x\]/.test(card), 'Tags in the card text: ' + card.slice(0, 200));
    ensure(
      (await dialog.getByRole('tab', { name: 'История изменений' }).count()) === 1,
      'History is in the card',
    );
    await page.goto(root + '/?view=grid&card=BG_FIXTURE_1&lang=pl');
    await page.getByRole('dialog').waitFor();
    await page.reload();
    await page.getByRole('radiogroup', { name: 'Язык карт' }).first().waitFor();
    ensure(page.url().includes('lang=pl'), 'The language stays in the address after a reload: ' + page.url());
    ensure(
      await page
        .getByRole('radiogroup', { name: 'Язык карт' })
        .first()
        .getByRole('radio', { name: 'Польский' })
        .isChecked(),
      'The switch shows the chosen language after a reload',
    );
    checks.cardAndLanguage = true;

    // ---- the verdict -----------------------------------------------------------------------------
    // Inner scroll containers of the wide statistics tables are measured at 1440 only: on a phone a table may scroll inside
    // its own frame; the page itself must not (`sideways`).
    const report = {
      checks,
      unverified: unverified.length ? unverified : undefined,
      pending: Object.keys(awaitingBy).length
        ? Object.fromEntries(Object.entries(awaitingBy).map(([issue, list]) => [issue, groupByPage(list)]))
        : undefined,
      innerScroll: innerAtPhone.length ? innerAtPhone : undefined,
    };
    const failures = [
      ...violations.map(item => 'Текст: ' + item),
      ...sideways.map(item => 'Прокрутка: ' + item),
      ...innerAtDesktop.map(item => 'Прокрутка таблицы на 1440: ' + item),
      ...pageErrors.map(item => 'Ошибка страницы: ' + item),
    ];
    if (failures.length)
      throw Error(
        failures.length +
          ' нарушений:\n' +
          [...new Set(failures)].slice(0, 60).join('\n') +
          '\n' +
          JSON.stringify(report),
      );
    return report;
  } catch (error) {
    // Names the last passed check: a failure inside a run-code script has no stack of its own.
    throw Error('after ' + (Object.keys(checks).pop() || 'start') + ': ' + error.message);
  }
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir, readFile } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-e25-acceptance';
  await mkdir(output, { recursive: true });
  const options = {
    live: process.env.PANEL_FIXTURE_ANALYTICS === 'live',
    // `word=#issue,…`: findings that an open issue covers (empty by default: every finding fails).
    awaiting: Object.fromEntries(
      (process.env.E25_AWAITING || '')
        .split(',')
        .filter(Boolean)
        .map(pair => pair.split('=')),
    ),
    history: JSON.parse(
      await readFile(new URL('./fixtures/card-history-eight.json', import.meta.url), 'utf8'),
    ),
  };
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'e25-acceptance';
  const command = (...args) => {
    const result = spawnSync(cli, ['-s=' + session, ...args], {
      encoding: 'utf8',
      maxBuffer: 64 * 1024 * 1024,
    });
    if (result.status !== 0) throw Error(result.stdout + '\n' + result.stderr);
    return result.stdout;
  };
  try {
    command('open', 'about:blank');
    const code = `async page => {
      await page.context().addCookies([{name:'koloda_admin',value:'fixture-session',url:${JSON.stringify(origin)}}]);
      await page.route('https://**',route=>route.abort());
      return JSON.stringify(await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)},${JSON.stringify(options)}));
    }`;
    // Only the answer of the scenario: `run-code` also echoes the source it ran.
    console.log(command('run-code', code).split('### Ran')[0]);
  } finally {
    command('close');
  }
}
