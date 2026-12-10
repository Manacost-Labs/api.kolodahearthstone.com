// Browser scenario for the time display (E26 S0, rule R1): the age first, the viewer's local clock second, UTC only
// in the tooltip. Needs the fixture server (with tests/sources-fixture-proxy.mjs in front for «Источники») and a running
// panel (see README): PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/time-browser.mjs
// The playwright-cli `run-code` sandbox has no URL, URLSearchParams, Buffer or setTimeout: this function uses
// only `page` methods, plain string parsing and JSON.
export default async function verify(page, root, output) {
  const checks = {};
  const contexts = [];
  try {
    const ensure = (condition, message) => {
      if (!condition) throw Error(message);
    };
    const browser = page.context().browser();
    const paths = [
      '/',
      '/?action=sources',
      '/?action=sources&tab=runs',
      '/?action=analytics&stats=decks',
      '/?action=analytics&stats=archetypes',
      '/?action=analytics&stats=patches',
      '/?action=list&view=list',
    ];
    // The fixtures have no date column for these (the live «Срез» and «Обновлено» do): they are checked when present.
    const optional = ['/?action=sources', '/?action=analytics&stats=archetypes', '/?action=list&view=list'];
    const zones = [
      { id: 'Asia/Vladivostok', offset: 10 },
      { id: 'Europe/Moscow', offset: 3 },
    ];
    const pad = number => String(number).padStart(2, '0');
    for (const zone of zones) {
      for (const width of [1440, 390]) {
        const context = await browser.newContext({
          timezoneId: zone.id,
          locale: 'ru-RU',
          viewport: { width, height: 900 },
        });
        contexts.push(context);
        await context.addCookies([{ name: 'koloda_admin', value: 'fixture-session', url: root }]);
        const tab = await context.newPage();
        await tab.route('https://**', route => route.abort());
        const problems = [];
        tab.on('console', message => {
          if (message.type() === 'error') problems.push(message.text());
        });
        tab.on('pageerror', error => problems.push(error.message));
        // The clock is real: a fixed browser clock would differ from the server's and cause mismatches nobody has in life.
        for (const path of paths) {
          problems.length = 0;
          await tab.goto(root + path);
          await tab.getByRole('main').waitFor();
          await tab
            .locator('time[datetime] .local-time-age')
            .first()
            .waitFor({ timeout: optional.includes(path) ? 3000 : 10000 })
            .catch(error => {
              // The list tab prints its times as plain text (slices S3/S8b move them to Time); only hydration is checked there.
              if (!optional.includes(path)) throw error;
            });
          const times = await tab.locator('time[datetime]:has(.local-time-age)').evaluateAll(nodes =>
            nodes.map(node => ({
              iso: node.getAttribute('datetime'),
              title: node.getAttribute('title') || '',
              overdue: node.classList.contains('schedule-overdue'),
              inCell: Boolean(node.closest('td')),
              day: (() => {
                const day = node.querySelector('.local-time-day');
                if (!day) return null;
                const style = getComputedStyle(day);
                return { text: day.textContent.trim(), display: style.display, white: style.whiteSpace };
              })(),
              fullClipped: (() => {
                const full = node.querySelector('.local-time-full');
                if (!full) return null;
                const box = full.getBoundingClientRect();
                return { width: box.width, text: full.textContent.trim() };
              })(),
              ageLines: (() => {
                const age = node.querySelector('.local-time-age');
                return age
                  ? Math.round(
                      age.getBoundingClientRect().height / parseFloat(getComputedStyle(age).lineHeight),
                    )
                  : 0;
              })(),
              tip: node.querySelector('.local-time')?.getAttribute('title') || '',
              text: node.innerText.replace(/\s+/g, ' ').trim(),
              lines: Math.round(
                node.getBoundingClientRect().height / parseFloat(getComputedStyle(node).lineHeight || '16'),
              ),
              visible: node.getClientRects().length > 0,
            })),
          );
          const shown = times.filter(item => item.visible);
          ensure(
            shown.length > 0 || optional.includes(path),
            zone.id + ' ' + width + ' ' + path + ': no times',
          );
          for (const item of shown) {
            const label = zone.id + ' ' + width + ' ' + path + ' «' + item.text + '»';
            ensure(!/UTC|мск/i.test(item.text), 'Visible text names a zone: ' + label);
            ensure(/UTC$/.test(item.title), 'Tooltip lacks UTC: ' + label);
            if (width === 390)
              ensure(item.lines <= 2, 'More than two lines at 390: ' + label + ' ' + item.lines);
            if (item.overdue) continue; // an overdue plan shows only its warning; the moment is in the tooltip
            ensure(
              / UTC$/.test(item.tip) && /\d{2}:\d{2}/.test(item.tip),
              'Tooltip lacks local time and UTC: ' + label,
            );
            if (item.inCell && width <= 640) {
              // A phone's table cell: line 1 the age on one line, line 2 the date only, the hours stay for readers.
              ensure(item.day && item.day.display === 'block', 'Date line is not shown: ' + label);
              ensure(item.day.white === 'nowrap', 'Date line may wrap: ' + label);
              ensure(
                /^\d{2} [^\d\s,:]+\.?( \d{4}( г\.)?)?$/.test(item.day.text),
                'Date line is not a date: ' + label + ' «' + item.day.text + '»',
              );
              ensure(item.ageLines <= 1, 'The age wraps: ' + label);
              ensure(item.fullClipped && item.fullClipped.width <= 1, 'Full time is not clipped: ' + label);
              ensure(
                /\d{2}:\d{2}/.test(item.fullClipped.text) ||
                  item.text.includes('вчера') ||
                  item.text.includes('завтра'),
                'Full time lost: ' + label,
              );
              continue;
            }
            ensure(/\d{2}:\d{2}/.test(item.text), 'No local clock: ' + label);
            const moment = new Date(item.iso);
            const local = new Date(moment.getTime() + zone.offset * 3600000);
            const clock = pad(local.getUTCHours()) + ':' + pad(local.getUTCMinutes());
            ensure(item.text.includes(clock), 'Clock is not ' + clock + ' (' + zone.id + '): ' + label);
            ensure(
              /только что|мин назад|ч назад|вчера|дн\. назад|мес\. назад|г\. назад|через|просрочен|сейчас/.test(
                item.text,
              ),
              'No age: ' + label,
            );
          }
          const overflow = await tab.evaluate(
            () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
          );
          ensure(overflow <= 0, 'Horizontal scroll ' + overflow + ' at ' + width + ' ' + path);
          const hydration = problems.filter(text =>
            /Hydration|did not match|hydrat|React error #(418|422|423|425)/i.test(text),
          );
          ensure(hydration.length === 0, 'Hydration errors on ' + path + ': ' + hydration.join(' | '));
          if (zone.id === 'Asia/Vladivostok' && output) {
            const name =
              path === '/'
                ? 'home'
                : path.replace(/^.*?(stats=|tab=|view=)/, '').replace(/\W+/g, '-') || 'sources';
            await tab.screenshot({ path: output + '/time-' + name + '-' + width + '.png', fullPage: false });
          }
          checks[zone.id + ' ' + width + ' ' + path] =
            shown.length + ' times' + (shown[0] ? ', e.g. ' + shown[0].text : '');
        }

        const errors = problems.filter(text => !/Failed to load resource|ERR_FAILED|net::/.test(text));
        ensure(errors.length === 0, 'Console errors: ' + errors.join(' | '));
        await context.close();
      }
    }
    return { ok: true, checks };
  } catch (error) {
    return { ok: false, error: String(error?.message), checks };
  } finally {
    for (const context of contexts) await context.close().catch(() => {});
  }
}

if (process.argv[1] === new URL(import.meta.url).pathname) {
  const { spawnSync } = await import('node:child_process');
  const { mkdir } = await import('node:fs/promises');
  const origin = process.env.PANEL_TEST_ORIGIN || 'http://127.0.0.1:4180';
  if (!['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
    throw Error('Browser QA requires a local fixture origin.');
  const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-time-browser';
  await mkdir(output, { recursive: true });
  const cli = process.env.PLAYWRIGHT_CLI || 'playwright-cli';
  const session = process.env.PLAYWRIGHT_SESSION || 'time-browser';
  const command = (...args) => {
    const result = spawnSync(cli, ['-s=' + session, ...args], { encoding: 'utf8' });
    if (result.status !== 0) throw Error(result.stdout + '\n' + result.stderr);
    return result.stdout;
  };
  try {
    command('open', 'about:blank');
    const code = `async page => JSON.stringify(await (${verify.toString()})(page,${JSON.stringify(origin)},${JSON.stringify(output)}))`;
    const out = command('run-code', code);
    console.log(out);
    if (!/\\?"ok\\?":\s*true/.test(out)) process.exitCode = 1;
  } finally {
    command('close');
  }
}
