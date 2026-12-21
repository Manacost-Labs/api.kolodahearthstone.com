// Local integration fixture only. Never part of the production service.
import http from 'node:http';
import { execFile } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { promisify } from 'node:util';
import { moduleAnswer } from './fixtures/analytics-data.mjs';
const run = promisify(execFile);
// A captured `parsing_reliability` answer: shares arrive as `98,19%` strings, as the backend writes them.
const reliability = JSON.parse(
  readFileSync(new URL('./fixtures/parsing-reliability.json', import.meta.url), 'utf8'),
);
// Mirror of analytics_module_registry() as the PHP adapter exposes it; panel/tests/analytics_registry_snapshot_test.php keeps it current.
const registry = JSON.parse(
  readFileSync(new URL('./fixtures/analytics-registry.json', import.meta.url), 'utf8'),
);
// PANEL_FIXTURE_ANALYTICS=live: GET-only, real data from the internal API through the PHP CLI (127.0.0.1:18081)
// and the public card-history endpoint. Needs php on PATH; never writes anywhere.
const live = process.env.PANEL_FIXTURE_ANALYTICS === 'live';
const phpCli = new URL('../../panel/tests/analytics_cli.php', import.meta.url).pathname;
const publicApi = 'https://api.kolodahearthstone.com';
async function liveAnalytics(module, search) {
  search.delete('module');
  try {
    const { stdout } = await run('php', [phpCli, '--module', module, '--query', search.toString()], {
      maxBuffer: 32 * 1024 * 1024,
      timeout: 60_000,
    });
    return [JSON.parse(stdout), 200];
  } catch (error) {
    try {
      const body = JSON.parse(String(error.stdout));
      return [{ ok: false, message: body.message }, body.status || 502];
    } catch {
      return [{ ok: false, message: 'Не удалось загрузить статистику.' }, 502];
    }
  }
}
async function liveCardHistory(entity, cardId, page) {
  const target =
    publicApi +
    '/api/v1/card-history/' +
    encodeURIComponent(entity) +
    '/' +
    encodeURIComponent(cardId) +
    '?page=' +
    encodeURIComponent(page);
  const response = await fetch(target, { method: 'GET', signal: AbortSignal.timeout(20_000) });
  const body = await response.json().catch(() => ({}));
  return response.ok
    ? [{ ok: true, data: body.data }, 200]
    : [{ ok: false, message: 'Некорректный идентификатор истории.' }, response.status];
}
// Same contract as panel/analytics.php: an empty required parameter is a 422, a failing upstream a 502.
function fixtureAnalytics(module, search) {
  const definition = registry.modules[module];
  if (!definition) return [{ ok: false, message: 'Неизвестный раздел статистики.' }, 422];
  for (const [name, rule] of Object.entries(definition.params))
    if (rule.required && !(search.get(name) || '').trim())
      return [{ ok: false, message: 'Укажите название карты.' }, 422];
  if (search.get('fixture_fail') === '1')
    return [
      { ok: false, message: 'Не удалось загрузить статистику.', detail: 'Fixture upstream failure' },
      502,
    ];
  const card = (search.get('card_name') || '').trim();
  const answer = moduleAnswer(module, definition, search);
  const generic = [
    { name: 'fixture ' + module + ' 1', rows: 10 },
    { name: 'fixture ' + module + ' 2', rows: 20 },
  ];
  return [
    {
      ok: true,
      module,
      title: card ? definition.title + ': ' + card : definition.title,
      description: definition.description,
      summary: answer && !answer.legacy ? answer.summary : [{ label: 'Записей', value: 2 }],
      columns: answer?.columns ?? [
        { key: 'name', label: 'Название' },
        { key: 'rows', label: 'Строк' },
      ],
      rows: answer?.rows ?? generic,
      meta: {
        total: answer?.total ?? 2,
        updated_at: answer ? '2026-11-19T11:00:02Z' : '2026-10-02T12:00:00Z',
        cached: false,
        stale: false,
      },
      ...(answer?.options && !answer.legacy ? { options: answer.options } : {}),
      ...(answer?.hints && !answer.legacy ? { option_hints: answer.hints } : {}),
    },
    200,
  ];
}
export const fixtureSession = 'fixture-session';
const user = { id: 42, login: 'UI fixture' };
const categories = {
  minion: 'Существа',
  spell: 'Заклинания',
  hero: 'Герои',
  hero_skin: 'Скины героев',
  pet: 'Питомцы',
  coin: 'Монетки',
  constructed: 'Стандарт / Вольный',
  trinket: 'Аксессуары',
};
const tribes = { murloc: 'Мурлок', beast: 'Зверь', dragon: 'Дракон' };
const rows = Array.from({ length: 24 }, (_, i) => ({
  id: i + 1,
  card_id: 'BG_FIXTURE_' + (i + 1),
  dbf: 69000 + i,
  name: [
    'Мурлок-разведчик',
    'Мурлок-полководец',
    'Болотный разведчик',
    'Рыбный следопыт',
    'Юный мурлок',
    'Приливный страж',
    'Морской охотник',
    'Мурлок-ветеран',
  ][i % 8],
  name_en: 'Fixture card ' + (i + 1),
  card_type: 'minion',
  creature_type: i < 16 ? 'murloc' : 'beast',
  tavern_tier: 1 + (i % 6),
  attack: i % 8,
  health: 2 + (i % 8),
  in_pool: i % 3 ? 1 : 0,
  art_image: 'https://api.kolodahearthstone.com/uploads/art/BG26_146.jpg',
  card_image: 'https://api.kolodahearthstone.com/uploads/cards/BG26_146.png',
  updated_at: '2026-10-02T12:00:00Z',
  notes: 'Тестовая запись для проверки интерфейса.',
  golden_variant: { card_id: 'BG_FIXTURE_' + (i + 1) + '_G', dbf: 79000 + i },
}));
// BE_036 (the Standard / Wild section only): real Russian panel data for the card language tests.
const constructedRows = [
  {
    id: 1001,
    card_id: 'BE_036',
    dbf: 128132,
    name: 'МАТРИАРХ',
    name_ru: 'МАТРИАРХ',
    name_en: 'M.O.T.H.E.R.',
    card_type: 'minion',
    rarity: 'legendary',
    card_set: 'BE',
    class_slug: 'neutral',
    formats: 'standard,wild',
    mechanics_json: '["BATTLECRY"]',
    mana_cost: 8,
    attack: 8,
    health: 8,
    text_ru:
      '[x]<b>Боевой клич</b>: уменьшает стоимость\nкарты в вашей руке на (5). Затем\nэффект применяется к соседним\nкартам, но ослабляется на (1).',
    text_en:
      '[x]<b>Battlecry:</b> Reduce the Cost of\na card in your hand by (5). This\ncontinues to the left and right\nwith (1) less reduction.',
    flavor_ru: 'МАТРИАРХ УЖЕ ЗДЕСЬ!',
    updated_at: '2026-10-02T12:00:00Z',
  },
  // Service tokens a reader must never see: HearthstoneJSON keywords, an uppercase rarity, tags and markers in the text.
  {
    id: 1002,
    card_id: 'CORE_EX1_012',
    dbf: 69655,
    name: 'Маг крови Талнос',
    name_ru: 'Маг крови Талнос',
    name_en: 'Bloodmage Thalnos',
    card_type: 'MINION',
    rarity: 'LEGENDARY',
    card_set: 'CORE',
    class_slug: 'neutral',
    minion_type: 'UNDEAD',
    formats: 'standard,wild',
    mechanics_json: '["DEATHRATTLE","SPELLPOWER","TRIGGER_VISUAL"]',
    mana_cost: 2,
    attack: 1,
    health: 1,
    text_ru: '[x]<b>Урон от заклинаний +1</b>\n<b>Предсмертный хрип:</b> вы берёте карту.',
    text_en: '[x]<b>Spell Damage +1</b>\n<b>Deathrattle:</b> Draw a card.',
    flavor_ru: 'Он отвечает за <i>ежегодный</i> кровавый бал_в Монастыре Алого ордена.',
    flavor_en: "He's in charge of the Annual Scarlet Monastery Blood Drive!",
    artist: 'Alex Horley Orlandelli',
    // A picture of its own, like the 24 Battlegrounds cards: only BE_036 asks the catalogue for a render.
    art_image: 'https://api.kolodahearthstone.com/uploads/art/BG26_146.jpg',
    card_image: 'https://api.kolodahearthstone.com/uploads/cards/BG26_146.png',
    local_image_path: '/var/lib/panel/cards/CORE_EX1_012.png',
    // All versions of the card (E25 S8): golden, signature and diamond renders, their clips and the horizontal art.
    crop_image_url: 'https://api.kolodahearthstone.com/uploads/crop/CORE_EX1_012.jpg',
    image_gold_url: 'https://api.kolodahearthstone.com/uploads/cards/CORE_EX1_012_gold.png',
    image_signature_url: 'https://api.kolodahearthstone.com/uploads/cards/CORE_EX1_012_signature.png',
    image_diamond_url: 'https://api.kolodahearthstone.com/uploads/cards/CORE_EX1_012_diamond.png',
    animated_gold_url: 'https://api.kolodahearthstone.com/uploads/animated/CORE_EX1_012_gold.webm',
    animated_diamond_url: 'https://api.kolodahearthstone.com/uploads/animated/CORE_EX1_012_diamond.webm',
    source_hash: 'f3a9c2d1',
    referenced_tags_json: '["DEATHRATTLE"]',
    updated_at: '2026-10-02T12:00:00Z',
  },
];
// A card with one picture and nothing else: its gallery has no strip of thumbnails. Found only by a search.
const plainRow = {
  id: 1003,
  card_id: 'CORE_PLAIN_001',
  dbf: 1,
  name: 'Простая карта',
  name_ru: 'Простая карта',
  name_en: 'Plain Card',
  card_type: 'spell',
  rarity: 'common',
  card_set: 'CORE',
  class_slug: 'neutral',
  formats: 'standard,wild',
  mana_cost: 1,
  card_image: 'https://api.kolodahearthstone.com/uploads/cards/CORE_PLAIN_001.png',
  updated_at: '2026-10-02T12:00:00Z',
};
// A hero that only the card search knows (section «Герой»): a name that also occurs among the Battlegrounds cards.
const cardSearchHeroes = [
  { card_id: 'TB_FIXTURE_HERO', dbf: 90001, name_ru: 'Мурлок-хранитель', name_en: 'Fixture murloc keeper' },
];
const scopes = {
  'database:read': { label: 'Чтение полной базы', description: 'Collections и records' },
  admin: { label: 'Управление API', description: 'Служебные endpoints' },
  'tokens:manage': { label: 'Управление токенами', description: 'Выпуск и отзыв' },
};
// Mirrors panel/lib/api_tokens.php: monthly usage is nested under `usage`.
const usage = (request_count = 0, error_count = 0) => ({
  month: '2026-10',
  request_count,
  error_count,
  response_bytes: 0,
  last_request_at: request_count ? '2026-10-02T12:00:00Z' : null,
});
let tokens = [
  {
    id: 'FixtureKey01',
    name: 'Тестовый сайт',
    scopes: ['database:read'],
    created_at: '2026-09-01T00:00:00Z',
    expires_at: '2027-01-01T00:00:00Z',
    last_used_at: '2026-10-02T12:00:00Z',
    revoked_at: null,
    rate_limit_per_minute: 600,
    monthly_quota: 1000000,
    usage: usage(1234, 2),
  },
  {
    id: 'FixtureMgr01',
    name: 'Менеджер токенов',
    scopes: ['tokens:manage'],
    created_at: '2026-09-01T00:00:00Z',
    expires_at: '2027-01-01T00:00:00Z',
    last_used_at: null,
    revoked_at: null,
    rate_limit_per_minute: 60,
    monthly_quota: 10000,
    usage: usage(),
  },
];
let nonce = 1;
let catalogErrorTriggered = false;
const requests = [];
// Test hooks: `/test/fail?modules=a,b` makes those analytics modules answer 502 (empty list clears it);
// every analytics request is logged as { view: 'analytics', module, query } in `/test/requests`.
let failingModules = new Set();
// Delay of single analytics modules: `PANEL_FIXTURE_MODULE_DELAY_MS=arena:3000,sources:800` at start, or
// `/test/delay?modules=arena:3000` at run time (empty list clears it). It makes a cold Overview reproducible.
const parseDelays = spec =>
  new Map(
    String(spec || '')
      .split(',')
      .map(item => item.split(':'))
      .filter(([name, ms]) => name.trim() && Number(ms) > 0)
      .map(([name, ms]) => [name.trim(), Number(ms)]),
  );
