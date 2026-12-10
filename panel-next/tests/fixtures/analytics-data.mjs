// Realistic rows for the statistics modules of the local fixture (shapes taken from panel/tests/analytics_cli.php).
// Shares arrive in every spelling the backends use: numbers in percent units and strings such as "7.98%".
const classes = [
  'Death Knight',
  'Demon Hunter',
  'Druid',
  'Hunter',
  'Mage',
  'Paladin',
  'Priest',
  'Rogue',
  'Shaman',
  'Warlock',
  'Warrior',
];
const words = [
  'Aggro',
  'Control',
  'Midrange',
  'Tempo',
  'Combo',
  'Burn',
  'Handbuff',
  'Quest',
  'Mug',
  'Murloc',
];
const minions = [
  'Prisonguard',
  'Tidecaller',
  'Reef Scout',
  'Bog Warden',
  'Ember Imp',
  'Lantern Drake',
  'Rust Golem',
];
// Same numbers on every run: a screenshot or a failure is reproducible.
const seeded = seed => {
  let state = seed;
  return () => {
    state = (state * 1664525 + 1013904223) % 4294967296;
    return state / 4294967296;
  };
};
const round = (value, digits = 2) => Math.round(value * 10 ** digits) / 10 ** digits;
const make = (count, seed, row) => {
  const random = seeded(seed);
  return Array.from({ length: count }, (_, i) => row(i, random));
};
const longCardNames = [
  'Хранительница Времени из Бесконечности',
  "К'Тун, Око Империи",
  'Бесстрашный разведчик Лунного Колодца',
  'Порождение Древнего Бога Бездны',
  'Верховный чернокнижник Пылающего Легиона',
  'Кристаллология',
  'Хвастун из Авангарда Серебряной Длани',
];
const archetype = i => `${words[i % words.length]} ${classes[(i * 3) % classes.length]}`;
const asOf = '2026-11-19T11:00:02+00:00';
const date = { key: 'data_as_of', label: 'Данные на', value: asOf, type: 'date' };
const sum = (rows, key) => rows.reduce((acc, row) => acc + (Number(row[key]) || 0), 0);
const count = (label, value) => ({ key: 'rows', label, value, type: 'number' });
const games = value => ({ key: 'games', label: 'Игр в выборке', value, type: 'number' });
const column = (key, label, type = 'text') => ({ key, label, type });
// The first deck's code, as the browser test expects it on the clipboard.
export const deckCode = 'AAECAQcC69YHstgHDuPmBqr8Bqv8BqWFB+iHB9KXB7etB+yyB7XAB5XCB5vCB5zCB6ngB/vgBwAA';

