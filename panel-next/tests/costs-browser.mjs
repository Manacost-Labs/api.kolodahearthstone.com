// Browser scenario for «Расходы» and «Запуски» (E26 S4): no usage reads «—» with ONE banner (reason + action), never
// zeros; an unknown figure is a dash, a real zero stays a zero; the filter «Источник» is labelled and filters; the
// initiator is Russian; one h1 per tab; no horizontal scroll at 1440 and 390.
// Needs the fixture server (modes via /test/usage) and a running panel (see README):
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 PANEL_FIXTURE_ORIGIN=http://127.0.0.1:18768 node tests/costs-browser.mjs
// Live data (no token): PANEL_FIXTURE_ANALYTICS=live for the fixture server, then PANEL_USAGE_LIVE=1 for this script
// (only the «off» checks run; GET only). The playwright-cli `run-code` sandbox has no URL, Buffer or setTimeout:
// this function uses only `page` methods, plain strings and JSON.
export default async function verify(page, root, output, fixture, live) {
  const checks = {};
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  const setMode = async mode => {
    if (!live) await page.request.get(fixture + '/test/usage?mode=' + mode);
  };
  const open = async (tab, query) => {
    await page.goto(root + '/?action=sources&tab=' + tab + (query || ''));
    await page.getByRole('main').waitFor();
    await page.waitForTimeout(600);
  };
  const noScroll = () =>
    page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
  const mainText = () => page.getByRole('main').innerText();
  const shot = name =>
    output ? page.screenshot({ path: output + '/' + name + '.png', fullPage: true }) : null;
  const problems = [];
  page.on('console', message => {
    if (message.type() === 'error' && !/Failed to load resource/.test(message.text()))
      problems.push(message.text());
  });
  page.on('pageerror', error => problems.push(error.message));
  try {
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      const at = name => name + '-' + width;

      // 1. No usage: dashes, one banner, no jargon, no fallback badge, one h1.
      await setMode('off');
      await open('costs');
      const off = await mainText();
      ensure(
        /Расходы и объём пока не считаются: .+ Что сделать: .+/.test(off),
        at('banner text') + ': ' + off.slice(0, 300),
      );
      ensure(!/[Сс]лужебн/.test(off), at('jargon «служебный токен»'));
      ensure(!/Резервные данные/.test(off), at('«Резервные данные» shown'));
      ensure(!/Обновлено/.test(off), at('«Обновлено» without data'));
      ensure((await page.locator('[data-usage-notice]').count()) === 1, at('banner count'));
      ensure((await page.getByRole('main').locator('.notice').count()) === 1, at('one .notice in the tab'));
      ensure((await page.locator('h1').count()) === 1, at('one h1'));
      const kpis = await page.locator('.stats-kpis .kpi, .stats-kpis article').allInnerTexts();
      ensure(
        kpis.length > 0 &&
          kpis.every(text => !/(^|\s)0(\s|$)|\$0\.00|0 Б/.test(text.replace(/[^\S\n]+/g, ' '))),
        at('zero in KPI') + JSON.stringify(kpis),
      );
      ensure(!/\$0\.00|(^|\s)0 Б|(^|\s)0 запрос/.test(off), at('zero text'));
      ensure(!/Расход сборщиков вне реестра/.test(off), at('second message about collectors'));
      ensure(await noScroll(), at('scroll off'));
      await shot(at('costs-off'));
      if (live) {
        checks[at('live')] = 'ok';
        continue;
      }

      // 2. Usage with gaps: unknown is «—», a real zero is 0.
      await setMode('sparse');
      await open('costs');
      const decodo = await page.locator('.provider-cards article[data-provider="decodo"]').innerText();
      const scrape = await page.locator('.provider-cards article[data-provider="scrape_do"]').innerText();
      ensure(
        /Трафик\s*\n?—/.test(decodo) && /Расход\s*\n?—/.test(decodo),
        at('Decodo unknown is a dash') + decodo,
      );
      ensure(
        /Трафик\s*\n?0 Б/.test(scrape) && /Расход\s*\n?\$0\.00/.test(scrape),
        at('Scrape.do real zero') + scrape,
      );
      ensure((await page.locator('[data-usage-notice]').count()) === 0, at('no banner with usage'));
      const row = await page
        .getByRole('row')
        .filter({ hasText: 'Decodo' })
        .filter({ hasText: '2026-10' })
        .first()
        .innerText();
      ensure(/—/.test(row) && !/\$0\.00|0 Б/.test(row), at('Decodo table row') + row);
      ensure(await noScroll(), at('scroll sparse'));

      // 3. Full usage and the filter «Источник».
      await setMode('on');
      await open('costs');
      const label = await page.locator('.stats-field label', { hasText: 'Источник' }).count();
      ensure(label === 1, at('filter label'));
      // On a phone the fields are folded behind «Фильтры»: open the panel, the hint is there.
      const fold = page.locator('.stats-filters-toggle__button');
      if (await fold.isVisible()) {
        ensure((await fold.getAttribute('aria-expanded')) === 'false', at('filters are folded'));
        await fold.click();
      }
      ensure(/id источника из списка, например hsreplay_/.test(await mainText()), at('filter hint'));
      ensure(
        await page.locator('.stats-field small', { hasText: 'id источника из списка' }).isVisible(),
        at('filter hint is visible'),
      );
      await page.getByRole('main').getByText('Источники по расходу').click();
      ensure(
        (await page.locator('.provider-breakdowns details').last().locator('tbody tr').count()) === 2,
        at('two sources'),
      );
      const input = page.locator('input[name="source_id"]');
      await input.fill('hsguru_meta_matrix');
      await input.press('Enter');
      await page.waitForURL('**source_id=hsguru_meta_matrix**');
      await page.getByRole('main').getByText('Источники по расходу').waitFor();
      await page.waitForTimeout(600);
      const details = page.locator('.provider-breakdowns details').last();
      if (!(await details.evaluate(node => node.open))) await details.locator('summary').click();
      ensure((await details.locator('tbody tr').count()) === 1, at('filtered to one source'));
      ensure(/hsguru_meta_matrix/.test(await details.innerText()), at('the typed source stays'));
      ensure(await noScroll(), at('scroll on'));
      // The wide table (all 11 columns of the live module) may scroll inside its own region, never the page.
      const region = await page.evaluate(() => {
        const box = document.querySelector('.analytics-main .table-scroll');
        if (!box) return null;
        const rect = box.getBoundingClientRect();
        return {
          overflowX: getComputedStyle(box).overflowX,
          columns: box.querySelectorAll('thead th').length,
          inside: rect.left >= 0 && rect.right <= window.innerWidth + 1,
        };
      });
      ensure(region !== null, at('costs table region'));
      ensure(region.columns >= 11, at('all columns stay') + JSON.stringify(region));
      ensure(region.inside, at('table region inside the screen') + JSON.stringify(region));
      ensure(
        ['auto', 'scroll'].includes(region.overflowX),
        at('table scrolls inside its container') + JSON.stringify(region),
      );
      await shot(at('costs-on'));

      // 4. «Запуски»: Russian initiator, one h1, the next run without UTC in the card, no «ещё расписаний:».
      await open('runs');
      const runs = await page.locator('.runs-table tbody tr td:nth-child(5)').allInnerTexts();
      ensure(runs.length > 0, at('run rows'));
      ensure(
        runs.every(text => !/trigger\.dev|scheduled refresh|manual|admin-api|github:/i.test(text)),
        at('raw initiator') + JSON.stringify(runs),
      );
      ensure(
        runs.some(text => text.trim() === 'Автоматически'),
        at('«Автоматически»') + JSON.stringify(runs),
      );
      ensure((await page.locator('h1').count()) === 1, at('one h1 on runs'));
      const next = await page
        .locator('.summary-grid .kpi', { hasText: 'Следующий запуск' })
        .first()
        .innerText();
      ensure(!/UTC/.test(next), at('UTC in the next-run card') + next);
      ensure(!/ещё расписаний:/.test(await mainText()), at('schedule jargon'));
      ensure(await noScroll(), at('scroll runs'));
      await shot(at('runs'));
      // 5. The module fails to load: one message, not a second one about the collectors outside the registry.
      await page.request.get(fixture + '/test/fail?modules=providers,sources');
      await open('costs');
      const failed = await mainText();
      ensure(!/Расход сборщиков вне реестра/.test(failed), at('collectors notice after a failure'));
      ensure(
        (await page.getByRole('main').getByRole('alert').count()) === 1,
        at('one alert after a failure'),
      );
      await page.request.get(fixture + '/test/fail?modules=');
      checks[at('ok')] = 'ok';
    }
    ensure(problems.length === 0, 'console: ' + problems.join(' | '));
    return { ok: true, checks };
  } finally {
    if (!live) await setMode('on');
  }
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const fixture = process.env.PANEL_FIXTURE_ORIGIN || 'http://127.0.0.1:18768';
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-costs-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'costs-browser';
  const live = process.env.PANEL_USAGE_LIVE === '1';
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
      return JSON.stringify(await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)},${JSON.stringify(fixture)},${live}));
    }`;
    const out = command('run-code', code);
    console.log(out);
    if (/### Error|Error:/.test(out)) process.exitCode = 1;
  } finally {
    command('close');
  }
}
