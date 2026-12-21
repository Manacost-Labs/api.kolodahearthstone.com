// Browser scenario for catalogue artwork (E25 S5): a picture below the first screen must not turn into
// «Нет изображения», and the next link is tried only when the previous one really failed.
// Needs the local fixture and panel (see README):
//   PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/artwork-browser.mjs
// Pictures are answered by `page.route` (the fixture rows point at api.kolodahearthstone.com/uploads/**);
// nothing leaves the machine. The playwright-cli `run-code` sandbox has no URL, setTimeout or Buffer:
// this function uses only `page` methods and plain JSON.
export default async function verify(page, root, output) {
  const checks = {};
  try {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    // The fixture rows list the art (.jpg) first and the card image (.png) second.
    const mode = { art: 'ok', card: 'ok', artDelay: 0 };
    const hits = { art: 0, card: 0 };
    const svg =
      '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#888"/></svg>';
    const answer = kind => async route => {
      hits[kind] += 1;
      if (kind === 'art' && mode.artDelay) await page.waitForTimeout(mode.artDelay);
      if (mode[kind] === '404') return route.fulfill({ status: 404, body: 'missing' });
      return route.fulfill({ contentType: 'image/svg+xml', body: svg });
    };
    await page.route('**/uploads/art/*.jpg', answer('art'));
    await page.route('**/uploads/cards/*.png', answer('card'));

    const tiles = () => page.locator('.card-tile');
    const count = state => page.locator('.card-tile .artwork[data-state="' + state + '"]').count();
    const settled = () =>
      page.waitForFunction(
        () => document.querySelector('.catalog-results')?.getAttribute('aria-busy') === 'false',
      );
    const load = async query => {
      await page.goto(root + '/?' + query);
      await settled();
    };
    // Walks the page twice: a link that fails on the first pass leaves the next one waiting for the screen.
    const scrollThrough = async () => {
      const total = await tiles().count();
      for (let pass = 0; pass < 2; pass += 1) {
        for (let i = 0; i < total; i += 3) await tiles().nth(i).scrollIntoViewIfNeeded();
        await tiles().last().scrollIntoViewIfNeeded();
        await page.waitForTimeout(400);
      }
    };
    const waitFor = (fn, arg, message) =>
      page.waitForFunction(fn, arg, { timeout: 8000 }).catch(() => {
        throw Error(message);
      });
    const allReady = () =>
      page.waitForFunction(
        () => {
          const all = document.querySelectorAll('.card-tile .artwork');
          return all.length > 0 && [...all].every(el => el.dataset.state === 'ready');
        },
        null,
        { timeout: 8000 },
      );
    const describe = async () =>
      'ready ' +
      (await count('ready')) +
      ', loading ' +
      (await count('loading')) +
      ', missing ' +
      (await count('missing'));

    await page.setViewportSize({ width: 1440, height: 760 });

    // 1. Working art: every tile, including those far below the first screen, shows its picture.
    await load('card_type=hero_skin&view=grid&per_page=50');
    const total = await tiles().count();
    ensure(total >= 20, 'fixture catalogue is too short for a scroll test: ' + total);
    ensure(
      ((await tiles().last().boundingBox()) || { y: 0 }).y > 760,
      'last tile is inside the first screen, nothing is lazy',
    );
    await scrollThrough();
    await allReady().catch(async () => {
      throw Error('working art: not every tile shows a picture (' + (await describe()) + ')');
    });
    ensure((await page.locator('.art-empty').count()) === 0, 'working art: «Нет изображения» is shown');
    ensure(hits.card === 0, 'working art: the second link was requested without an error: ' + hits.card);
    await page.screenshot({ path: output + '/artwork-grid-bottom.png' });
    checks.workingArtEverywhere = true;

    // 2. The first link is 404, the second works: every tile shows the second one.
    mode.art = '404';
    await load('card_type=hero_skin&view=grid&per_page=50');
    await scrollThrough();
    await page.waitForTimeout(1500);
    await page.screenshot({ path: output + '/artwork-404-then-200.png' });
    await allReady().catch(async () => {
      throw Error('404 then 200: not every tile shows a picture (' + (await describe()) + ')');
    });
    ensure((await page.locator('.art-empty').count()) === 0, '404 then 200: «Нет изображения» is shown');
    checks.secondLinkUsed = true;

    // 3. Every link is 404: «Нет изображения» on every tile, nothing is left loading.
    mode.card = '404';
    await load('card_type=hero_skin&view=grid&per_page=50');
    await scrollThrough();
    await waitFor(
      n => document.querySelectorAll('.card-tile .artwork[data-state="missing"]').length === n,
      total,
      'all 404: not every tile says «Нет изображения»',
    );
    ensure((await count('loading')) === 0, 'all 404: a tile is left loading');
    ensure(
      (await page.locator('.card-tile .art-empty', { hasText: 'Нет изображения' }).count()) === total,
      'all 404: caption missing',
    );
    checks.allBrokenShowCaption = true;

    // 4. A slow picture (cold S3): a shimmer first, then the picture, never «Нет изображения».
    mode.art = 'ok';
    mode.card = 'ok';
    mode.artDelay = 3000;
    await load('card_type=hero_skin&view=grid&per_page=50');
    await page.waitForTimeout(1200);
    ensure((await page.locator('.art-empty').count()) === 0, 'slow: «Нет изображения» during loading');
    ensure((await count('loading')) > 0, 'slow: no shimmer while the picture is on its way');
    await scrollThrough();
    await allReady().catch(async () => {
      throw Error('slow: pictures did not appear (' + (await describe()) + ')');
    });
    ensure((await page.locator('.art-empty').count()) === 0, 'slow: «Нет изображения» after loading');
    mode.artDelay = 0;
    checks.slowPicture = true;

    // 5. Broken pictures on one page do not leave «Нет изображения» on the next page.
    mode.art = '404';
    mode.card = '404';
    await load('card_type=hero_skin&view=grid&per_page=15');
    await waitFor(
      () => document.querySelectorAll('.card-tile .artwork[data-state="missing"]').length > 0,
      null,
      'next page: the broken state never appeared',
    );
    mode.art = 'ok';
    mode.card = 'ok';
    await page.getByRole('button', { name: 'Следующая страница' }).click();
    await settled();
    await scrollThrough();
    await allReady().catch(async () => {
      throw Error('next page: pictures did not appear (' + (await describe()) + ')');
    });
    ensure((await page.locator('.art-empty').count()) === 0, 'next page: stale «Нет изображения»');
    checks.pageChangeClean = true;

    // 6. A card shows its art and never falls back to the finished card, in any view or in the window.
    for (const art of ['ok', '404']) {
      mode.art = art;
      hits.art = 0;
      hits.card = 0;
      for (const view of ['grid', 'list', 'tiles']) {
        await load('view=' + view);
        await page.waitForTimeout(500);
      }
      await load('view=grid&card=BG_FIXTURE_1');
      await page.locator('.inspector-art').waitFor();
      await page.waitForTimeout(500);
      ensure(hits.art > 0, 'cards: the art was not requested');
      ensure(hits.card === 0, 'cards: a finished card was requested, art ' + art + ': ' + hits.card);
      if (art === 'ok') await page.screenshot({ path: output + '/card-art-only.png' });
    }
    checks.cardsShowArtOnly = true;

    ensure(pageErrors.length === 0, 'uncaught errors: ' + pageErrors.join('; '));
    checks.noErrors = true;
    await page.evaluate(value => {
      window.artworkQaResults = value;
    }, checks);
    return checks;
  } catch (error) {
    // Names the last passed check: a failure inside a run-code script has no stack of its own.
    throw Error('after ' + (Object.keys(checks).pop() || 'start') + ': ' + error.message);
  }
}

// Optional local browser gate; blocks every remote request.
if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-artwork-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = 'artwork-' + process.pid;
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
    console.log(command('eval', '() => window.artworkQaResults'));
  } finally {
    command('close');
  }
}