// Module `sources` (panel/lib/source_inventory.php): one row per source, one status, KPI summed from the rows.
// 14 rows cover every status; `null` is what PHP sends when an API answer (storage, summary) is missing.
const sourceStatuses = {
  ok: ['Работает', 'good'],
  degraded: ['Данные свежие, последний сбор с ошибкой', 'warning'],
  provisional: ['Предварительные данные', 'info'],
  waiting: ['Ждём публикацию у источника', 'info'],
  stale: ['Устарело', 'warning'],
  missing: ['Нет данных', 'bad'],
  disabled: ['Отключён', 'neutral'],
};
const sourceSites = {
  hsguru: ['HSGuru', 'https://www.hsguru.com'],
  hsreplay: ['HSReplay', 'https://hsreplay.net'],
  firestone: ['Firestone', 'https://www.firestoneapp.com'],
  blizzard: ['Blizzard', 'https://hearthstone.blizzard.com'],
  heartharena: ['HearthArena', 'https://www.heartharena.com'],
};
const hour = 3600000;
const sourceDefs = [
  [
    'ok',
    'hsguru',
    'Мета',
    'Мета Standard, Legend',
    'Архетипы HSGuru: винрейт и популярность.',
    'Каждый час в :25',
    1,
    1.5,
    720,
    4,
    31200,
    1.248,
    52428800,
    6400,
  ],
  [
    'ok',
    'hsreplay',
    'Рейтинговая игра',
    'Архетипы HSReplay, Legend',
    'Архетипы рейтинговой игры.',
    'Каждые 3 часа',
    2,
    1,
    360,
    0,
    8400000,
    0.84,
    18874368,
    5200,
  ],
  [
    'ok',
    'firestone',
    'Поля сражений',
    'Герои Полей сражений, топ 5 %, 7 дней',
    'Статистика героев Полей сражений.',
    'Каждые 6 часов',
    3,
    3,
    1440,
    12,
    95000000,
    2.1,
    210763776,
    12800,
  ],
  [
    'ok',
    'hsguru',
    'Матчапы',
    'Матчапы HSGuru, Diamond–Legend',
    'Матрица матчапов архетипов.',
    'Каждый час в :25',
    1,
    2,
    24,
    0,
    0,
    0,
    1048576,
    null,
  ],
  [
    'degraded',
    'hsreplay',
    'Рейтинговая игра',
    'Карты HSReplay, Wild Legend, 1 день',
    'Винрейт карт в рейтинговой игре.',
    'Каждые 3 часа',
    4,
    4,
    360,
    18,
    9100000,
    0.91,
    7340032,
    8100,
  ],
  [
    'degraded',
    'firestone',
    'Поля сражений',
    'Карты Полей сражений, ранг 1–2',
    'Статистика карт Полей сражений.',
    'Каждые 6 часов',
    5,
    5,
    720,
    31,
    66000000,
    1.32,
    132120576,
    9700,
  ],
  [
    'provisional',
    'hsguru',
    'Колоды стримеров',
    'Колоды стримеров, Legend 1000',
    'Свежие колоды стримеров.',
    'Каждые 2 часа',
    1.5,
    1,
    120,
    2,
    1200000,
    0.12,
    2097152,
    3100,
  ],
  [
    'provisional',
    'heartharena',
    'Арена',
    'Оценки карт арены',
    'Рейтинг карт для арены.',
    'Раз в сутки',
    20,
    4,
    1440,
    0,
    0,
    0,
    524288,
    null,
  ],
  [
    'waiting',
    'hsreplay',
    'Рейтинговая игра',
    'Колоды HSReplay, Legend',
    'Колоды рейтинговой игры.',
    'Каждые 3 часа',
    8,
    2,
    360,
    6,
    2100000,
    0.21,
    13631488,
    7300,
  ],
  [
    'stale',
    'firestone',
    'Поля сражений',
    'Квесты Полей сражений, 7 дней',
    'Статистика наград за квесты.',
    'Каждые 6 часов',
    80,
    3,
    24,
    44,
    5400000,
    0.54,
    1572864,
    21000,
  ],
  [
    'stale',
    'blizzard',
    'Таблицы лидеров',
    'Таблица лидеров Поля сражений',
    'Топ игроков по рейтингу.',
    'Каждый час в :10',
    50,
    1,
    48,
    3,
    640000,
    0,
    471859200,
    2400,
  ],
  [
    'missing',
    'hsguru',
    'Весёлые колоды',
    'Весёлые колоды HSGuru',
    'Необычные колоды сообщества.',
    'Раз в сутки',
    null,
    6,
    72,
    9,
    0,
    0,
    0,
    null,
  ],
  [
    'disabled',
    'hsreplay',
    'Потасовка',
    'Потасовка HSReplay',
    'Статистика колод потасовки.',
    'Отключён',
    400,
    null,
    168,
    0,
    0,
    0,
    262144,
    null,
  ],
  [
    'disabled',
    'firestone',
    'Поля сражений',
    'Герои Полей сражений, топ 50 %, 30 дней',
    'Статистика героев Полей сражений.',
    'Отключён',
    300,
    null,
    720,
    0,
    0,
    0,
    3145728,
    null,
  ],
];
// Variants of the module `sources` for the Overview (#234), chosen when the fixture server starts:
//   PANEL_FIXTURE_SOURCES=hsreplay-17  17 HSReplay sources need attention (the real shape of the 2026-12-10 audit);
//   PANEL_FIXTURE_SOURCES=usage-off    no accounting: cost and stored volume are unknown, as without the panel token.
//   PANEL_FIXTURE_SOURCES=audit-219    219 sources, 22 of them need attention, as in the real registry of the audit (#237);
// Variants combine with a comma: `audit-219,usage-off`.
const sourcesVariants = (process.env.PANEL_FIXTURE_SOURCES || '').split(',').map(item => item.trim());
const sourcesVariant = sourcesVariants.includes('usage-off') ? 'usage-off' : sourcesVariants[0] || '';
if (sourcesVariants.includes('audit-219')) {
  sourceDefs.length = 0;
  const kinds = [
    // [status, site, group, how many, hours since the last success, threshold]
    ['stale', 'hsreplay', 'Поля сражений', 12, 40, 30],
    ['degraded', 'hsreplay', 'Поля сражений', 4, 15, 30],
    ['missing', 'hsreplay', 'Колоды', 1, null, 30],
    ['stale', 'hsguru', 'Мета', 4, 52, 30],
    ['stale', 'heartharena', 'Арена', 1, 4 * 24, 24],
    ['ok', 'hsreplay', 'Рейтинговая игра', 60, 3, 30],
    ['ok', 'hsguru', 'Мета', 18, 1, 30],
    ['ok', 'firestone', 'Поля сражений', 118, 5, 30],
    ['ok', 'blizzard', 'Новости', 1, 2, 30],
  ];
  for (const [status, site, group, total, age, threshold] of kinds)
    for (let i = 0; i < total; i++)
      sourceDefs.push([
        status,
        site,
        group,
        `${group} ${sourceSites[site][0]}: срез ${i + 1}`,
        `Статистика раздела «${group}».`,
        'Ежедневно в 07:00',
        age === null ? null : age + (i % 5),
        status === 'ok' ? 6 : 1,
        threshold,
        status === 'degraded' ? 3 : 0,
        status === 'ok' ? 1_200_000 : 0,
        status === 'ok' ? 0.02 : 0,
        status === 'ok' ? 1_048_576 : 0,
        status === 'ok' ? 4200 : null,
      ]);
}
if (sourcesVariant === 'hsreplay-17')
  for (let i = 0; i < 15; i++)
    sourceDefs.push([
      'stale',
      'hsreplay',
      'Колоды',
      `Страница HSReplay ${i + 1}`,
      'Премиум-статистика HSReplay.',
      'Ежедневно в 07:00',
      216 + i * 3,
      null,
      30,
      0,
      0,
      0,
      0,
      null,
    ]);
