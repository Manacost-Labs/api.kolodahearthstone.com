// States of a statistics page (E26 S6a, #240): a load failure is a failure (reason + «Повторить»), never «данных нет»;
// the freshness note is the one of the Overview tile; the count is said once.
// Needs the fixture server behind tests/stats-states-fixture-proxy.mjs (panel backend = the proxy, fixture = the proxy too):
//   PANEL_FIXTURE_PORT=19550 node tests/fixture-server.mjs &
//   STATES_PROXY_PORT=19551 STATES_PROXY_TARGET=http://127.0.0.1:19550 node tests/stats-states-fixture-proxy.mjs &
//   PANEL_BACKEND_ORIGIN=http://127.0.0.1:19551 PANEL_PUBLIC_ORIGIN=http://127.0.0.1:4950 PORT=4950 npm start
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4950 PANEL_FIXTURE_ORIGIN=http://127.0.0.1:19551 PLAYWRIGHT_SESSION=<own> node tests/stats-states-browser.mjs
export default async function verify(page, root, fixture, output) {
  const checks = {};
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const ensure = (condition, message) => {
    if (!condition) throw Error(message);
  };
  const get = path => page.request.get(fixture + path);
  const shot = async name => {
    if (output) await page.screenshot({ path: `${output}/${name}.png`, fullPage: false });
  };
  const body = async () => (await page.locator('main, body').first().innerText()).replace(/\s+/g, ' ');
  const headBox = async () => {
    const box = await page.locator('h1').first().boundingBox();
    return [Math.round(box.x), Math.round(box.y), Math.round(box.width)].join(',');
  };
  const forbidden = ['Актуальный набор', 'Резервные данные', 'Измените фильтры', 'данных нет'];

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await get('/test/fail?modules=');
    await get('/proxy/flags');

    // 1. «Мета» and «Расходы»: the failure is one state inside the data block; the heading does not move.
    for (const [name, ok, failing] of [
      ['meta', '/?action=analytics&stats=meta', '/?action=analytics&stats=meta&fixture_fail=1'],
      ['costs', '/?action=sources&tab=costs', '/?action=sources&tab=costs&fixture_fail=1'],
    ]) {
      await page.goto(root + ok);
      await page.locator('h1').first().waitFor();
      await page.locator('.stats-body, .costs, main').first().waitFor();
      const before = await headBox();
      const heading = (await page.locator('h1').first().innerText()).trim();
      await shot(`${name}-ok-${width}`);
      await page.goto(root + failing);
      await page.locator('h1').first().waitFor();
      const alert = page.getByRole('alert').filter({ hasText: 'Не удалось загрузить' });
      await alert.waitFor();
      const box = alert.locator('xpath=..');
      const text = (await box.innerText()).replace(/\s+/g, ' ');
      ensure(/Не удалось загрузить: \S/.test(text), `${name} ${width}: no reason: ${text}`);
      ensure(
        !/загрузить: Не удалось загрузить/i.test(text),
        `${name} ${width}: the lead-in repeats: ${text}`,
      );
      const retry = box.getByRole('button', { name: 'Повторить' });
      ensure((await retry.count()) === 1, `${name} ${width}: no «Повторить»`);
      const page_text = await body();
      for (const word of forbidden)
        ensure(!page_text.includes(word), `${name} ${width}: «${word}» on a failed page`);
      ensure(!/Из кэша/.test(page_text), `${name} ${width}: «Из кэша» is back`);
      ensure(
        (await page.locator('.notice.bad').count()) === 0,
        `${name} ${width}: the red banner above the page is back`,
      );
      ensure((await page.locator('h1').first().innerText()).trim() === heading, `${name}: heading text`);
      ensure(
        (await headBox()) === before,
        `${name} ${width}: the heading moved: ${before} → ${await headBox()}`,
      );
      const textBox = await alert.boundingBox();
      const buttonBox = await retry.boundingBox();
      ensure(buttonBox && buttonBox.width > 40, `${name} ${width}: the button is not visible`);
      if (width === 1440)
        ensure(
          Math.abs(buttonBox.y + buttonBox.height / 2 - (textBox.y + textBox.height / 2)) < 30,
          `${name}: the button is not next to the reason`,
        );
      else ensure(buttonBox.x + buttonBox.width <= width, `${name} ${width}: the button leaves the screen`);
      await shot(`${name}-fail-${width}`);
    }
    checks[`failure${width}`] = true;
  }

  // 2. «Повторить» after the failure is gone: data without a reload of the page.
  await page.setViewportSize({ width: 1440, height: 900 });
  await get('/test/fail?modules=meta');
  await page.goto(root + '/?action=analytics&stats=meta');
  const failed = page.getByRole('alert').filter({ hasText: 'Не удалось загрузить' });
  await failed.waitFor();
  await page.evaluate(() => {
    window.__noReload = 'same document';
    window.__alert = document.querySelector('p[role=alert]');
  });
  // Still failing: the alert is a new element, so it is announced again.
  await page.getByRole('button', { name: 'Повторить' }).click();
  await page.waitForFunction(() => {
    const now = document.querySelector('p[role=alert]');
    return now && now !== window.__alert;
  });
  await get('/test/fail?modules=');
  await page.getByRole('button', { name: 'Повторить' }).click();
  await page.locator('.stats-kpis').waitFor();
  await page.waitForFunction(
    () => document.activeElement?.getAttribute('aria-label') === 'Данные статистики',
  );
  ensure(
    (await page.getByRole('alert').filter({ hasText: 'Не удалось загрузить' }).count()) === 0,
    'The error stays after a successful retry',
  );
  ensure((await page.evaluate(() => window.__noReload)) === 'same document', 'The retry reloaded the page');
  checks.retry = true;

  // 3. An empty set without a failure keeps its own words.
  await page.goto(root + '/?action=analytics&stats=card');
  await page.locator('h1').first().waitFor();
  const required = await body();
  ensure(!/Не удалось загрузить/.test(required), 'A page waiting for a card name is shown as a failure');
  checks.notAFailure = true;

  // 4. One freshness note: the page says what the tile on the Overview says; «Из кэша · N секунд» never shows.
  for (const [flags, expected] of [
    ['module=arena&stale=1', 'данные устарели'],
    ['module=arena&stale_cache=1', 'источник на резерве'],
    ['module=arena&stale=1&stale_cache=1', 'данные устарели · источник на резерве'],
  ]) {
    await get('/proxy/flags?' + flags);
    await page.goto(root + '/?action=analytics');
    const tile = page.locator('.stats-home__card[data-card="arena"] .stats-home__fresh');
    await tile.waitFor();
    const tileText = (await tile.innerText()).trim();
    await page.goto(root + '/?action=analytics&stats=arena');
    const badge = page.locator('.data-status .status-badge');
    await badge.waitFor();
    const pageNote = (await badge.innerText()).trim();
    ensure(
      pageNote === tileText && pageNote === expected,
      `${flags}: tile «${tileText}», page «${pageNote}», want «${expected}»`,
    );
    ensure(
      !/Из кэша|Резервные данные|источник на резерве.*источник на резерве/.test(await body()),
      `${flags}: old labels`,
    );
    if (flags === 'module=arena&stale=1') await shot('arena-stale-1440');
  }
  await get('/proxy/flags');
  checks.freshnessLikeTile = true;

  // 4b. A hung `sources` (the norm) does not hold the page: it opens in about 3 s, with data and without an age norm.
  await get('/proxy/flags?module=arena&stale=1&source=fixture_source_04');
  await get('/proxy/hang?module=sources');
  const started = Date.now();
  await page.goto(root + '/?action=analytics&stats=arena');
  await page.locator('.stats-kpis').waitFor();
  const took = Date.now() - started;
  ensure(took < 4500, 'A hung «sources» held the page for ' + took + ' ms');
  ensure(
    (await page.getByRole('alert').filter({ hasText: 'Не удалось загрузить' }).count()) === 0,
    'A hung «sources» shows as a failure of the page',
  );
  ensure(
    (await page.locator('.data-status .status-badge').innerText()).trim() === 'данные устарели',
    'Without the norm only the flag warns',
  );
  await get('/proxy/hang');
  await get('/proxy/flags');
  checks.hungSources = took;

  // 5. «Колоды»: one count («1–25 из N»), no «25 записей» beside it; the plain page shows no warning badge.
  await page.goto(root + '/?action=analytics&stats=decks');
  await page.locator('.stats-pager__caption').waitFor();
  const caption = (await page.locator('.stats-pager__caption').innerText()).trim();
  ensure(/^1–25 из \d/.test(caption.replace(/\s/g, ' ')), 'Pager caption: ' + caption);
  ensure(
    !/\d+\s+запис/.test(await body()),
    'A second count «N записей» next to the pager: ' + (await body()).slice(0, 400),
  );
  ensure((await page.locator('.data-status .status-badge').count()) === 0, 'A badge on fresh data');
  await shot('decks-1440');
  checks.oneCount = true;

  // 6. The date of the data goes through <Time>: age + tooltip, no hand-made relative text.
  await page.goto(root + '/?action=analytics&stats=meta');
  const kpiDate = page.locator('.stats-kpis article', { hasText: 'Данные на' }).locator('time');
  await kpiDate.waitFor();
  ensure(/UTC/.test((await kpiDate.getAttribute('title')) || ''), 'The «Данные на» tooltip has no UTC');
  checks.dateIsTime = true;

  ensure(pageErrors.length === 0, 'Page errors: ' + pageErrors.join(' | '));
  return checks;
}

if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  const fixture = process.env.PANEL_FIXTURE_ORIGIN || 'http://127.0.0.1:18921';
  for (const value of [origin, fixture])
    if (!['127.0.0.1', 'localhost'].includes(new URL(value).hostname))
      throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '';
  if (output) await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'stats-states-regression';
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
      return JSON.stringify(await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(fixture)},${JSON.stringify(output)}));
    }`;
    console.log(command('run-code', code));
  } finally {
    command('close');
  }
}
