// Browser scenario for the streaming Overview (E26 S1c): every block appears when its own module answers.
// Needs a running panel and the fixture server (see README, «Обзор по блокам»):
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 PANEL_FIXTURE_ORIGIN=http://127.0.0.1:18768 node tests/stats-home-stream-browser.mjs
// The delay of a module is set on the fixture at run time (`/test/delay?modules=arena:3000`) and cleared in the end.
// The playwright-cli `run-code` sandbox has no URL, Buffer, setTimeout or process: only `page` methods and plain values.
export default async function verify(page, root, fixture, output) {
  const checks = {};
  const timings = {};
  const delay = spec => page.request.get(fixture + '/test/delay?modules=' + spec);
  const fail = modules => page.request.get(fixture + '/test/fail?modules=' + modules.join(','));
  try {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    // The page records when each finished block became visible (ms from the start of the navigation) and the layout shift.
    await page.addInitScript(() => {
      const state = { t: {}, cls: 0 };
      window.__stream = state;
      new PerformanceObserver(list => {
        for (const entry of list.getEntries()) if (!entry.hadRecentInput) state.cls += entry.value;
      }).observe({ type: 'layout-shift', buffered: true });
      const shown = element => element && !element.closest('[hidden]');
      const scan = () => {
        const mark = key => {
          if (!(key in state.t)) state.t[key] = Math.round(performance.now());
        };
        if (shown(document.querySelector('.stats-home h1'))) mark('heading');
        if (shown(document.querySelector('[data-block="catalog"]'))) mark('catalog');
        if (shown(document.querySelector('[data-block="sources"] h2'))) mark('sources');
        for (const card of document.querySelectorAll('.stats-home__card[data-card]'))
          if (shown(card)) mark('card_' + card.getAttribute('data-card'));
        for (const holder of document.querySelectorAll('[data-skeleton]'))
          if (shown(holder)) mark('skeleton_' + holder.getAttribute('data-skeleton'));
      };
      new MutationObserver(scan).observe(document, { childList: true, subtree: true });
      document.addEventListener('DOMContentLoaded', scan);
    });
    const visible = selector => page.locator(selector + ':visible');
    const heightOf = selector =>
      page.evaluate(sel => {
        const element = [...document.querySelectorAll(sel)].find(item => !item.closest('[hidden]'));
        return element ? element.getBoundingClientRect().height : -1;
      }, selector);
    const open = async width => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto('about:blank');
      await page.goto(root + '/?action=analytics', { waitUntil: 'commit' });
    };
    const finish = async () => {
      await visible('.stats-home__card[data-card="arena"]').first().waitFor({ timeout: 15000 });
      await visible('[data-block="sources"] h2').first().waitFor({ timeout: 15000 });
      await page.waitForTimeout(500); // late layout shifts are reported with a delay
      return page.evaluate(() => ({
        ...window.__stream.t,
        cls: Math.round(window.__stream.cls * 1000) / 1000,
      }));
    };

    // 1. One slow module (arena, 3 s): the other blocks are there within a second, the slow card is a placeholder and
    //    fills in later; three runs in a row, no layout shift above 0.1 at 1440 and 390.
    await delay('arena:3000');
    for (const width of [1440, 390]) {
      for (let run = 0; run < 3; run++) {
        await open(width);
        await visible('.stats-home__card[data-card="standard"]').first().waitFor({ timeout: 10000 });
        const early = await page.evaluate(() => ({
          ...window.__stream.t,
          pending: [...document.querySelectorAll('[data-skeleton]')]
            .filter(item => !item.closest('[hidden]'))
            .map(item => item.getAttribute('data-skeleton')),
        }));
        ensure(
          early.pending.includes('arena') && early.pending.length === 1,
          'width ' + width + ': only the slow card is still a placeholder: ' + early.pending.join(','),
        );
        if (run === 0)
          await page.screenshot({ path: output + '/stream-' + width + '-pending.png', fullPage: true });
        const done = await finish();
        const fast = ['heading', 'catalog', 'sources', 'card_standard', 'card_wild', 'card_bg'];
        for (const key of fast)
          ensure(
            done[key] !== undefined && done[key] <= 1000,
            width + ' run ' + run + ': ' + key + ' at ' + done[key],
          );
        ensure(done.card_arena >= 2900, width + ' run ' + run + ': the slow card came at ' + done.card_arena);
        ensure(done.cls <= 0.1, width + ' run ' + run + ': layout shift ' + done.cls);
        ensure((await page.locator('[data-skeleton]').count()) === 0, 'A placeholder is left after the load');
        timings[width + '-' + run] = done;
        if (run === 0)
          await page.screenshot({ path: output + '/stream-' + width + '-loaded.png', fullPage: true });
      }
    }
    checks.slowModuleHoldsOnlyItself = true;
    checks.layoutShift = true;

    // 2. A slow `sources` does not hold the four cards (they wait for its freshness norm only for half a second).
    await delay('sources:3000');
    await open(1440);
    await visible('.stats-home__card[data-card="arena"]').first().waitFor({ timeout: 10000 });
    const cards = await page.evaluate(() => ({
      ...window.__stream.t,
      sourcesPending: !!document.querySelector('[data-skeleton="sources"]:not([hidden] *)'),
    }));
    ensure(cards.card_arena <= 1000, 'Cards wait for the slow sources: ' + cards.card_arena);
    ensure(cards.sourcesPending, '«Сбор данных» is not a placeholder while its module answers');
    await visible('[data-block="sources"] h2').first().waitFor({ timeout: 15000 });
    checks.slowSourcesHoldsOnlyItself = true;

    // 3. A placeholder is as tall as the finished block (the page does not move when the block arrives).
    await delay('arena:1500,sources:1500');
    for (const width of [1440, 390]) {
      await open(width);
      await visible('.stats-home__card[data-card="standard"]').first().waitFor({ timeout: 10000 });
      await visible('[data-skeleton="sources"]').first().waitFor({ timeout: 10000 });
      const pending = {
        card: await heightOf('[data-skeleton="arena"]'),
        sources: await heightOf('[data-skeleton="sources"]'),
      };
      await finish();
      const ready = {
        card: await heightOf('.stats-home__card[data-card="arena"]'),
        sources: await heightOf('[data-block="sources"]'),
      };
      ensure(
        Math.abs(pending.card - ready.card) <= 16,
        width + ': card ' + pending.card + ' → ' + ready.card,
      );
      ensure(
        Math.abs(pending.sources - ready.sources) <= 24,
        width + ': sources ' + pending.sources + ' → ' + ready.sources,
      );
    }
    checks.placeholderSize = true;

    // 4. A slow module that fails: the message appears in its own card only, after the wait.
    await delay('arena:1000');
    await fail(['arena']);
    await open(1440);
    await visible('.stats-home__card[data-card="standard"]').first().waitFor({ timeout: 10000 });
    await visible('.stats-home__card[data-card="arena"]').first().waitFor({ timeout: 15000 });
    ensure(
      (await visible('.stats-home__card[data-card="arena"]').first().getAttribute('data-status')) === 'error',
      'The arena card does not show its failure',
    );
    ensure(
      (await visible('.stats-home__card[data-status="error"]').count()) === 1,
      'The failure spread to other cards',
    );
    ensure(
      (await visible('[data-block="sources"] [role="status"]').count()) === 0,
      'The failure reached the sources',
    );
    checks.failureStaysInBlock = true;

    ensure(pageErrors.length === 0, 'Page errors: ' + pageErrors.join('; '));
    checks.noPageErrors = true;
    await page.evaluate(value => {
      window.streamTimings = value;
    }, timings);
    return checks;
  } catch (error) {
    // Names the last passed check: a failure inside a run-code script has no stack of its own.
    throw Error('after ' + (Object.keys(checks).pop() || 'start') + ': ' + error.message);
  } finally {
    await delay('');
    await fail([]);
  }
}

// Optional local browser gate; uses fixture sessions and blocks all remote requests.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  const fixture = process.env.PANEL_FIXTURE_ORIGIN || 'http://127.0.0.1:18768';
  for (const value of [origin, fixture])
    if (!['127.0.0.1', 'localhost'].includes(new URL(value).hostname))
      throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-stats-home-stream-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'stats-home-stream';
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
      const checks = await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(fixture)},${JSON.stringify(output)});
      await page.evaluate(value => { window.uxQaResults = value; }, checks);
    }`;
    command('run-code', code);
    console.log(command('eval', '() => ({ checks: window.uxQaResults, timings: window.streamTimings })'));
  } finally {
    command('close');
  }
}