const sourceRows = () =>
  sourceDefs.map((d, i) => {
    const [
      status,
      site,
      group,
      title,
      description,
      schedule,
      ageHours,
      nextHours,
      staleAfter,
      failed,
      traffic,
      cost,
      storage,
      duration,
    ] = d;
    const [label, tone] = sourceStatuses[status];
    const requests =
      status === 'disabled' || traffic === 0 ? (failed ? failed + 40 : 0) : Math.round(traffic / 9000);
    return {
      source_id: `fixture_source_${String(i + 1).padStart(2, '0')}`,
      title,
      site,
      site_name: sourceSites[site][0],
      site_url: sourceSites[site][1],
      url: `${sourceSites[site][1]}/fixture/${i + 1}`,
      group,
      description,
      schedule,
      last_success_at: ageHours == null ? null : new Date(Date.parse(asOf) - ageHours * hour).toISOString(),
      next_run_at: nextHours == null ? null : new Date(Date.parse(asOf) + nextHours * hour).toISOString(),
      stale_after_hours: staleAfter,
      status,
      status_label: label,
      tone,
      requests_30d: requests,
      failed_30d: failed,
      traffic_bytes_30d: traffic,
      cost_usd_30d: cost,
      storage_bytes: storage,
      last_duration_ms: duration,
    };
  });
