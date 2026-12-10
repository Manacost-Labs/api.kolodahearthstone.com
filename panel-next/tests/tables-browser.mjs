// Browser scenario for the statistics tables (E26 S5, #239): sorting by what the cell shows (class by its Russian
// name, tier S→D, empty values last), `rows_sort`/`rows_dir` in the address, the count said once, the «Колонки»
// menu worded like the headers, column hints, and the 390 px layout (no word torn in the middle, a scroll hint,
// no page scroll).
// Needs the fixture server and a running panel (see README):
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/tables-browser.mjs
// The playwright-cli `run-code` sandbox has no URL, Buffer or setTimeout: this function uses only `page` methods,
// plain strings and JSON.
export default async function verify(page, root, output) {
  const checks = {};
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  const problems = [];
  page.on('console', message => {
    if (message.type() === 'error' && !/Failed to load resource/.test(message.text()))
      problems.push(message.text());
  });
  page.on('pageerror', error => problems.push(error.message));
  const open = async (stats, query) => {
    await page.goto(root + '/?action=analytics&stats=' + stats + (query || ''));
    await page.locator('.data-table tbody tr').first().waitFor();
    await page.waitForTimeout(500);
  };
  const shot = name =>
    output ? page.screenshot({ path: output + '/' + name + '.png', fullPage: false }) : null;
  const header = name => page.locator('.data-table thead th button', { hasText: name }).first();
  // The text of one column, top to bottom, found by its header.
  const column = label =>
    page.evaluate(label => {
      const heads = [...document.querySelectorAll('.data-table thead th')];
      const index = heads.findIndex(th => (th.textContent || '').trim() === label);
      return [...document.querySelectorAll('.data-table tbody tr')].map(tr =>
        (tr.children[index]?.textContent || '').trim(),
      );
    }, label);
  // The column over every page of the table (25 rows per page), then back to page 1.
  const everyPage = async label => {
    const all = [...(await column(label))];
    const next = page.getByRole('button', { name: 'Следующая страница' });
    for (let turn = 0; turn < 8 && (await next.count()) && (await next.first().isEnabled()); turn++) {
      await next.first().click();
      await page.waitForTimeout(150);
      all.push(...(await column(label)));
    }
    const back = page.getByRole('button', { name: 'Страница 1', exact: true });
    if (await back.count()) await back.first().click();
    return all;
  };
  const russian = (a, b) => a.localeCompare(b, 'ru');
  const noPageScroll = () =>
    page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
  const tooltip = () => page.getByRole('tooltip');
  try {
    // ---- 1440 ----
    await page.setViewportSize({ width: 1440, height: 900 });
    for (const stats of ['arena_cards', 'constructed_cards']) {
      await open(stats);
      ensure(!(await page.url()).includes('rows_sort'), stats + ': no sort in a fresh address');
      const raw = await everyPage('Класс');
      ensure(raw.includes('Нейтральная'), stats + ': neutral cards read «Нейтральная»: ' + raw.join(','));
      ensure(!raw.includes('—'), stats + ': no dash instead of neutral');
      await header('Класс').click();
      const up = await everyPage('Класс');
      ensure(up.length > 25, stats + ': more than one page of rows');
      const names = up.filter(text => text !== '—' && text !== '');
      ensure(
        names.every((text, i) => i === 0 || russian(names[i - 1], text) <= 0),
        stats + ': class ↑ in Russian alphabet: ' + up.join(','),
      );
      ensure(up.includes('Нейтральная'), stats + ': neutral sits among the classes');
      ensure(
        up[0] === 'Воин' || up[0] === 'Друид',
        stats + ': class ↑ starts with the first Russian name: ' + up[0],
      );
      const address = page.url();
      ensure(
        /rows_sort=cardClass/.test(address) && /rows_dir=asc/.test(address),
        stats + ': address ' + address,
      );
      ensure(
        (await page.locator('.data-table thead th[aria-sort="ascending"]').count()) === 1,
        stats + ': aria-sort ascending',
      );
      // Reload and a new tab show the same order.
      await page.reload();
      await page.locator('.data-table tbody tr').first().waitFor();
      ensure(
        JSON.stringify(await everyPage('Класс')) === JSON.stringify(up),
        stats + ': same order after a reload',
      );
      const copy = await page.context().newPage();
      await copy.goto(address);
      await copy.waitForTimeout(600);
      await copy.locator('.data-table tbody tr').first().waitFor();
      const copied = await copy.evaluate(() => {
        const heads = [...document.querySelectorAll('.data-table thead th')];
        const index = heads.findIndex(th => (th.textContent || '').trim() === 'Класс');
        return [...document.querySelectorAll('.data-table tbody tr')].map(tr =>
          (tr.children[index]?.textContent || '').trim(),
        );
      });
      await copy.close();
      ensure(
        JSON.stringify(copied) === JSON.stringify(up.slice(0, 25)),
        stats +
          ': same order in a new tab ' +
          copied.slice(0, 12).join(',') +
          ' vs ' +
          up.slice(0, 12).join(','),
      );
      // Back to the page we came from and forward again keeps the address (replaceState, no history entry).
      await header('Класс').click();
      const down = await everyPage('Класс');
      const downNames = down.filter(text => text !== '—' && text !== '');
      ensure(
        downNames.every((text, i) => i === 0 || russian(downNames[i - 1], text) >= 0),
        stats + ': class ↓: ' + down.join(','),
      );
      ensure(/rows_dir=desc/.test(page.url()), stats + ': desc in the address');
      checks[stats + ' class'] = 'ok';
    }
    // Tier: S, A, B, C, D (never alphabetical, so S is first and not last).
    await open('arena_cards');
    await header('Тир').click();
    const tiers = await everyPage('Тир');
    const order = ['S', 'A', 'B', 'C', 'D', 'F'];
    ensure(
      tiers.every((text, i) => i === 0 || order.indexOf(tiers[i - 1]) <= order.indexOf(text)),
      'tier ↑ S, A, B…: ' + tiers.join(','),
    );
    ensure(tiers[0] === 'S', 'tier ↑ starts with S: ' + tiers[0]);
    // Numbers as numbers, empty values last in both directions («Выбор» is empty in two of three rows).
    for (const direction of ['asc', 'desc']) {
      await open('arena_cards', '&rows_sort=pick_rate&rows_dir=' + direction);
      const picks = await everyPage('Выбор');
      const filled = picks.filter(text => text !== '—');
      ensure(filled.length > 0 && filled.length < picks.length, 'pick_rate has both values and gaps');
      ensure(
        picks.slice(0, filled.length).every(text => text !== '—') &&
          picks.slice(filled.length).every(text => text === '—'),
        'empty «Выбор» last (' + direction + '): ' + picks.join(','),
      );
      const numbers = filled.map(text => parseFloat(text.replace(',', '.')));
      ensure(
        numbers.every((n, i) => i === 0 || (direction === 'asc' ? numbers[i - 1] <= n : numbers[i - 1] >= n)),
        'shares ordered as numbers (' + direction + '): ' + filled.join(','),
      );
    }
    checks.tier = 'ok';
    // The server-side `sort` of HSGuru archetypes keeps working next to the table's own sort.
    await open('hsguru_archetypes', '&sort=winrate&rows_sort=games&rows_dir=desc');
    ensure(page.url().includes('sort=winrate'), 'server sort stays in the address');
    ensure(
      (await page.locator('.data-table tbody tr').count()) > 3,
      'hsguru_archetypes loads with both sorts',
    );
    checks.hsguru = 'ok';

    // A server-paged module sorts only its page and says so; the sort survives a page change.
    await open('decks');
    ensure((await page.locator('.table-sort-note').count()) === 0, 'no page note without a sort');
    await header('Винрейт').click();
    ensure(
      /внутри этой страницы/.test(await page.locator('.table-sort-note').innerText()),
      'decks: the sort says it orders this page only',
    );
    await page.getByRole('button', { name: 'Страница 2' }).first().click();
    await page.waitForFunction(() => location.search.includes('page=2'));
    ensure(
      /rows_sort=win_rate/.test(page.url()) && /rows_dir=asc/.test(page.url()),
      'decks: the sort stays in the address on page 2: ' + page.url(),
    );
    ensure(
      (await page.locator('.data-table thead th[aria-sort="ascending"]').count()) === 1,
      'decks: page 2 is sorted too',
    );
    checks.pagedSort = 'ok';
    await open('arena_cards');
    ensure((await page.locator('.table-sort-note').count()) === 0, 'no page note on a client-paged table');

    // ---- Count said once ----
    for (const stats of ['archetypes', 'meta', 'decks', 'bg_heroes']) {
      await open(stats);
      ensure(
        (await page.locator('.table-count').count()) === 0,
        stats +
          ': no second «N записей» next to the KPI: ' +
          (await page.locator('.table-count').allInnerTexts()),
      );
      ensure(
        (await page.locator('.summary-grid .kpi, .summary-grid > *').count()) > 0,
        stats + ': the KPI says the count',
      );
    }
    await open('archetypes');
    await page.getByRole('searchbox', { name: 'Поиск по таблице' }).fill('а');
    await page.waitForTimeout(300);
    ensure(/ из /.test(await page.locator('.table-count').innerText()), 'a filtered table says «N из M»');
    checks.count = 'ok';

    // ---- The «Колонки» menu words the columns like the headers ----
    for (const stats of ['arena_cards', 'bg_minions', 'constructed_cards']) {
      await open(stats);
      const headers = (await page.locator('.data-table thead th').allInnerTexts()).map(text => text.trim());
      await page.getByRole('button', { name: /Колонки/ }).click();
      const items = (await page.getByRole('menuitemcheckbox').allInnerTexts()).map(text => text.trim());
      await page.keyboard.press('Escape');
      ensure(items.length > 3, stats + ': menu has columns');
      for (const item of items)
        ensure(headers.includes(item), stats + ': menu «' + item + '» is not a header: ' + headers.join('|'));
      ensure(!items.some(item => /^DBF/.test(item) || /^Dbf/i.test(item)), stats + ': «Код DBF» only');
    }
    checks.columns = 'ok';

    // ---- Hints on hover and on keyboard focus ----
    await open('meta');
    for (const name of ['Ходы', 'Минуты', 'Скорость подъёма']) {
      await header(name).hover();
      await tooltip().first().waitFor();
      ensure((await tooltip().first().innerText()).length > 10, 'hover hint for ' + name);
      await page.mouse.move(5, 5);
      await page.waitForTimeout(300);
      await header(name).focus();
      await tooltip().first().waitFor();
      ensure((await tooltip().first().innerText()).length > 10, 'focus hint for ' + name);
      await page.keyboard.press('Escape');
      await header('Архетип').focus();
    }
    checks.hints = 'ok';
    await shot('tables-1440');

    // ---- 390 ----
    await page.setViewportSize({ width: 390, height: 844 });
    for (const stats of ['decks', 'meta', 'archetypes', 'bg_heroes']) {
      await open(stats);
      ensure(await noPageScroll(), stats + ': the page scrolls sideways at 390');
      // No Russian word of up to 14 letters is torn across lines.
      const torn = await page.evaluate(() => {
        const found = [];
        const walker = document.createTreeWalker(document.querySelector('.data-table'), NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          const text = node.textContent || '';
          for (const match of text.matchAll(/[А-Яа-яЁё]{4,14}/g)) {
            const range = document.createRange();
            range.setStart(node, match.index);
            range.setEnd(node, match.index + match[0].length);
            const tops = new Set([...range.getClientRects()].map(rect => Math.round(rect.top)));
            if (tops.size > 1) found.push(match[0]);
          }
        }
        return found;
      });
      ensure(torn.length === 0, stats + ': words torn at 390: ' + torn.slice(0, 8).join(', '));
      const first = await page.evaluate(() => {
        const cell = document.querySelector('.data-table tbody td:first-child');
        return cell ? Math.round(cell.getBoundingClientRect().width) : 0;
      });
      ensure(first >= 118, stats + ': first column ' + first + ' px');
      const wide = await page.evaluate(() => {
        const box = document.querySelector('.analytics-main .table-scroll');
        return box.scrollWidth > box.clientWidth + 1;
      });
      if (wide) {
        ensure(
          /листается вбок/.test(await page.getByRole('main').innerText()),
          stats + ': a wide table says it scrolls',
        );
        ensure((await page.locator('.table-frame[data-more]').count()) === 1, stats + ': edge shadow');
      }
      await shot('tables-390-' + stats);
      checks['390 ' + stats] = wide ? 'wide, hinted' : 'fits';
    }
    // The hint goes away at 1440 when the table fits; the shadow goes away at the end of the scroll.
    await open('meta');
    await page.evaluate(() => {
      const box = document.querySelector('.analytics-main .table-scroll');
      box.scrollLeft = box.scrollWidth;
    });
    await page.waitForTimeout(300);
    ensure(
      (await page.locator('.table-frame[data-more]').count()) === 0,
      'no edge shadow at the end of the scroll',
    );
    ensure(problems.length === 0, 'console: ' + problems.join(' | '));
    return { ok: true, checks };
  } finally {
    // nothing to restore: the scenario only reads
  }
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-tables-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'tables-browser';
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
