import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
const output = process.env.PANEL_QA_OUTPUT || '/tmp/koloda-next-browser-qa';
await fs.mkdir(output, { recursive: true });
const targets = await (await fetch('http://127.0.0.1:18766/json/list')).json();
const ws = new WebSocket(targets.find(t => t.type === 'page').webSocketDebuggerUrl);
await new Promise(resolve => ws.addEventListener('open', resolve, { once: true }));
let id = 0;
const pending = new Map();
const errors = [];
ws.addEventListener('message', event => {
  const message = JSON.parse(event.data);
  if (message.id) {
    const callbacks = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) callbacks.reject(new Error(message.error.message));
    else callbacks.resolve(message.result);
  } else if (message.method === 'Runtime.exceptionThrown') errors.push(message.params.exceptionDetails.text);
  else if (message.method === 'Runtime.consoleAPICalled' && message.params.type === 'error')
    errors.push(message.params.args.map(a => a.value || a.description).join(' '));
});
function call(method, params = {}) {
  return new Promise((resolve, reject) => {
    const next = ++id;
    pending.set(next, { resolve, reject });
    ws.send(JSON.stringify({ id: next, method, params }));
  });
}
async function evaluate(expression) {
  const result = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
  return result.result.value;
}
async function waitFor(expression) {
  for (let i = 0; i < 60; i++) {
    if (await evaluate(expression)) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('State timeout: ' + expression);
}
async function viewport(width, height) {
  await call('Emulation.setDeviceMetricsOverride', {
    width,
    height,
    deviceScaleFactor: 1,
    mobile: width < 680,
  });
}
async function navigate(url, ready) {
  await call('Page.navigate', { url });
  await waitFor('document.readyState === "complete"');
  if (ready) await waitFor(ready);
  await evaluate('document.fonts.ready.then(() => true)');
  await new Promise(resolve => setTimeout(resolve, 200));
}
async function screenshot(name) {
  const result = await call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  await fs.writeFile(output + '/' + name, Buffer.from(result.data, 'base64'));
}
async function click(selector) {
  const rect = await evaluate(
    `(() => { const e = document.querySelector(${JSON.stringify(selector)}); e.scrollIntoView({block:'center'}); const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()`,
  );
  await call('Input.dispatchMouseEvent', { type: 'mousePressed', button: 'left', clickCount: 1, ...rect });
  await call('Input.dispatchMouseEvent', { type: 'mouseReleased', button: 'left', clickCount: 1, ...rect });
  await new Promise(resolve => setTimeout(resolve, 150));
  await waitFor('!document.querySelector("dialog[data-closing]")');
}

await call('Page.enable');
await call('Runtime.enable');
await call('Network.enable');
await call('Network.setBlockedURLs', { urls: ['https://*'] });
await call('Network.setCookie', {
  name: 'koloda_admin',
  value: 'fixture-session',
  url: 'http://127.0.0.1:4180',
  httpOnly: true,
});
const root = 'http://127.0.0.1:4180/';
// The bare `/` is the overview; the card catalogue is `/?action=list`.
const catalog = root + '?action=list';
const checks = {};
await viewport(1487, 1058);
// Cards open 15 to a page (three full rows of five), the table 25 rows; the fixture has 24 cards.
await navigate(catalog, 'document.querySelectorAll(".card-tile").length===15');
await screenshot('catalog-desktop.png');
checks.catalog = await evaluate(
  '({cards:document.querySelectorAll(".card-tile").length,overflow:document.documentElement.scrollWidth>innerWidth,columns:getComputedStyle(document.querySelector(".card-grid")).gridTemplateColumns.split(" ").length})',
);
await click('.card-tile');
await waitFor('!!document.querySelector("dialog[open]")');
checks.details = await evaluate(
  '({name:document.querySelector("dialog h2").textContent,focus:document.activeElement.getAttribute("aria-label")})',
);
checks.cardUrl = await evaluate('new URLSearchParams(location.search).get("card")');
assert.equal(checks.cardUrl, 'BG_FIXTURE_1');
await click('#detail-tab-json');
checks.api = await evaluate('[...document.querySelectorAll(".api-links a")].map(a=>a.getAttribute("href"))');
assert.equal(
  await evaluate('document.querySelector("#detail-tab-json").getAttribute("aria-selected")'),
  'true',
);
assert.ok(checks.api.includes('/api/v1/cards/BG_FIXTURE_1_G'));
assert.ok(checks.api.includes('/api/v1/cards/by-dbf/79000'));
await click('.inspector-mode [role="tab"]:nth-child(2)');
await waitFor('document.querySelectorAll(".history-feed .history-changes li").length===3');
await click('.history-compare-toggle');
await waitFor('document.querySelector(".history-timeline")?.children.length===2');
assert.equal(await evaluate('document.querySelectorAll(".history-diff tbody tr").length'), 3);
await evaluate(
  `(() => {const select=document.querySelector('.history-source select'); select.value='BG_FIXTURE_1_G'; select.dispatchEvent(new Event('change',{bubbles:true}));})()`,
);
await waitFor('document.querySelector(".history-timeline pre")?.textContent.includes("BG_FIXTURE_1_G")');
await evaluate('document.querySelector(".history-diff").scrollIntoView({block:"center"})');
await screenshot('card-history-desktop.png');
await viewport(390, 844);
assert.equal(await evaluate('document.documentElement.scrollWidth>innerWidth'), false);
await screenshot('card-history-mobile.png');
await viewport(1440, 1000);
await click('.inspector-mode [role="tab"]:first-child');
// Flipping cards keeps one dialog open (no close/reopen flash) and keeps focus on the control.
await evaluate('document.querySelector("dialog[open]").dataset.qa = "inspector"');
await click('.inspector-nav button[aria-label="Следующая запись"]');
await waitFor('new URLSearchParams(location.search).get("card")==="BG_FIXTURE_2"');
await call('Input.dispatchKeyEvent', {
  type: 'keyDown',
  key: 'ArrowRight',
  code: 'ArrowRight',
  windowsVirtualKeyCode: 39,
});
await call('Input.dispatchKeyEvent', {
  type: 'keyUp',
  key: 'ArrowRight',
  code: 'ArrowRight',
  windowsVirtualKeyCode: 39,
});
await waitFor('new URLSearchParams(location.search).get("card")==="BG_FIXTURE_3"');
// The address changes before the footer re-renders: wait for what the user reads, not for the URL alone.
await waitFor('document.querySelector(".inspector-nav span")?.textContent==="3 из 15"');
checks.flip = await evaluate(
  '({same:document.querySelector("dialog[open]").dataset.qa==="inspector",position:document.querySelector(".inspector-nav span").textContent,focus:document.activeElement.getAttribute("aria-label")})',
);
assert.deepEqual(checks.flip, { same: true, position: '3 из 15', focus: 'Следующая запись' });
async function pressEscape() {
  await call('Input.dispatchKeyEvent', {
    type: 'keyDown',
    key: 'Escape',
    code: 'Escape',
    windowsVirtualKeyCode: 27,
    nativeVirtualKeyCode: 27,
  });
  await call('Input.dispatchKeyEvent', {
    type: 'keyUp',
    key: 'Escape',
    code: 'Escape',
    windowsVirtualKeyCode: 27,
    nativeVirtualKeyCode: 27,
  });
  await waitFor('!document.querySelector("dialog[data-closing]")');
}
await pressEscape();
await waitFor('!new URLSearchParams(location.search).has("card")');
checks.focusRestored = await evaluate('document.activeElement.classList.contains("card-tile")');
// A shared ?card= link opens the record even when it is not on the current page.
await navigate(root + '?card=BG_FIXTURE_20', '!!document.querySelector("dialog[open] .inspector")');
checks.deepLink = await evaluate('document.querySelector("dialog h2").textContent.length>0');
await pressEscape();
await waitFor('!document.querySelector("dialog[open]") && !new URLSearchParams(location.search).has("card")');
await navigate(catalog, 'document.querySelectorAll(".card-tile").length===15');
await call('Input.dispatchKeyEvent', {
  type: 'keyDown',
  key: '/',
  code: 'Slash',
  windowsVirtualKeyCode: 191,
});
await call('Input.dispatchKeyEvent', { type: 'keyUp', key: '/', code: 'Slash', windowsVirtualKeyCode: 191 });
checks.searchShortcut = await evaluate('document.activeElement.name==="q"');
assert.equal(checks.searchShortcut, true);
await call('Input.dispatchKeyEvent', {
  type: 'keyDown',
  key: 'k',
  code: 'KeyK',
  modifiers: 2,
  windowsVirtualKeyCode: 75,
});
await call('Input.dispatchKeyEvent', {
  type: 'keyUp',
  key: 'k',
  code: 'KeyK',
  modifiers: 2,
  windowsVirtualKeyCode: 75,
});
await waitFor(
  '!!document.querySelector("dialog[open] .palette") && document.activeElement.getAttribute("role")==="combobox"',
);
checks.quickNavigation = true;
// Ctrl+K also searches cards of the current category; Enter opens the highlighted one.
await call('Input.insertText', { text: 'рыбн' });
await waitFor('document.querySelectorAll("dialog[open] .palette-option .palette-thumb").length===3');
checks.paletteCards = await evaluate(
  '({active:document.querySelector("dialog[open] [role=combobox]").getAttribute("aria-activedescendant")===document.querySelector(".palette-option[aria-selected=true]").id,first:document.querySelector(".palette-option[aria-selected=true] strong").textContent})',
);
assert.deepEqual(checks.paletteCards, { active: true, first: 'Рыбный следопыт' });
await call('Input.dispatchKeyEvent', {
  type: 'keyDown',
  key: 'ArrowDown',
  code: 'ArrowDown',
  windowsVirtualKeyCode: 40,
});
await call('Input.dispatchKeyEvent', {
  type: 'keyUp',
  key: 'ArrowDown',
  code: 'ArrowDown',
  windowsVirtualKeyCode: 40,
});
await call('Input.dispatchKeyEvent', {
  type: 'keyDown',
  key: 'Enter',
  code: 'Enter',
  windowsVirtualKeyCode: 13,
  text: '\r',
});
await call('Input.dispatchKeyEvent', {
  type: 'keyUp',
  key: 'Enter',
  code: 'Enter',
  windowsVirtualKeyCode: 13,
});
await waitFor(
  'new URLSearchParams(location.search).get("card")==="BG_FIXTURE_12" && !!document.querySelector("dialog[open] .inspector")',
);
checks.paletteOpensCard = true;
await pressEscape();
await waitFor('!document.querySelector("dialog[open]")');
await navigate(catalog, 'document.querySelectorAll(".card-tile").length===15');
await click('.pagination [aria-label="Страница 2"]');
await waitFor(
  'location.search.includes("page=2") && document.querySelector(".card-copy code").textContent==="BG_FIXTURE_16"',
);
checks.pagination = true;
await navigate(catalog);
await click('.search input');
await call('Input.insertText', { text: 'BG_FIXTURE_24' });
await waitFor('document.querySelectorAll(".card-tile").length===1');
checks.search = true;
await navigate(root + '?q=NOT_FOUND');
checks.empty = await evaluate('!!document.querySelector(".empty")&&!document.querySelector(".card-tile")');
await navigate(catalog);
await click('.view-switch [role="radio"]:nth-child(3)');
await waitFor('document.querySelectorAll("tbody tr").length===24');
checks.list = await evaluate('document.querySelectorAll("tbody tr").length===24');
checks.tableColumns = await evaluate(
  '[...document.querySelectorAll(".catalog-table thead th")].map(th=>th.textContent).join("|")',
);
assert.equal(checks.tableColumns, 'Запись|ID карты|Тип|Уровень|Атака|Здоровье|Пул|Режим|Золотая|Обновлено');
// A click anywhere on a row opens the inspector and marks the row.
await click('.catalog-table tbody tr:nth-child(2) td.num');
await waitFor('new URLSearchParams(location.search).get("card")==="BG_FIXTURE_2"');
checks.rowSelected = await evaluate(
  '!!document.querySelector(".catalog-table tbody tr:nth-child(2)[data-selected]")',
);
assert.equal(checks.rowSelected, true);
await pressEscape();
await waitFor('!new URLSearchParams(location.search).has("card")');
await viewport(390, 844);
await navigate(catalog);
checks.tableMobileOverflow = await evaluate('document.documentElement.scrollWidth>innerWidth');
assert.equal(checks.tableMobileOverflow, false);
await viewport(1487, 1058);
await navigate(catalog);
checks.savedView = await evaluate('document.querySelectorAll("tbody tr").length===24');
await click('.view-switch [role="radio"]:nth-child(2)');
await waitFor('document.querySelectorAll(".card-tile").length===15');
await viewport(390, 844);
await navigate(catalog);
await screenshot('catalog-mobile.png');
checks.mobile = await evaluate(
  '({overflow:document.documentElement.scrollWidth>innerWidth,columns:getComputedStyle(document.querySelector(".card-grid")).gridTemplateColumns.split(" ").length})',
);
await click('.card-tile');
await screenshot('detail-mobile.png');
checks.mobileDialog = await evaluate(
  'document.querySelector("dialog").scrollWidth<=document.querySelector("dialog").clientWidth',
);
await pressEscape();
await viewport(1487, 1058);
await navigate(root + '?action=analytics&stats=meta', '!!document.querySelector(".data-table tbody tr")');
await screenshot('analytics-desktop.png');
// Row details are a right-hand drawer (role=dialog, not <dialog>): row click, keyboard, Escape, the × button, focus back.
const drawerOpen = '!!document.querySelector(".ui-drawer[data-state=open]")';
const drawerGone = '!document.querySelector(".ui-drawer")';
const settle = () => new Promise(resolve => setTimeout(resolve, 450));
async function pressKey(key, code, vk) {
  for (const type of ['keyDown', 'keyUp'])
    await call('Input.dispatchKeyEvent', {
      type,
      ...(type === 'keyDown' && key === 'Enter' ? { text: '\r' } : {}),
      key,
      code,
      windowsVirtualKeyCode: vk,
      nativeVirtualKeyCode: vk,
    });
  await new Promise(resolve => setTimeout(resolve, 150));
}
checks.noDetailsColumn = await evaluate(
  '![...document.querySelectorAll(".data-table thead th")].some(th=>th.textContent.trim()==="Детали")&&document.querySelectorAll(".data-table tbody .row-open").length>0',
);
assert.equal(checks.noDetailsColumn, true);
checks.stickyFirstColumn = await evaluate(
  'getComputedStyle(document.querySelector(".data-table tbody tr td:first-child")).position==="sticky"',
);
assert.equal(checks.stickyFirstColumn, true);
await click('.data-table tbody tr:first-child td:last-child');
await waitFor(drawerOpen);
await settle();
checks.drawer = await evaluate(
  '(() => { const d=document.querySelector(".ui-drawer"); const r=d.getBoundingClientRect(); return {role:d.getAttribute("role"),named:!!d.getAttribute("aria-labelledby"),right:Math.abs(r.right-d.parentElement.getBoundingClientRect().right)<=1,facts:d.querySelectorAll(".facts dt").length>0,inside:d.contains(document.activeElement)}; })()',
);
assert.deepEqual(checks.drawer, { role: 'dialog', named: true, right: true, facts: true, inside: true });
await screenshot('analytics-drawer-desktop.png');
await pressEscape();
await waitFor(drawerGone);
checks.drawerEscFocus = await evaluate('document.activeElement.classList.contains("row-open")');
assert.equal(checks.drawerEscFocus, true);
await pressKey('Enter', 'Enter', 13);
await waitFor(drawerOpen);
await click('.ui-drawer__close');
await waitFor(drawerGone);
checks.drawerCloseFocus = await evaluate('document.activeElement.classList.contains("row-open")');
assert.equal(checks.drawerCloseFocus, true);
await viewport(390, 844);
await navigate(root + '?action=analytics&stats=meta', '!!document.querySelector(".data-table tbody tr")');
await click('.data-table tbody tr:first-child .row-open');
await waitFor(drawerOpen);
await settle();
checks.drawerMobile = await evaluate(
  '(() => { const r=document.querySelector(".ui-drawer").getBoundingClientRect(); return {full:Math.abs(r.width-innerWidth)<=1,overflow:document.documentElement.scrollWidth>innerWidth}; })()',
);
assert.deepEqual(checks.drawerMobile, { full: true, overflow: false });
await screenshot('analytics-drawer-mobile.png');
await pressEscape();
await waitFor(drawerGone);
await viewport(1487, 1058);
await navigate(root + '?action=parsers', 'document.querySelectorAll(".sources-table tbody tr").length===3');
await screenshot('parsers-desktop.png');
// Source details use the same drawer as statistics rows, not a modal <dialog>.
const sourceDetails = '.sources-table tbody tr:first-child .row-actions .link-button';
await click(sourceDetails);
await waitFor(drawerOpen);
await settle();
checks.sourceDrawer = await evaluate(
  '(() => { const d=document.querySelector(".ui-drawer"); return {role:d.getAttribute("role"),modal:!!document.querySelector("dialog[open]"),facts:d.querySelectorAll(".facts dt").length>0,inside:d.contains(document.activeElement)}; })()',
);
assert.deepEqual(checks.sourceDrawer, { role: 'dialog', modal: false, facts: true, inside: true });
await screenshot('parsers-drawer-desktop.png');
await pressEscape();
await waitFor(drawerGone);
checks.sourceDrawerEscFocus = await evaluate(
  `document.activeElement===document.querySelector(${JSON.stringify(sourceDetails)})`,
);
assert.equal(checks.sourceDrawerEscFocus, true);
await click(sourceDetails);
await waitFor(drawerOpen);
await click('.ui-drawer__close');
await waitFor(drawerGone);
checks.sourceDrawerCloseFocus = await evaluate(
  `document.activeElement===document.querySelector(${JSON.stringify(sourceDetails)})`,
);
assert.equal(checks.sourceDrawerCloseFocus, true);
await click('tbody tr:first-child .row-actions button:last-child');
checks.runConfirm = await evaluate('!!document.querySelector("dialog[open]")');
await click('dialog .form-actions button:last-child');
await waitFor('!document.querySelector("dialog[open]")');
await click('.section-tabs [role="tab"]:nth-child(2)');
await click('.form-actions button:nth-child(2)');
await click('dialog .form-actions button:last-child');
await waitFor('!document.querySelector("dialog[open]")');
checks.sectionRevision = true;
await navigate(root + '?action=api_tokens', '!!document.querySelector(".token-layout")');
await screenshot('tokens-desktop.png');
await click('input[name=name]');
await call('Input.insertText', { text: 'Fixture rejected' });
await click('.panel-card button[type=submit]');
await waitFor('!!document.querySelector(".notice.bad")');
await evaluate('document.querySelector("input[name=name]").value=""');
checks.failedIssueRecovery = true;
await click('input[name=name]');
await call('Input.insertText', { text: 'Fixture client' });
await click('.panel-card button[type=submit]');
await waitFor('!!document.querySelector(".secret-card")');
checks.issue = true;
await click('.panel-card button[type=submit]');
await waitFor('document.querySelectorAll("tbody tr").length===4');
checks.freshNonce = true;
await click('tbody tr:first-child .link-button');
await click('dialog .form-actions button:last-child');
await waitFor('!document.querySelector("dialog[open]")');
checks.revoke = true;
await navigate(root + '?action=edit&id=1', '!!document.querySelector(".editor-form")');
await screenshot('editor-desktop.png');
await click('.editor-form button[type=submit]');
// Back in the catalogue (`/?action=list`); a saved hs_catalog_view cookie may add ?view=….
await waitFor('location.pathname==="/" && new URLSearchParams(location.search).get("action")==="list"');
checks.save = true;
await navigate(root + '?action=wiki_terms');
checks.terms = await evaluate('!!document.querySelector("input[name*=terms]")');
for (const action of ['analytics', 'parsers', 'api_tokens']) {
  await viewport(390, 844);
  await navigate(root + '?action=' + action);
  checks[action + 'MobileOverflow'] = await evaluate('document.documentElement.scrollWidth>innerWidth');
  await screenshot(action + '-mobile.png');
}
// A failing statistics module keeps its page: message in an alert, heading, refresh and menu still work.
const analyticsRequests = [];
ws.addEventListener('message', event => {
  const message = JSON.parse(event.data);
  if (message.method === 'Network.requestWillBeSent') analyticsRequests.push(message.params.request.url);
});
const clickText = async (selector, label) => {
  const point = await evaluate(
    `(() => { const e = [...document.querySelectorAll(${JSON.stringify(selector)})].find(b => b.textContent.includes(${JSON.stringify(label)})); e.scrollIntoView({block:'center'}); const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()`,
  );
  await call('Input.dispatchMouseEvent', { type: 'mousePressed', button: 'left', clickCount: 1, ...point });
  await call('Input.dispatchMouseEvent', { type: 'mouseReleased', button: 'left', clickCount: 1, ...point });
};
await viewport(1440, 900);
await navigate(root + '?action=analytics&stats=arena&fixture_fail=1', '!!document.querySelector("h1")');
checks.moduleError = await evaluate(
  `({ alert: document.querySelector('[role=alert]')?.textContent, heading: document.querySelector('h1')?.textContent, crash: document.body.textContent.includes('Сервер данных панели не ответил') })`,
);
await screenshot('analytics-module-error.png');
analyticsRequests.length = 0;
await clickText('button', 'Обновить');
await waitFor('!document.querySelector("section[aria-busy=true]")');
for (let i = 0; i < 40 && !analyticsRequests.some(u => u.includes('stats=arena')); i++)
  await new Promise(resolve => setTimeout(resolve, 100));
checks.refreshRequested = analyticsRequests.some(u => u.includes('stats=arena') && u.includes('_rsc'));
await clickText('.panel-sidebar a', 'Патчи');
await waitFor('document.querySelector("h1")?.textContent === "Патчи игры"');
checks.menuAfterError = await evaluate(
  `({ heading: document.querySelector('h1').textContent, alert: !!document.querySelector('[role=alert]') })`,
);
checks.errors = errors;
assert.deepEqual(checks.catalog, { cards: 15, overflow: false, columns: 5 });
assert.equal(checks.details.focus, 'Закрыть');
assert.equal(checks.focusRestored, true);
assert.equal(checks.deepLink, true);
assert.equal(checks.pagination, true);
assert.equal(checks.search, true);
assert.equal(checks.empty, true);
assert.equal(checks.list, true);
assert.equal(checks.savedView, true);
assert.deepEqual(checks.mobile, { overflow: false, columns: 2 });
assert.equal(checks.mobileDialog, true);
assert.equal(checks.runConfirm, true);
assert.equal(checks.sectionRevision, true);
assert.equal(checks.issue, true);
assert.equal(checks.freshNonce, true);
assert.equal(checks.revoke, true);
assert.equal(checks.save, true);
assert.equal(checks.terms, true);
assert.deepEqual(checks.moduleError, {
  alert: 'Не удалось загрузить: сервис статистики недоступен (код 502)',
  heading: 'Арена',
  crash: false,
});
assert.equal(checks.refreshRequested, true);
assert.deepEqual(checks.menuAfterError, { heading: 'Патчи игры', alert: false });
for (const a of ['analytics', 'parsers', 'api_tokens']) assert.equal(checks[a + 'MobileOverflow'], false);
assert.deepEqual(errors, []);
await fs.writeFile(output + '/checks.json', JSON.stringify(checks, null, 2));
console.log(JSON.stringify(checks, null, 2));
ws.close();