const formatBytes = bytes => {
  const units = ['Б', 'КБ', 'МБ', 'ГБ'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  return (unit === 0 ? String(bytes) : value.toFixed(1).replace('.', ',')) + ' ' + units[unit];
};
// Collectors outside the registry (S17 #220) and the volume parts: what PHP builds from /ops/provider-usage
// (`unregistered`) and /ops/storage-usage + storage_summary.php. Sums are literals that add up on purpose.
const outsideItems = [
  {
    label: 'HSReplay: составы Полей сражений',
    sources: 1,
    requests: 1882,
    failed: 12,
    traffic_bytes: 412_000_000,
    cost_usd: 67.8129,
  },
  {
    label: 'HSGuru: каталог колод',
    sources: 14,
    requests: 40176,
    failed: 310,
    traffic_bytes: 2_100_000_000,
    cost_usd: 6.2379,
  },
  {
    label: 'HSReplay: арена по классам',
    sources: 11,
    requests: 987,
    failed: 4,
    traffic_bytes: 90_000_000,
    cost_usd: 0.5619,
  },
  {
    label: 'Прочие сборщики',
    sources: 10,
    requests: 504,
    failed: 0,
    traffic_bytes: 12_000_000,
    cost_usd: 0.2074,
  },
];
const outsideLine = providerCost => ({
  requests: sum(outsideItems, 'requests'),
  failed: sum(outsideItems, 'failed'),
  traffic_bytes: sum(outsideItems, 'traffic_bytes'),
  cost_usd: round(sum(outsideItems, 'cost_usd'), 4),
  items: outsideItems.map(item => ({ ...item, share: round(item.cost_usd / providerCost, 4) })),
});
const GiB = 1024 ** 3;
const volumeParts = [
  {
    key: 'media',
    label: 'Картинки и арты',
    bytes: 6 * GiB,
    measured_at: '2026-11-19T10:00:00+00:00',
    items: [
      ['Арты карт', 2.5 * GiB],
      ['Золотые карты', 1.5 * GiB],
      ['Рендеры карт', 1 * GiB],
      ['Плитки карт', 0.5 * GiB],
      ['Образы героев', 0.25 * GiB],
      ['Картинки истории карт', 0.125 * GiB],
      ['Питомцы', 0.0625 * GiB],
      ['Загруженные файлы', 0.0625 * GiB],
    ],
  },
  {
    key: 'catalog',
    label: 'База каталога',
    bytes: 3 * GiB,
    measured_at: '2026-11-19T10:05:00+00:00',
    items: [
      ['История карт', 1.5 * GiB],
      ['Локализации', 1 * GiB],
      ['Конструкт', 0.5 * GiB],
    ],
  },
  {
    key: 'data',
    label: 'Данные API',
    bytes: 0,
    measured_at: null,
    items: [
      ['Данные источников', 0],
      ['Разобранные матчи', 1 * GiB],
      ['Резервные копии', 0.5 * GiB],
      ['Кэши и логи', 0.25 * GiB],
    ],
  },
].map(part => ({ ...part, items: part.items.map(([label, bytes]) => ({ label, bytes })) }));
// «Данные источников» is the KPI «Объём данных» (the sum of the registry rows), so the parts add up to the KPIs.
const volumeAnswer = sourcesBytes => {
  const parts = volumeParts.map(part =>
    part.key === 'data'
      ? {
          ...part,
          items: part.items.map((item, index) => (index === 0 ? { ...item, bytes: sourcesBytes } : item)),
          bytes: sourcesBytes + sum(part.items.slice(1), 'bytes'),
        }
      : part,
  );
  return { total_bytes: sum(parts, 'bytes'), complete: true, missing: [], parts };
};
const sourcesAnswer = search => {
  const status = search.get('status') || 'all';
  const site = (search.get('site') || '').toLowerCase();
  const needle = (search.get('q') || '').trim().toLowerCase();
  const rows = sourceRows().filter(
    row =>
      (status === 'all' || row.status === status) &&
      (!site || row.site === site || row.site_name.toLowerCase() === site) &&
      (!needle ||
        [row.title, row.site_name, row.group, row.description, row.schedule, row.source_id].some(v =>
          v.toLowerCase().includes(needle),
        )),
  );
  const working = rows.filter(row => row.status === 'ok').length;
  const disabled = rows.filter(row => row.status === 'disabled').length;
  const attention = rows.length - working - disabled;
  const requests = sum(rows, 'requests_30d');
  const traffic = sum(rows, 'traffic_bytes_30d');
  const cost = round(sum(rows, 'cost_usd_30d'), 6);
  const storage = sum(rows, 'storage_bytes');
  const unfiltered = status === 'all' && !site && !needle;
  // Provider totals are global: the registry rows plus the collectors outside it, whatever the filter.
  const everything = sourceRows();
  const providerCost = round(sum(everything, 'cost_usd_30d') + sum(outsideItems, 'cost_usd'), 6);
  const outside = outsideLine(providerCost);
  const spend = {
    requests: requests + (unfiltered ? outside.requests : 0),
    traffic: traffic + (unfiltered ? outside.traffic_bytes : 0),
    cost: round(cost + (unfiltered ? outside.cost_usd : 0), 6),
  };
  const volume = volumeAnswer(sum(everything, 'storage_bytes'));
  return {
    outside_registry: outside,
    usage_totals: {
      requests: sum(everything, 'requests_30d') + outside.requests,
      failed: sum(everything, 'failed_30d') + outside.failed,
      traffic_bytes: sum(everything, 'traffic_bytes_30d') + outside.traffic_bytes,
      cost_usd: providerCost,
    },
    volume,
    columns: [
      column('title', 'Источник'),
      column('site_name', 'Сайт'),
      column('group', 'Раздел'),
      column('schedule', 'Как часто'),
      column('last_success_at', 'Последний успех', 'date'),
      column('next_run_at', 'Следующий запуск', 'date'),
      column('status_label', 'Статус'),
      column('requests_30d', 'Запросов за 30 дней', 'number'),
      column('failed_30d', 'Неудачных', 'number'),
      column('traffic_bytes_30d', 'Трафик, байт', 'number'),
      column('cost_usd_30d', 'Расход, $', 'number'),
      column('storage_bytes', 'Объём, байт', 'number'),
      column('last_duration_ms', 'Длительность, мс', 'number'),
    ],
    rows,
    total: rows.length,
    warnings: [],
    summary: [
      { key: 'sources', label: 'Источников', value: rows.length, type: 'number' },
      { key: 'working', label: 'Работают', value: working, type: 'number', tone: 'good' },
      {
        key: 'attention',
        label: 'Требуют внимания',
        value: attention,
        type: 'number',
        tone: attention ? 'warning' : 'neutral',
      },
      { key: 'disabled', label: 'Отключены', value: disabled, type: 'number', tone: 'neutral' },
      {
        key: 'requests_30d',
        label: 'Запросов за 30 дней',
        value: String(spend.requests).replace(/\B(?=(\d{3})+$)/g, ' '),
        type: 'text',
        raw: spend.requests,
      },
      {
        key: 'traffic_30d',
        label: 'Трафик за 30 дней',
        value: formatBytes(spend.traffic),
        type: 'text',
        raw: spend.traffic,
      },
      {
        key: 'cost_30d',
        label: 'Расход за 30 дней, $',
        value: '$' + spend.cost.toFixed(2),
        type: 'text',
        raw: spend.cost,
      },
      { key: 'storage', label: 'Объём данных', value: formatBytes(storage), type: 'text', raw: storage },
      {
        key: 'media',
        label: 'Картинки и арты',
        value: formatBytes(volumeParts[0].bytes),
        type: 'text',
        raw: volumeParts[0].bytes,
      },
      {
        key: 'catalog_db',
        label: 'База каталога',
        value: formatBytes(volumeParts[1].bytes),
        type: 'text',
        raw: volumeParts[1].bytes,
      },
      {
        key: 'storage_total',
        label: 'Всего занято',
        value: formatBytes(volume.total_bytes),
        type: 'text',
        raw: volume.total_bytes,
      },
    ],
  };
};

// Without accounting the module sends «—» and a null `raw` (panel/lib/source_inventory.php).
const usageOffWarnings = [
  'Данные о расходе провайдеров недоступны: Служебный токен панели не настроен.',
  'Данные об объёме хранения недоступны: Служебный токен панели не настроен.',
  'Данные о длительности последних прогонов недоступны: Служебный токен панели не настроен.',
];
const withoutUsage = answer => ({
  ...answer,
  warnings: usageOffWarnings,
  outside_registry: null,
  usage_totals: null,
  volume: {
    total_bytes: null,
    complete: false,
    parts: [],
    missing: ['Картинки и арты', 'База каталога', 'Данные API'],
  },
  rows: answer.rows.map(row => ({
    ...row,
    requests_30d: null,
    failed_30d: null,
    traffic_bytes_30d: null,
    cost_usd_30d: null,
    storage_bytes: null,
    last_duration_ms: null,
  })),
  summary: answer.summary.map(item =>
    ['requests_30d', 'traffic_30d', 'cost_30d', 'storage'].includes(item.key)
      ? { ...item, value: '—', type: 'text', raw: null }
      : ['media', 'catalog_db', 'storage_total'].includes(item.key)
        ? { ...item, value: 'нет замера', type: 'text', raw: null }
        : item,
  ),
});
const modules = {
  sources: search =>
    sourcesVariant === 'usage-off' ? withoutUsage(sourcesAnswer(search)) : sourcesAnswer(search),
  meta: () => {
    const rows = make(53, 11, (i, r) => ({
      // Row 2 has a name without a class word: its icon must come from `class_name` (#107).
      archetype: i === 1 ? 'Plugh Xyzzy' : archetype(i),
      winrate: i % 4 === 0 ? 54 : round(46 + r() * 11, 1),
      popularity: round(9.9 - i * 0.17 + r() * 0.1, 1),
      games: Math.round(8383 - i * 140 + r() * 90),
      turns: round(7 + r() * 3, 1),
      duration_minutes: round(7 + r() * 3, 1),
      climbing_speed: round(r(), 2),
      class_name: classes[(i * 3) % classes.length],
    }));
    return {
      columns: [
        column('archetype', 'Архетип'),
        column('winrate', 'Винрейт', 'percent'),
        column('popularity', 'Популярность', 'percent'),
        column('games', 'Игры', 'number'),
        column('turns', 'Ходы', 'number'),
        column('duration_minutes', 'Минуты', 'number'),
        column('climbing_speed', 'Скорость подъёма', 'number'),
      ],
      rows,
      total: 53,
      summary: [date, games(sum(rows, 'games')), count('Архетипов', 53)],
      hints: { period: { default: 'past_day', current: 'black_empire', current_patch: 'patch_37.0.2' } },
      options: {
        period: [
          'past_3_hours',
          'past_6_hours',
          'past_day',
          'past_3_days',
          'past_week',
          'past_2_weeks',
          'past_30_days',
          'patch_37.0.2',
          'black_empire',
          'black_empire_ban',
        ],
      },
    };
  },
  archetypes: () => {
    const rows = make(47, 12, (i, r) => ({
      name: archetype(i),
      class_name: classes[(i * 3) % classes.length],
      win_rate: round(55.83 - i * 0.2 + r() * 0.1),
      pct_of_total: round(7.96 - i * 0.15),
      pct_of_class: i % 5 ? round(88 - i * 0.7, 2) : 75,
      games: Math.round(21000 - i * 400),
    }));
    return {
      columns: [
        column('name', 'Архетип'),
        column('class_name', 'Класс'),
        column('win_rate', 'Винрейт', 'percent'),
        column('pct_of_total', 'Доля', 'percent'),
        column('pct_of_class', 'Доля в классе', 'percent'),
        column('games', 'Игры', 'number'),
      ],
      rows,
      total: 47,
      summary: [date, games(sum(rows, 'games')), count('Архетипов', 47)],
    };
  },
  hsguru_archetypes: () => {
    // The panel adapter names the field `archetype` (panel/lib/analytics.php); row 1 is a dictionary name.
    const rows = make(242, 13, (i, r) => ({
      archetype: i === 0 ? 'Zoolock' : archetype(i),
      class_name: i === 0 ? 'Warlock' : classes[(i * 3) % classes.length],
      winrate: i === 0 ? 61 : round(61.3 - i * 0.12 + r() * 0.2, 1),
      popularity_pct: round(Math.max(0.05, 10.5 - i * 0.07), 2),
      top_deck_win_rate: i % 7 === 3 ? null : round(65 - i * 0.1, 1),
      games: Math.round(260000 - i * 900),
      decks: 1 + (i % 9),
    }));
    return {
      columns: [
        column('archetype', 'Архетип'),
        column('class_name', 'Класс'),
        column('winrate', 'Винрейт', 'percent'),
        column('popularity_pct', 'Популярность', 'percent'),
        column('top_deck_win_rate', 'Лучшая колода', 'percent'),
        column('games', 'Игры', 'number'),
        column('decks', 'Сборок', 'number'),
      ],
      rows,
      total: 242,
      summary: [
        date,
        games(sum(rows, 'games')),
        count('Архетипов', 242),
        { key: 'with_decks', label: 'Со сборками', value: 199, type: 'number' },
      ],
    };
  },
  // Real row shape of /v1/constructed/decks (panel/lib/analytics.php, analytics_deck_rows): the libraries carry no games,
  // metastats has a win rate but no format, so the empty columns are the panel's to hide.
  decks: search => {
    const sources = [
      ['hearthstone_decks', 'Hearthstone-Decks'],
      ['metastats_decks', 'MetaStats'],
      ['vicious_syndicate_radars', 'Vicious Syndicate'],
    ];
    const formats = ['Стандарт', 'Вольный'];
    const classRu = [
      'Рыцарь смерти',
      'Охотник на демонов',
      'Друид',
      'Охотник',
      'Маг',
      'Паладин',
      'Жрец',
      'Разбойник',
      'Шаман',
      'Чернокнижник',
      'Воин',
    ];
    // Mirror of ANALYTICS_DECK_SOURCE_NO_FIELDS in panel/lib/analytics.php: the library filter decides the columns.
    const noFields = {
      hearthstone_decks: ['win_rate'],
      metastats_decks: ['format_label', 'url'],
      vicious_syndicate_radars: ['win_rate'],
    };
    const wanted = search.get('source_id');
    const all = make(812, 14, (i, r) => {
      // MetaStats appears only from the 51st deck: the first two pages hold no win rate at all, and the
      // last page of the whole list has no link, so a column set decided by one page would jump (#200).
      const [source, label] = i < 50 ? sources[(i % 2) * 2] : sources[i % sources.length];
      const metastats = source === 'metastats_decks';
      return {
        id: 7000 + i,
        source_id: source,
        archetype: `${words[i % words.length]} ${classes[(i * 3) % classes.length]}`,
        class: classes[(i * 3) % classes.length].replace(' ', ''),
        class_label: classRu[(i * 3) % classes.length],
        format_label: metastats ? '' : formats[i % 2],
        score: metastats ? `${90 + (i % 40)} games` : `${8 + (i % 7)}-${3 + (i % 4)}`,
        win_rate: metastats ? round(49 + r() * 4) : null,
        source_label: label,
        added_at: `2026-1${i % 2}-0${1 + (i % 9)}T16:03:19+00:00`,
        url: metastats || i >= 75 ? '' : `https://example.com/deck/${i + 1}`,
        deck_code: i === 0 ? deckCode : `AAECAQcC${String(i).padStart(4, '0')}FIXTURE+/=`,
      };
    });
    const rows = wanted ? all.filter(row => row.source_id === wanted) : all;
    return {
      columns: [
        ...[
          column('archetype', 'Колода'),
          column('class_label', 'Класс'),
          column('format_label', 'Формат'),
          column('score', 'Победы–поражения'),
          column('win_rate', 'Винрейт', 'percent'),
          column('source_label', 'Источник'),
          column('added_at', 'Добавлена', 'date'),
          column('url', 'Ссылка', 'link'),
          column('deck_code', 'Код', 'deck_code'),
        ].filter(item => !(noFields[wanted] ?? []).includes(item.key)),
      ],
      rows,
      total: rows.length,
      summary: [date, { key: 'rows', label: 'Колод', value: rows.length, type: 'number' }],
    };
  },
  bg_heroes: () => {
    const rows = make(116, 15, (i, r) => ({
      name: `Герой ${i + 1}`,
      tier: ['A', 'B', 'C', 'D'][i % 4],
      image_url: `https://art.hearthstonejson.com/v1/256x/BG_FIXTURE_HERO_${i + 1}.jpg`,
      first_place: 18.85441527446301 - i * 0.021 + r() * 0.01,
      pick_rate_value: round(59.56 - i * 0.4),
      avg_placement: round(3.9 + i * 0.012, 2),
      games: Math.round(900 - i * 4),
    }));
    return {
      columns: [
        column('name', 'Герой'),
        column('first_place', 'Первое место', 'percent'),
        column('pick_rate_value', 'Выбор', 'percent'),
        column('avg_placement', 'Среднее место', 'number'),
        column('games', 'Игры', 'number'),
      ],
      rows,
      total: 116,
      summary: [date, games(sum(rows, 'games')), count('Героев', 116)],
      options: { mode: ['solo', 'duos'], rating: ['100', '50', '25', '10', '1'] },
    };
  },
  bg_minions: () => ({
    columns: [
      column('image_url', 'Карта', 'image'),
      column('name', 'Существо'),
      column('tavern_tier', 'Таверна', 'number'),
      column('popularity', 'Популярность', 'percent'),
      column('combat_winrate', 'Винрейт боя', 'percent'),
      column('impact', 'Влияние', 'number'),
      column('avg_placement_with', 'Среднее место', 'number'),
      column('games_with_minion', 'Игры', 'number'),
    ],
    rows: make(250, 16, (i, r) => ({
      name: `${minions[i % minions.length]} ${1 + Math.floor(i / minions.length)}`,
      image_url: `https://api.kolodahearthstone.com/uploads/framed/BG_FIXTURE_${i + 1}.png`,
      tavern_tier: 1 + (i % 6),
      popularity: i % 9 === 4 ? null : (7.98 - i * 0.03).toFixed(2) + '%',
      combat_winrate: (57.7 - i * 0.05).toFixed(2) + '%',
      impact: round(-0.07 + r() * 0.2),
      avg_placement_with: round(4.42 - r() * 0.3),
      games_with_minion: Math.round(13452 - i * 40),
    })),
    total: 250,
    summary: [date, { key: 'rows', label: 'Существ', value: 250, type: 'number' }],
  }),
  arena: () => {
    const rows = classes.map((name, i) => ({
      class_name: name,
      win_rate: round(52.6 - i * 0.2),
      pick_rate: round(80.58 - i * 3.1),
      pct_7_plus: round(9.45 - i * 0.2),
      games: 90000 - i * 3000,
    }));
    return {
      columns: [
        column('class_name', 'Класс'),
        column('win_rate', 'Винрейт', 'percent'),
        column('pick_rate', 'Выбор', 'percent'),
        column('pct_7_plus', '7+ побед', 'percent'),
        column('games', 'Игры', 'number'),
      ],
      rows,
      total: rows.length,
      summary: [date, count('Классов', rows.length)],
    };
  },
  // Both card tables mirror the live answers of /analytics.php (columns, value shapes, long Russian names), so
  // a width regression shows here and not only on production data (#200).
  arena_cards: () => ({
    columns: [
      column('image_url', 'Арт', 'image'),
      column('name', 'Карта'),
      column('cardClass', 'Класс'),
      column('tier', 'Тир', 'status'),
      column('win_rate', 'Винрейт', 'percent'),
      column('pick_rate', 'Выбор', 'percent'),
      column('drawn_winrate', 'При доборе', 'percent'),
      column('mulligan_winrate', 'После муллигана', 'percent'),
      column('times_played', 'Игры', 'number'),
      column('card_id', 'ID карты', 'code'),
    ],
    rows: make(1152, 17, (i, r) => ({
      image_url: `https://art.hearthstonejson.com/v1/render/latest/ruRU/256x/ARENA_FIXTURE_${i + 1}.png`,
      name: longCardNames[i % longCardNames.length],
      cardClass: i % 5 === 0 ? 'NEUTRAL' : classes[i % classes.length].toUpperCase().replace(' ', ''),
      tier: ['S', 'A', 'B', 'C'][i % 4],
      win_rate: round(71.93 - i * 0.03),
      pick_rate: i % 3 ? null : (14.5 - i * 0.01).toFixed(1) + '%',
      drawn_winrate: (70.2 - i * 0.02).toFixed(1) + '%',
      mulligan_winrate: i % 8 === 5 ? '100.0%' : (68.8 + r() * 12).toFixed(1) + '%',
      times_played: Math.round(4000 - i),
      card_id: `ARENA_FIXTURE_${String(i + 1).padStart(3, '0')}`,
    })),
    total: 1152,
    summary: [date, { key: 'rows', label: 'Карт', value: 1152, type: 'number' }],
    options: { arena_source: ['hsreplay', 'firestone', 'underground'] },
  }),
  // Answers like the old PHP: no keyed summary, so the panel counts the KPI itself.
  constructed_cards: () => ({
    columns: [
      column('image_url', 'Арт', 'image'),
      column('name', 'Карта'),
      column('cardClass', 'Класс'),
      column('cost', 'Мана', 'number'),
      column('deck_winrate', 'Винрейт колод', 'percent'),
      column('deck_popularity', 'Популярность', 'percent'),
      column('opening_hand_winrate', 'Стартовая рука', 'percent'),
      column('keep_percentage', 'Оставляют', 'percent'),
      column('winrate_when_drawn', 'При доборе', 'percent'),
      column('times_played', 'Игры', 'number'),
      column('card_id', 'ID карты', 'code'),
    ],
    rows: make(1281, 18, (i, r) => ({
      image_url: `https://art.hearthstonejson.com/v1/render/latest/ruRU/256x/CONSTRUCTED_FIXTURE_${i + 1}.png`,
      name: longCardNames[i % longCardNames.length],
      cardClass: i % 4 === 0 ? 'NEUTRAL' : classes[i % classes.length].toUpperCase().replace(' ', ''),
      cost: i % 11,
      deck_winrate: (54.31 - i * 0.01).toFixed(2) + '%',
      deck_popularity: (11.5 - i * 0.005).toFixed(2) + '%',
      opening_hand_winrate: (47.68 + r() * 5).toFixed(2) + '%',
      keep_percentage: (78.11 + r() * 20).toFixed(2) + '%',
      winrate_when_drawn: (52.44 + r() * 3).toFixed(2) + '%',
      times_played: Math.round(31000 - i * 20),
      card_id: `CONSTRUCTED_FIXTURE_${String(i + 1).padStart(4, '0')}`,
    })),
    total: 1281,
    summary: [
      { label: 'Формат', value: 'standard' },
      { label: 'Записей', value: 200 },
    ],
    legacy: true,
  }),
  patches: () => ({
    columns: [
      column('patch', 'Патч'),
      column('released_at', 'Дата', 'date'),
      column('matched', 'Сопоставлено', 'number'),
    ],
    rows: make(322, 19, (i, r) => ({
      patch: `37.${Math.floor((322 - i) / 20)}.${(322 - i) % 20}`,
      released_at: new Date(Date.UTC(2026, 10, 19) - i * 86400000).toISOString(),
      matched: Math.round(r() * 40),
    })),
    total: 322,
    // As PHP writes it: unkeyed, «Показано» is the number of rows in the answer.
    summary: [
      { label: 'Показано', value: 0 },
      { label: 'Всего', value: 322 },
      { label: 'Сопоставлено', value: 200 },
    ],
  }),
  // The live shape of the `card` module (panel/lib/analytics.php, analytics_card_statistics): eleven columns.
  card: () => {
    const rows = [
      {
        dataset: 'Динамика карты',
        source: 'HSReplay',
        context: 'Стандарт · Легенда · 7 дней',
        recorded_at: '2026-12-09T17:01:26+00:00',
        popularity: '11.50%',
        winrate: 53.4,
        avg_placement: null,
        impact: null,
        games: 12345,
        card_id: 'FIXTURE_CARD_001',
        dbf_id: '64485',
      },
      {
        dataset: 'Арена',
        source: 'Firestone',
        context: 'S · Хранительница Времени из Бесконечности',
        recorded_at: '2026-12-09T17:01:26+00:00',
        popularity: null,
        winrate: 51.7,
        avg_placement: null,
        impact: null,
        games: 6345,
        card_id: 'FIXTURE_CARD_001',
        dbf_id: '64485',
      },
      {
        dataset: 'BG герой',
        source: 'HSReplay',
        context: 'C · Aberrations',
        recorded_at: '2026-12-09T17:01:26+00:00',
        popularity: '32.0%',
        winrate: null,
        avg_placement: 4.39,
        impact: null,
        games: null,
        card_id: 'TB_BaconShop_HERO_91',
        dbf_id: '64485',
      },
    ];
    return {
      columns: [
        column('dataset', 'Набор'),
        column('source', 'Источник'),
        column('context', 'Контекст'),
        column('recorded_at', 'Срез', 'date'),
        column('popularity', 'Популярность / выбор', 'percent'),
        column('winrate', 'Винрейт', 'percent'),
        column('avg_placement', 'Среднее место', 'number'),
        column('impact', 'Влияние', 'number'),
        column('games', 'Игры', 'number'),
        column('card_id', 'ID карты', 'code'),
        column('dbf_id', 'Код DBF', 'code'),
      ],
      rows,
      total: rows.length,
      summary: [{ label: 'Записей', value: rows.length }],
      legacy: true,
    };
  },
};

// Where PHP applies `offset` (panel/tests/analytics_cli.php, offset 0 vs 25): the others slice the first
// `limit` rows (analytics_filter_rows) and ignore it.
const appliesOffset = ['archetypes', 'hsguru_archetypes', 'decks', 'arena', 'patches'];
// PHP counts what it was given for these (`count($rows)`), the other modules pass the real total.
const countsShownRows = ['hsguru_archetypes'];

/**
 * The answer of one module for the given query: filtered by `q`, cut like PHP (`limit`, and `offset` only
 * where PHP uses it). The summary is computed from the returned rows, as `analytics_statistics_summary`
 * does, so a panel that trusts it on a page shows the same wrong numbers PHP would give.
 */
export function moduleAnswer(module, definition, search) {
  const build = modules[module];
  if (!build) return null;
  const built = build(search);
  const needle = (search.get('q') || '').trim().toLowerCase();
  let rows = built.rows;
  if (needle)
    rows = rows.filter(row =>
      String(row.name ?? row.archetype ?? row.title ?? '')
        .toLowerCase()
        .includes(needle),
    );
  const total = needle ? rows.length : built.total;
  const limit = Math.min(
    Number(search.get('limit')) || definition.params.limit?.default || rows.length,
    definition.params.limit?.max || rows.length,
  );
  const offset =
    definition.params.offset && appliesOffset.includes(module)
      ? Math.max(0, Number(search.get('offset')) || 0)
      : 0;
  const shown = rows.slice(offset, offset + limit);
  const options = { ...built.options };
  for (const [name, rule] of Object.entries(definition.params))
    if (rule.type === 'enum' && !options[name]) options[name] = rule.values;
  const summary = built.summary.map(item => {
    if (item.key === 'games') return { ...item, value: sum(shown, 'games') };
    if (item.key === 'with_decks') return { ...item, value: shown.length };
    if (item.key === 'rows' && countsShownRows.includes(module)) return { ...item, value: shown.length };
    if (item.label === 'Показано') return { ...item, value: shown.length };
    return item;
  });
  return { ...built, rows: shown, total, options, summary };
}