let moduleDelays = parseDelays(process.env.PANEL_FIXTURE_MODULE_DELAY_MS);
const snapshot = {
  revision: 4,
  sections: [
    {
      id: 'meta',
      label: 'Мета',
      enabled: true,
      sources: [
        {
          id: 'hsguru',
          label: 'HSGuru',
          health: 'ok',
          rowsTotal: 120,
          lastSuccessAt: '2026-10-02T12:00:00Z',
          nextRunAt: '2026-10-03T12:00:00Z',
        },
        {
          id: 'replay',
          label: 'HSReplay',
          health: 'warning',
          rowsTotal: 20,
          lastSuccessAt: '2026-10-01T12:00:00Z',
          servingCachedDataset: true,
        },
      ],
    },
    {
      id: 'cards',
      label: 'Карты',
      enabled: true,
      sources: [{ id: 'cards', label: 'Карты Blizzard', health: 'missing', rowsTotal: 0 }],
    },
  ],
  activeRun: null,
  recentRuns: [
    {
      id: 'fixture-run-2',
      status: 'partial',
      sourceIds: ['hsguru', 'replay', 'cards'],
      requestedBy: 'trigger.dev',
      reason: 'scheduled refresh',
      createdAt: '2026-10-02T11:59:58Z',
      startedAt: '2026-10-02T12:00:00Z',
      finishedAt: '2026-10-02T12:01:05Z',
      totalSources: 3,
      completedSources: 2,
      failedSources: 1,
    },
    {
      id: 'fixture-run-1',
      status: 'succeeded',
      sourceIds: ['hsguru'],
      requestedBy: 'UI fixture',
      reason: 'manual',
      createdAt: '2026-10-01T09:00:00Z',
      startedAt: '2026-10-01T09:00:01Z',
      finishedAt: '2026-10-01T09:00:13Z',
      totalSources: 1,
      completedSources: 1,
      failedSources: 0,
    },
  ],
};
// Provider usage (`/test/usage?mode=on|off|sparse`): on — a full ledger; off — no usage, as PHP answers without the
// panel's service token (nothing is zero, one reason); sparse — available, but the API sent no bytes/cost for Decodo
// (unknown, `null`), while Scrape.do reports real zeros. `source_id` narrows the ledger like the API does.
let usageMode = 'on';
const unknownTotals = Object.fromEntries(
  [
    'total',
    'success',
    'failed',
    'success_rate',
    'avg_ms',
    'p95_ms',
    'bytes',
    'cost_units',
    'cost_usd',
    'usd_per_1k_success',
  ].map(key => [key, null]),
);
function providerUsageAnswer(search) {
  const head = {
    ok: true,
    module: 'providers',
    title: 'Провайдеры',
    description: 'Расход, успешность и скорость платных провайдеров по дням.',
    // The columns of the live `analytics_provider_usage` (11, «Всего» included).
    columns: [
      { key: 'day', label: 'День (UTC)', type: 'text' },
      { key: 'provider', label: 'Провайдер', type: 'text' },
      { key: 'total', label: 'Всего', type: 'number' },
      { key: 'success', label: 'Успешных', type: 'number' },
      { key: 'failed', label: 'Неудачных', type: 'number' },
      { key: 'success_rate', label: 'Успешность', type: 'percent' },
      { key: 'avg_ms', label: 'Среднее, мс', type: 'number' },
      { key: 'p95_ms', label: 'p95, мс', type: 'number' },
      { key: 'traffic', label: 'Трафик', type: 'text' },
      { key: 'cost_units', label: 'Расход, ед.', type: 'number' },
      { key: 'cost_usd', label: 'Расход, $', type: 'text' },
    ],
  };
  if (usageMode === 'off')
    return {
      ...head,
      summary: ['Всего запросов', 'Успешных', 'Неудачных', 'Успешность', 'Трафик', 'Расход'].map(label => ({
        label,
        value: '—',
      })),
      rows: [],
      provider_usage: {
        available: false,
        error: 'Служебный токен панели не настроен.',
        error_code: 'not_configured',
        totals: unknownTotals,
        providers: [],
        daily: [],
        failure_reasons: [],
        sources: [],
        pricing: {},
      },
      meta: { total: 0, updated_at: '2026-10-21T08:00:00Z', cached: false, stale: false },
    };
  const only = (search.get('source_id') || '').trim();
  const ledger = [
    { source_id: 'hsguru_meta_matrix', total: 300, success_rate: 96.5, cost_usd: 0.9 },
    { source_id: 'hsreplay_meta_archetypes', total: 200, success_rate: 91, cost_usd: 0.4 },
  ];
  const sources = only ? ledger.filter(item => item.source_id === only) : ledger;
  const scale = only ? sources.reduce((sum, item) => sum + item.total, 0) / 680 : 1;
  const sparse = usageMode === 'sparse';
  const days = Array.from({ length: 7 }, (_, i) => `2026-10-${String(15 + i).padStart(2, '0')}`);
  const providers = [
    ['decodo', 420, 401, 0.62, 'request', 0.0015],
    ['scrape_do', 260, 236, 1.3, 'credit', 0.00029],
  ];
  const line = ([provider, total, success, cost, unit, price]) => ({
    provider,
    total: Math.round(total * scale),
    success: Math.round(success * scale),
    failed: Math.round((total - success) * scale),
    success_rate: (100 * success) / total,
    avg_ms: provider === 'decodo' ? 2400 : 5100,
    p95_ms: provider === 'decodo' ? 6100 : 12800,
    // Sparse: Decodo has no traffic and spend fields at all; Scrape.do reports honest zeros.
    ...(sparse
      ? provider === 'decodo'
        ? {}
        : { bytes: 0, cost_usd: 0, cost_units: 0 }
      : {
          bytes: Math.round(total * scale * 180_000),
          cost_usd: cost * scale,
          cost_units: Math.round((cost * scale) / price),
        }),
    cost_unit: unit,
    usd_per_1k_success: sparse && provider === 'decodo' ? null : (1000 * cost) / success,
  });
  const rows = days.flatMap((day, i) =>
    providers.map(([provider, total, success, cost, , price]) => {
      const calls = Math.round((total / 7 + (i % 3) * 6) * scale);
      const ok = Math.round((calls * success) / total);
      const known = !(sparse && provider === 'decodo');
      const zero = sparse && provider !== 'decodo';
      return {
        day,
        provider: provider === 'decodo' ? 'Decodo' : 'Scrape.do',
        total: calls,
        success: ok,
        failed: calls - ok,
        success_rate: (100 * ok) / Math.max(1, calls),
        avg_ms: 2000 + i * 300,
        p95_ms: 6000 + i * 400,
        traffic: zero ? '0 Б' : known ? '8,6 МБ' : '—',
        cost_units: zero ? 0 : known ? Math.round(cost / 7 / price) : null,
        cost_usd: zero ? '$0.00' : known ? '$0.09' : '—',
      };
    }),
  );
  return {
    ...head,
    summary: [
      { label: 'Всего запросов', value: Math.round(680 * scale) },
      { label: 'Успешных', value: Math.round(637 * scale), tone: 'good' },
      { label: 'Трафик', value: sparse ? '—' : '116,7 МБ' },
      { label: 'Расход', value: sparse ? '—' : '$1.92' },
    ],
    rows,
    meta: { total: rows.length, updated_at: '2026-10-21T08:00:00Z', cached: false, stale: false },
    provider_usage: {
      available: true,
      error: null,
      error_code: null,
      from: days[0],
      to: days[6],
      first_recorded_at: '2026-10-15T00:00:00Z',
      retention_days: 90,
      providers: providers.map(line),
      daily: days.flatMap((day, i) =>
        providers.map(([provider, total, success, cost]) => ({
          day,
          provider,
          total: Math.round((total / 7 + (i % 3) * 6) * scale),
          success_rate: (100 * success) / total - (i % 2) * 3,
          avg_ms: 2000 + i * 300,
          ...(sparse ? {} : { bytes: 9_000_000 + i * 800_000, cost_usd: cost / 7 }),
        })),
      ),
      pricing: {
        decodo: { usd_per_unit: 0.0015, basis: 'configured' },
        scrape_do: { usd_per_unit: 0.00029, basis: 'list' },
      },
      failure_reasons: [
        { provider: 'scrape_do', reason: 'blocked_content', count: 17 },
        { provider: 'decodo', reason: 'timeout', count: 12 },
      ],
      sources,
    },
  };
}
export const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1:18768');
  const send = (data, status = 200) => {
    res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'private, no-store' });
    res.end(JSON.stringify(data));
  };
  if (url.pathname === '/test/requests') return send(requests);
  if (url.pathname === '/test/usage') {
    usageMode = ['off', 'sparse'].includes(url.searchParams.get('mode'))
      ? url.searchParams.get('mode')
      : 'on';
    return send({ ok: true, mode: usageMode });
  }
  if (url.pathname === '/test/fail') {
    failingModules = new Set((url.searchParams.get('modules') || '').split(',').filter(Boolean));
    return send({ ok: true, modules: [...failingModules] });
  }
  if (url.pathname === '/test/delay') {
    moduleDelays = parseDelays(url.searchParams.get('modules'));
    return send({ ok: true, modules: Object.fromEntries(moduleDelays) });
  }
  if (
    !String(req.headers.cookie || '')
      .split(';')
      .map(v => v.trim())
      .includes('koloda_admin=' + fixtureSession)
  )
    return send({ ok: false, message: 'Требуется вход через GitHub.' }, 401);
  if (url.pathname === '/parser-control.php') {
    if (req.method === 'GET') return send({ ok: true, data: snapshot });
    let body = '';
    for await (const chunk of req) body += chunk;
    const input = JSON.parse(body);
    if (req.headers['x-csrf-token'] !== 'fixture-parser-csrf')
      return send({ ok: false, message: 'CSRF' }, 422);
    requests.push({ view: 'parsers', action: input.action });
    if (input.action === 'section') {
      if (input.revision !== snapshot.revision)
        return send({ ok: false, message: 'Версия настроек устарела.' }, 422);
      snapshot.sections.find(s => s.id === input.section_id).enabled = input.enabled;
      snapshot.revision++;
    }
    return send(
      { ok: true, data: { id: 'fixture-run', status: 'queued' } },
      input.action === 'run' ? 202 : 200,
    );
  }
  if (url.pathname === '/analytics.php')
    requests.push({
      view: 'analytics',
      module: url.searchParams.get('module'),
      query: url.searchParams.toString(),
    });
  if (url.pathname === '/analytics.php' && moduleDelays.has(url.searchParams.get('module') || ''))
    await new Promise(resolve => setTimeout(resolve, moduleDelays.get(url.searchParams.get('module'))));
  if (url.pathname === '/analytics.php' && failingModules.has(url.searchParams.get('module')))
    return send({ ok: false, message: 'Не удалось загрузить статистику.' }, 502);
  if (url.pathname === '/analytics.php' && req.method !== 'GET')
    return send({ ok: false, message: 'Метод не поддерживается.' }, 405);
  if (url.pathname === '/analytics.php' && live) {
    const [body, status] = await liveAnalytics(
      url.searchParams.get('module') || 'overview',
      url.searchParams,
    );
    return send(body, status);
  }
  if (
    url.pathname === '/analytics.php' &&
    url.searchParams.get('module') === 'providers' &&
    url.searchParams.get('fixture_fail') !== '1'
  )
    return send(providerUsageAnswer(url.searchParams));
  if (url.pathname === '/analytics.php' && (url.searchParams.get('module') || 'overview') !== 'overview') {
    const [body, status] = fixtureAnalytics(url.searchParams.get('module'), url.searchParams);
    return send(body, status);
  }
  if (url.pathname === '/analytics.php')
    return send({
      ok: true,
      module: url.searchParams.get('module') || 'overview',
      title: 'Все источники данных',
      description: 'Тестовый реестр для проверки интерфейса.',
      summary: [
        { label: 'Источники', value: 3 },
        { label: 'Работают', value: 2 },
        { label: 'Требуют внимания', value: 1 },
      ],
      columns: [
        { key: 'source_id', label: 'Источник', type: 'code' },
        { key: 'description', label: 'Что загружается', type: 'text' },
        { key: 'state', label: 'Состояние' },
        { key: 'rows', label: 'Строк' },
        { key: 'updated_at', label: 'Обновлено' },
      ],
      rows: [
        { source_id: 'hsguru', state: 'ok', rows: 120, updated_at: '2026-10-02T12:00:00Z' },
        { source_id: 'hsreplay', state: 'warning', rows: 20, updated_at: '2026-10-01T12:00:00Z' },
        ...Array.from({ length: 10 }, (_, i) => ({
          source_id: 'fixture_source_' + (i + 1),
          description:
            'Тестовый источник для проверки длинных описаний: таблица показывает три строки текста, ' +
            'а полный текст остаётся в подсказке и в деталях записи.',
          state: 'ok',
          rows: 10 * (i + 1),
          updated_at: '2026-10-02T10:00:00Z',
        })),
      ],
      meta: { total: 2, updated_at: '2026-10-02T12:00:00Z', cached: false, stale: false },
      parsing_reliability: reliability,
    });
  if (url.pathname !== '/next-data.php') return send({ ok: false, message: 'Unknown endpoint' }, 404);
  let input;
  if (req.method === 'POST') {
    const request = new Request('http://127.0.0.1' + req.url, {
      method: 'POST',
      headers: req.headers,
      body: req,
      duplex: 'half',
    });
    input = await request.formData();
    if (input.get('csrf') !== 'fixture-csrf')
      return send({ ok: false, error: 'Сессия формы устарела.' }, 422);
  } else input = url.searchParams;
  const action = input.get('action') || 'list';
  if (action === 'card_history') {
    if (live) {
      const [body, status] = await liveCardHistory(
        input.get('entity') || '',
        input.get('card_id') || '',
        input.get('page') || '1',
      );
      return send(body, status);
    }
    const legacy = input.get('legacy') === '1';
    return send({
      ok: true,
      data: {
        entity: input.get('entity'),
        card_id: input.get('card_id'),
        versions: [
          {
            version_id: 12,
            event: 'changed',
            observed_at: '2026-10-11 12:00:00',
            snapshot: { card_id: input.get('card_id'), attack: 4, health: 4, text_ru: 'Даёт +2/+2.' },
            media: {
              card_image: {
                status: 'archived',
                archive_url: '/uploads/card-history-media/' + 'a'.repeat(64) + '.png',
                sha256: 'a'.repeat(64),
                captured_at: '2026-10-11 12:00:01',
                evidence: 'captured_after_observation',
              },
            },
          },
          {
            version_id: 11,
            event: 'baseline',
            observed_at: '2026-10-10 12:00:00',
            snapshot: { card_id: input.get('card_id'), attack: 2, health: 2, text_ru: 'Даёт +1/+1.' },
          },
        ],
        coverage: { before_first_observation: 'unknown', image_bytes_archived: false, legacy },
        pagination: { page: 1, total: 2, total_pages: 1 },
      },
    });
  }
  if (action === 'session')
    return send({ ok: true, user, logoutCsrf: 'fixture-logout-csrf', parserCsrf: 'fixture-parser-csrf' });
  if (action === 'list' && input.get('q') === '__fixture_error__' && !catalogErrorTriggered) {
    catalogErrorTriggered = true;
    return send({ ok: false, message: 'Fixture failure' }, 503);
  }
  if (req.method === 'GET' && action === 'list' && process.env.PANEL_FIXTURE_DELAY_MS)
    await new Promise(resolve => setTimeout(resolve, Number(process.env.PANEL_FIXTURE_DELAY_MS)));
  if (action === 'card_search') {
    const q = (input.get('q') || '').trim();
    if (q.length < 2) return send({ ok: false, message: 'Введите не меньше двух символов.' }, 400);
    const limit = Math.max(1, Math.min(10, Math.trunc(Number(input.get('limit'))) || 5));
    // Each fixture row belongs to ONE section (the list handler below ignores `card_type`): BG_FIXTURE_n only
    // to Battlegrounds, BE_036 and its neighbours only to Standard / Wild, so a card is not found by accident.
    const sections = [
      ['', 'Поля сражений', rows],
      ['hero', 'Герой', cardSearchHeroes],
      ['constructed', 'Стандарт/Вольный', [...constructedRows, plainRow]],
    ];
    const lower = q.toLowerCase();
    const found = [];
    sections.forEach(([card_type, label, source], position) => {
      const nameOf = row => row.name_ru || row.name;
      const hits = source.filter(row =>
        [nameOf(row), row.name_en, row.card_id, String(row.dbf)].some(v =>
          String(v).toLowerCase().includes(lower),
        ),
      );
      if (!hits.length) return;
      const exact = row =>
        [nameOf(row), row.name_en, row.card_id, String(row.dbf)].some(v => String(v).toLowerCase() === lower);
      const ordered = [...hits.filter(exact), ...hits.filter(row => !exact(row))];
      found.push({
        position,
        exact: hits.some(exact),
        section: {
          card_type,
          label,
          total: hits.length,
          items: ordered.slice(0, limit).map(row => ({
            key: row.card_id,
            name: nameOf(row),
            card_id: row.card_id,
            dbf: row.dbf,
            image: row.art_image || '',
          })),
        },
      });
    });
    found.sort(
      (a, b) =>
        Number(b.exact) - Number(a.exact) || b.section.total - a.section.total || a.position - b.position,
    );
    const result = found.map(entry => entry.section);
    return send({
      ok: true,
      query: q,
      total: result.reduce((sum, section) => sum + section.total, 0),
      sections: result,
    });
  }
  if (action === 'analytics_registry') return send({ ok: true, modules: registry.modules });
  const type = input.get('card_type') || '';
  const perPage = Math.max(1, Number(input.get('per_page') || 8));
  const filtered =
    // «Монетки» answer the same rows: a section that keeps every picture, for the gallery and language scenarios.
    (
      ['constructed', 'coin'].includes(type)
        ? [...constructedRows, ...rows, ...(input.get('q') ? [plainRow] : [])]
        : rows
    ).filter(
      row =>
        (!input.get('q') ||
          (row.name + ' ' + row.card_id).toLowerCase().includes(input.get('q').toLowerCase())) &&
        (!input.get('creature_type') || row.creature_type === input.get('creature_type')) &&
        (!input.get('tier') || row.tavern_tier === Number(input.get('tier'))),
    );
  // `sort`/`dir` as panel/lib/catalog_sort.php reads them: a whitelisted column, empty values last in both directions.
  const sortFields = {
    name: row => row.name_ru || row.name,
    card_id: row => row.card_id,
    updated: row => row.updated_at,
    mana_cost: row => row.mana_cost,
    tavern_tier: row => row.tavern_tier,
    attack: row => row.attack,
    health: row => row.health,
    // As catalog_sort.php: the shown slug ranks Free, Common, Rare, Epic, Legendary, then unknown; empty is last.
    rarity: row =>
      row.rarity
        ? ['FREE', 'COMMON', 'RARE', 'EPIC', 'LEGENDARY'].indexOf(String(row.rarity).toUpperCase()) + 1 || 6
        : null,
    card_set: row => row.card_set,
  };
  const sortField = Object.hasOwn(sortFields, input.get('sort') || '') ? sortFields[input.get('sort')] : null;
  if (sortField) {
    const sign = input.get('dir') === 'desc' ? -1 : 1;
    const empty = value => value === null || value === undefined || value === '';
    filtered.sort((a, b) => {
      const x = sortField(a);
      const y = sortField(b);
      if (empty(x) || empty(y)) return Number(empty(x)) - Number(empty(y));
      if (typeof x === 'number' && typeof y === 'number') return sign * (x - y);
      return sign * String(x).localeCompare(String(y), 'ru', { numeric: true });
    });
  }
  const totalPages = Math.max(1, Math.ceil(filtered.length / perPage));
  const page = Math.min(totalPages, Math.max(1, Number(input.get('page') || 1)));
  const data = {
    ok: true,
    version: 1,
    action,
    title: type ? categories[type] : 'Карты Полей сражений',
    user,
    csrf: 'fixture-csrf',
    logoutCsrf: 'fixture-logout-csrf',
    parserCsrf: 'fixture-parser-csrf',
    message: '',
    error: '',
    cardType: type,
    records: filtered.slice((page - 1) * perPage, page * perPage),
    form: rows.find(r => String(r.id) === input.get('id')) || {},
    page,
    perPage,
    totalPages,
    total: filtered.length,
    from: filtered.length ? (page - 1) * perPage + 1 : 0,
    to: Math.min(page * perPage, filtered.length),
    categories,
    tribes,
    mediaLabels: { golden: 'Есть Golden' },
    rarities: { rare: 'Редкие' },
    activeFilters: [],
    tokenConfigured: true,
    managerId: 'FixtureMgr01',
    scopeCatalog: scopes,
    tokens,
    issueNonce: String(nonce),
    terms: { mechanic: [{ term_en: 'Battlecry', term_ru: 'Боевой клич' }] },
    termLabels: { mechanic: 'Механики' },
  };
  if (action === 'new') {
    data.form = { card_type: 'minion', in_pool: 1 };
    data.title = 'Новая карта';
  }
  if (action === 'edit') data.title = 'Редактировать карту';
  if (req.method === 'POST') {
    requests.push({ view: 'panel', action });
    if (action === 'issue_api_token') {
      if (input.get('form_nonce') !== String(nonce))
        return send({ ok: false, error: 'Форма выпуска устарела.' }, 422);
      nonce++;
      data.issueNonce = String(nonce);
      data.action = 'api_tokens';
      if (input.get('name') === 'Fixture rejected')
        return send({ ...data, ok: false, error: 'Тестовая ошибка после использования формы.' }, 422);
      const token = {
        id: 'FixtureNew' + String(nonce).padStart(2, '0'),
        name: input.get('name'),
        scopes: input.getAll('scopes[]'),
        created_at: '2026-10-03T00:00:00Z',
        expires_at: '2027-01-01T00:00:00Z',
        last_used_at: null,
        revoked_at: null,
        rate_limit_per_minute: 600,
        monthly_quota: 1000000,
        usage: usage(),
      };
      tokens = [...tokens, token];
      data.tokens = tokens;
      data.issuedToken = { ...token, token: 'khs_v1_FixtureOnly_' + String(nonce).repeat(43) };
      data.message = 'Токен выпущен.';
    } else if (action === 'revoke_api_token') {
      tokens = tokens.map(t =>
        t.id === input.get('token_id') ? { ...t, revoked_at: '2026-10-03T00:00:00Z' } : t,
      );
      data.tokens = tokens;
      data.action = 'api_tokens';
      data.message = 'Токен отозван.';
    } else data.message = 'Изменения сохранены.';
  }
  send(data);
});
if (process.argv[1] === new URL(import.meta.url).pathname)
  server.listen(Number(process.env.PANEL_FIXTURE_PORT) || 18768, '127.0.0.1', () =>
    console.log('Local panel fixture: 127.0.0.1:' + server.address().port),
  );
