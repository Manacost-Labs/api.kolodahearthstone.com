# HS Data admin UI

## Purpose

`api.kolodahearthstone.com` is an operational catalogue for Hearthstone data. Its UI is
optimized for fast scanning and maintenance rather than for public browsing.
The interface is the Next.js application in [`panel-next`](../../panel-next/README.md).
The former server-rendered PHP view (`index.php`, `partials/`, its CSS and DOM
scripts) has been retired; PHP now provides only authentication, the JSON
adapters behind `/api/panel` and the public REST API.

The trinket catalogue has a dedicated **Full art** column. The import and API
contracts are documented in `LIBRARY_FULL_ART.md`.

## Source map

- `next-data.php` + `lib/panel_data.php` + `lib/next_panel.php` — the fixed
  action allowlist, catalogue queries, filter state, validation and mutation
  budgets behind `/api/panel`. They return only the explicit JSON contract.
- `lib/card_search.php` (+ `catalog_columns_filter()` in `lib/catalog_queries.php`) —
  `card_search`: one read-only search over every catalogue section (contract
  below).
- `analytics.php` + `lib/analytics.php` — protected, read-only allowlist gateway
  to the local Hearthstone Data API. New statistics modules are registered in
  `analytics_module_registry()` and normalized before reaching the browser.
- `parser-control.php` + `lib/parser_control.php` — narrow authenticated bridge
  for the local parser control API. The browser never receives its admin token.
- `assets/parsing-reliability.js` and `assets/parser-control-view.js` — pure,
  dependency-free view models. `panel-next` copies them into `lib/vendor/`
  during `prebuild`; the same logic is exercised in Node tests.
- `auth/` + `lib/auth.php` — GitHub sign-in limited to `Zulut30`. A retired
  `/index.php?…` return address is rewritten to the Next.js root `/?…`.
- `api/index.php` — public API; it is not coupled to the admin presentation.

These three PHP adapters are reachable only through the private
`127.0.0.1:18769` listener used by the Next.js server.

## Interaction contracts

- Filters use URL query parameters and stay shareable/bookmarkable.
- **Card search across sections (`card_search`, E26 R3).**
  `GET /api/panel?view=panel&action=card_search&q=<text>&limit=<1..10, default 5>`
  → `next-data.php?action=card_search` (GET only, signed-in, read-only). It looks
  in every section of the catalogue (Battlegrounds creatures, heroes, hero skins,
  pets, coins, timewarped, Standard/Wild and the five library sections) for the
  Russian/English name, `card_id` or DBF, with the same PDO bound parameters as a
  section search (`catalog_columns_filter()`; `%`, `_` typed by the user match
  themselves). 200: `{ok, query, total, sections:[{card_type, label, total,
  items:[{key, name, card_id, dbf, image}]}]}`; `card_type` is the section's
  `?card_type=` (`""` for Battlegrounds creatures), `key` is the `?card=` value
  of `cardHref()`, `total` counts the whole section, `items` holds at most
  `limit`. Sections with an exact match (whole name, `card_id` or DBF) come first,
  then the larger ones; exact matches are first inside a section. No match:
  `total: 0, sections: []`. `q` shorter than 2 characters: 400 with a Russian
  `message`; a database failure: 503 with a Russian `message`. A query is cut to
  100 characters. The client helper is `panel-next/lib/card-search.ts`; the
  Overview field (`HomeCardSearch.tsx`) and Ctrl+K use it. A contract change goes
  through a new issue, not through an edit in another PR. Deploy `panel` before
  `panel-next`, otherwise the new panel gets 405.
- Golden variants are represented inside their base-card row, but their IDs and
  DBFs are also searchable.
- The parser workspace prioritizes error/partial sources, keeps source and
  action columns sticky, and exposes schedules, published row counts and recent
  run progress without loading raw operational logs into the initial view.
- Manual parser runs require GitHub authentication, a same-origin CSRF token,
  an application-level rate budget and an explicit confirmation dialog.
- The “Обзор и мета” workspace opens with the complete source registry. It shows
  the effective state, dataset availability, last update and calculated age for
  every source returned by `/demo/overview`.
- The overview loads `/v1/system/parsing-reliability` independently. Its primary
  percentage is full fresh publication; data availability (including LKG) and
  accepted freshness are separate metrics. Provisional, LKG, failed and timed
  out outcomes remain visible as counts. Internally consistent `collecting`
  windows are visible as an explicitly preliminary slice; only a complete
  `observed` window is labelled as observed. The default view is the latest 24h
  window. The current scope covers observed scraper and dedicated-pipeline
  attempts, but missing scheduled pipeline windows remain undetectable until the
  schedule ledger is complete. Missing, malformed, inconsistent, or legacy
  estimated telemetry renders as “Накапливаем статистику” and never falls back
  to a synthetic 100%.
- Every reliability window also shows verified extraction completeness as a
  separate SLO: fresh responses normalized without unexplained loss, the 99%
  target, instrumented/catalog source rollout, observed instrumented cohort,
  tracked-attempt coverage, and complete/incomplete/unknown states. The weighted
  attempt rate is separate from source-target attainment, the unweighted macro
  rate (unobserved instrumented sources contribute zero), and the worst observed
  source. All three coverage gates must reach 99%, at least 99% of instrumented
  sources must individually meet the target, and the parent window must be
  `observed` before the objective can become `met`; a measured macro-gate failure
  is `miss`. This evidence covers the received upstream response through
  normalization; upstream catalog completeness still depends on its baseline or
  reported totals and is not proven for every source. Missing or contradictory
  telemetry renders as “Недостаточно наблюдений”, never as 100%.
- Statistics tabs load on demand and preserve `stats`, `stats_q`,
  `stats_format`, `stats_rank`, and `stats_period` in the URL.
- Card rows link to `stats=card` using the English card name. The card module
  combines ranked trends with Battlegrounds minion and hero matches.
- Card inspector → “История изменений” opens on a change feed: dates
  (`dd.mm.yyyy`, as recorded), newest first, and under each date what changed in
  Russian: “Атака: 3 → 4”, “Текст изменён” (before and after as plain text, no
  `<b>`, `[x]`, `$`, `#`, `{0}`), “Новая картинка” (the archived “До” and
  “После” pictures), “Карта появилась в каталоге”, “Удалена из каталога”. Field
  names come from `historyFieldLabel` (`lib/card-history.ts`), unlisted fields
  fall back to `fieldLabel`. Service fields (`local_*` mirrors of images,
  `source_hash`, polling timestamps, raw payload) are not changes and never
  reach the feed. One saved version reads “Изменений не было с <дата начала
  записи>” (`coverage.first_observed_at`), without selects. “Показать ещё”
  loads the next page; a load error shows “Повторить”. The two-version
  comparison is behind “Сравнить версии”: the “До”/“После” lists, the
  “Только изменения данных” switch (on by default; off shows every loaded
  version and field) and the changes table. The comparison pictures are the
  archive of the version's own `image_url`; the local mirror
  (`local_image_url`) is only a fallback, because at the moment of a change it
  still points to the old file. The pictures load with high priority behind a
  skeleton of their final size. For Battlegrounds cards the history source
  (catalog snapshots or the old log) is kept.
- Card inspector text follows the game: `<b>` is bold, `<i>` italic, `\n` a
  line break; `[x]`, `$N` and `#N` markers are reduced to the number, `_` is a
  non-breaking space, `{0}` shows as `X`, unknown tags are dropped. `@`
  separates variants of the text (base text, then in-hand hints such as
  “(3 left!)”); only the first non-empty variant is shown. Plural forms
  `|4(ход,хода,ходов)` resolve to the form for the number written before them.
  The text is built from React elements; markup from data is never inserted
  into the DOM.
- Card inspector, tab “Карточка”, is split into groups: “Основное” (type, class,
  rarity, set, formats, pool), “Параметры” (cost, attack, health, armor,
  durability, tier), “Текст” (text, flavor, keywords), “Идентификаторы” (“ID карты”,
  “Код DBF”, golden version, with a copy button) and “Ещё” (artist, Wiki, updated).
  The “История изменений” tab is `&tab=history` in the address (replaceState; unknown
  value means “Карточка”); the window keeps one height on both tabs; dates are the shared `Time`.
  Sets, keywords, spell schools, types and tribes read in Russian
  (`lib/card-labels.ts`, `lib/format.ts`); engine tags (`TRIGGER_VISUAL`, `AURA`)
  are dropped, and a code the dictionaries do not know is never a badge: it is
  listed under “Идентификаторы” as “… (код)”. Flavor goes through the same
  parser as the text. “Все поля” (always open, no collapsed block) shows every
  column with a Russian label and a value without tags or markers; JSON blobs
  and service columns (`local_*`, `*_hash`, `referenced_tags_json`) stay in the
  “JSON API” tab.
- Card gallery (card inspector, `lib/card-media.ts` + `components/CardMedia.tsx`):
  the picture of a card is a big stage plus a strip of thumbnails, one per art
  the record has: the render in the chosen language (“Рендер · EN”, first), “Обычная”,
  “Полный арт”, “Горизонтальный арт”, “Золотая”, “Сигнатурная”, “Бриллиантовая”
  and the animated ones (“… · анимация”). A link that several columns hold is
  shown once; a card with a single picture has no strip. Only the chosen art
  and the thumbnails are loaded (thumbnails are lazy); a clip is a `<video
  controls muted preload="none">` with the still frame of its version as
  `poster` and never autoplays. The strip is a radio group (`role=radio`): arrows,
  Home and End choose an art and keep the focus in the strip, while the same arrows
  outside it still page through the cards. “Открыть крупно” opens the chosen art
  in a second dialog where the arrows page through the arts and Escape closes only
  that dialog. The chosen version is kept while paging through cards.
- Card language (catalogue and inspector): the “Язык карт” switch (RU · EN · PL
  · ES; accessible names “Русский”, “Английский”, “Польский”, “Испанский”)
  changes only card data: name, text, flavor and the render. The choice is
  `?lang=en|pl|es` (Russian is the default and has no parameter), written with
  `history.replaceState` (no navigation, no history entry) and kept by filters,
  pages, views, search, reset and `?card=`. The preference is saved in
  `localStorage['hs_card_lang']` (blocked storage means Russian, no errors): URL
  first, then the saved choice, then Russian; a shared `?lang=` link does not
  overwrite it, a choice in the switch does; an unknown value is dropped. Russian
  is the panel's own data and makes no requests. en/pl/es come from the public
  `GET /api/v1/card-catalog/{card_id}?locale=enUS|plPL|esES` (by
  `/dbf/{dbf}` when the row has no card id, and once more by DBF after a 404 on
  the card id), `credentials: 'omit'`, at most 6 requests at once, one per card,
  an in-tab cache, cancellation when the page or language changes, a 10 s
  timeout, a single retry of a 429 after its `Retry-After` (seconds or an
  HTTP-date, at most 5 s; 1.5 s without one). An answer without a translation
  (`fallback: true`) shows English with the note “Нет перевода на … — показан
  английский”; a card the catalogue does not know shows the panel data with
  “Нет в каталоге карт — показаны данные панели”; a network error, 5xx, timeout
  or an invalid answer shows the panel data and one line “Не удалось загрузить
  перевод для N карт” with “Повторить” (only the failed requests are repeated).
  `localized.render_url`, when valid, leads the images of the normal version.
  Plural forms `|4(…)` follow the language of the text: pl and ru differ
  (21 is the first form in ru, the third in pl); en and es have two forms.
- Card language everywhere (E25 S14): the choice is also the cookie
  `hs_card_lang` (`Path=/`, one year; Russian deletes it and the storage key),
  next to `localStorage`. A catalogue address without `lang` (`app/page.tsx`) is
  redirected by the server to the address with the saved language, together with
  the saved view, so the address never changes after load. An address with
  `lang` (even an unknown one) is never redirected; an unknown value is Russian
  and is dropped. While a translation loads, a name is a shimmer
  (`NamePending`), never the Russian name; a failed or missing translation keeps
  the panel name with its mark (and “Повторить”). Menu and Ctrl+K catalogue links
  carry the language of the address, else the saved one (`useLinkLang`, read-only:
  statistics pages keep no `lang`); Ctrl+K shows the name in that language when
  its translation is loaded and opens the card with the same `lang`.
- Every statistics row has “Подробнее”. The keyboard-accessible drawer exposes
  every scalar and nested source field, including all HSGuru decks and all BG
  combat rounds; raw JSON remains available for integration/debugging.
- Battlegrounds heroes use square HearthstoneJSON portrait art. Battlegrounds
  minions use the verified local card renders. Failed images keep a stable
  placeholder and are counted in the result metadata.

## Navigation and page states

- `/` without `action` and without catalogue parameters opens the overview
  («Обзор»: four mode cards, «Сбор данных» and «Каталог карт»), not the card catalogue. The catalogue is any link
  with `action=list` (canonical form `/?action=list…`) or with one of its
  parameters (`card_type`, `q`, `card`, `view`, `page`, `per_page`, `tier`,
  `creature_type`, `pool`, `duos`, `constructed_format`, `rarity`, `media`); the
  `hs_catalog_view` redirect applies to the catalogue only.
  The catalogue list (`action=list`) takes `sort` and `dir` (`asc`|`desc`) and orders the whole section by one column of its
  table: `panel/lib/catalog_sort.php` maps the `sort` key to a fixed SQL expression per section (a whitelist, never the request
  text; an unknown key or a non-string keeps the section's own order), `dir` becomes the literal `ASC`/`DESC`, and empty values
  (`NULL`, and an empty string in a text column) come last in both directions. The panel keeps the choice in the address as
  `rows_sort` and `rows_dir` and sends it as `sort`/`dir`. `panel/tests/catalog_sort_test.php` covers the whitelist, the quote in
  `sort` and the shared key list (`panel/tests/fixtures/catalog-sort-keys.json`).
  On the overview every line of «Требуют внимания» carries the reason and the age of the failure
  (`panel-next/lib/source-reason.ts`); more than three such sources of one site collapse into one group line;
  a link «Запуски» sits beside «Все источники». Mode tiles name their slice and columns and warn about stale data
  or the reserve (`panel-next/lib/freshness.ts`, threshold `stale_after_hours` of the source). An unknown cost or
  volume reads «нет данных» with a reason and a link, never `0`. The brand in the
  header leads to the overview.
- The sidebar has four groups, all in Russian: **Статистика** (Обзор,
  «Стандарт и Вольный», «Статистика БГ», «Арена», «Карты», «Патчи»), **Каталог
  карт** (the categories, the Battlegrounds one is «Карты БГ (редактор)»; unfolded only on catalogue pages), **Источники данных**
  (one item) and **Настройки** (API-токены, Переводы Wiki). Any statistics mode,
  the catalogue and «Источники данных» are at most two clicks from `/`. The
  breadcrumb and Ctrl+K use the same names, no two menu items share one (Ctrl+K
  lists «Обзор», «Источники данных» and its tabs «Список источников», «Расходы»,
  «Запуски», «API-токены», «Переводы Wiki», «Каталог карт» and the categories). In the card editor the breadcrumb
  links back to the catalogue address the editor was opened from.
- «Источники данных» is one page, `/?action=sources`, with the tabs
  `tab=list` (default, «Все источники»: the old registry `overview`), `costs`
  («Расходы»: the old `providers`) and `runs` («Запуски»: the old parsers page).
  Old addresses redirect with their parameters kept: `?action=parsers…` →
  `?action=sources&tab=runs…`; `?action=analytics&stats=overview…` →
  `?action=sources…`; `?action=analytics&stats=providers…` →
  `?action=sources&tab=costs…` (`lib/navigation.ts`, `legacySourcesRedirect`).
  The page is the async server component `components/sources/SourcesPage.tsx`
  (takes the query string, loads its own data); `app/page.tsx` only calls it.
  The one `h1` of the list is «Источники» (E26 #237); on the other tabs it is
  the name of the tab («Расходы», «Запуски»); the older pages inside the
  tabs keep their description and «Обновить»; they render no heading of their
  own (`Analytics` gets `embedded`, `Parsers` has none).
- «Расходы» (E26 S4 #238, `components/ProviderUsage.tsx`): without usage the
  module `providers` answers `provider_usage.available = false` with a reason
  code in `error_code` (`not_configured`, `forbidden`, `no_response`,
  `http_error`, `unknown`), `summary` values «—», no rows and `meta.stale =
  false` (this is not a fallback copy). The page shows ONE banner «Расходы и
  объём пока не считаются: <причина>. Что сделать: <действие>.»
  (`usageUnavailableNotice` in `lib/provider-usage.ts`, no secrets and no words
  «служебный токен») and no «Актуальный набор»/«Резервные данные» badge.
  With usage, a figure the API did not send is `null` and reads «—»; a real
  zero stays `0` / `0 Б` / `$0.00` (`analytics_provider_figures`; the source
  list keeps the zero defaults of `analytics_provider_stats`). The filter
  «Источник» is labelled, has the hint «id источника из списка, например
  hsreplay_…» and completes the ids of the ledger. In «Запуски»
  the initiator reads «Автоматически» / «Вручную» / the user's name
  (`lib/run-initiator.ts`); the raw values stay in «Детали». The check is
  `tests/costs-browser.mjs` (fixture modes `/test/usage?mode=on|off|sparse`).
  The one `h1` of the list is «Источники» (E26 #237); on the other tabs it is
  the name of the tab («Расходы», «Запуски»), the same words as the menu and the
  breadcrumb; the older pages inside the tabs keep their description and
  «Обновить», their own heading is hidden.
- The list «Источники» (`components/sources/SourcesList.tsx`, `SourcesGroup.tsx`,
  rules in `lib/sources-view.ts`) answers «что сломалось и насколько давно»
  (E26 #237). It shows the module `sources` and starts with **only the sources
  that need attention** (neither «Работает» nor «Отключён», the same number as
  the KPI «Требуют внимания»): the button «Показать все N» (N is the module's
  count) opens the rest. The address keeps the view: no status = the default
  view; `rows=all` (or `status=all`) = all sources; `rows=attention` and
  `status=<key>` still work; «Назад» returns from «все» to the problems. A link
  to something specific (`source=<id>`, `rows_q`/`q`, `site`) without a status
  lists all statuses, so a working source found by search or Ctrl+K is not
  hidden. Other filters live in the address too: `rows_q` (search over title,
  site, section, description, schedule), `site=<id or name>`, `source=<source_id>`
  (exact filter: one row and its details open at once, the id is never shown),
  `sort=cost|storage|fresh` (default: worst status first); «Сбросить» returns to
  the default view. The totals row has the four counts (they are filters too);
  money and volume KPI, the volume parts and the collectors outside the registry
  are in the folded block «Расход и объём данных», shown only when accounting
  works. Sources are grouped by site; the header of a group is a button
  (`aria-expanded`) with the number of the site's sources, how many need
  attention, the oldest last success, cost and volume of the site; groups with a
  problem are open, the others folded. A row shows the title, the section, the
  status badge (words `status_label`, colour only `tone` of the module) with the
  **reason** from `lib/source-reason.ts` («не обновлялось 9 дн. · норма — раз в
  30 ч», the same text as the Overview), the last success (`<Time>`), the
  schedule and, when counted, 30-day cost and stored volume. Unknown numbers are
  «нет данных» / «—», never `$0.00`, `0` or `0 Б`; a source that did nothing reads
  «нет запросов», one with requests that cost nothing «без расхода». A column
  nobody has a number for (no accounting) is not drawn. When accounting is
  missing the page has **one** banner built from `warnings` and the unmeasured
  volume parts: «Расходы и объём пока не считаются: <причина>. Что сделать: …».
  On a phone (390 px) the four counts are one row, the filters fold behind
  «Фильтры» and the list starts on the first screen. The title opens a drawer
  with the site and page links, freshness («Устареет через…»), last run duration,
  all numbers and the links «Расходы по источнику» (`tab=costs&source_id=…`) and
  «Запуски». Raw ids and status keys are never visible text. Browser scenario:
  `panel-next/tests/sources-browser.mjs` (fixtures `PANEL_FIXTURE_SOURCES=audit-219`
  and `audit-219,usage-off`, or `PANEL_FIXTURE_ANALYTICS=live`).
- Statistics modules are placed by `panel-next/lib/stats-sections.ts`: group,
  order and short tab names. A group page shows Valyro `Tabs` with only the
  modules of that group (groups with one module have no tabs). The modules
  `overview`, `providers` and the future `sources` belong to «Источники данных»
  and are in no statistics group and not in «Прочее». A registry module the
  map does not know lands in the «Прочее» group (menu item and tabs appear on
  their own), so it is never lost; `tests/stats-sections.test.ts` covers this.
  `/?action=analytics` without `stats` opens the overview; old
  `/?action=analytics&stats=<key>` links keep working. The page heading stays
  the registry title of the module.
- Meta view (`panel-next/components/stats/MetaView.tsx`, registered in
  `ModuleView.tsx` for `meta` and `hsguru_archetypes`): between the KPI row and
  the table, a «Топ-10 по доле» list (class icon, Russian name with the English
  one below, share bar, share, win rate, games) and a «Доля × винрейт» bubble
  chart (Valyro `ScatterChart`: one series per class, point size = games, the
  tooltip names archetype, share, win rate and games; the sr-only
  `ChartDataTable` is the table alternative). The date of the data comes from
  the `data_as_of` KPI. Class: `class_name` from the module (#104), fallback the
  ending of the name (`lib/archetypes.ts`, `normalizeClass` reads `Death Knight`,
  `DEATHKNIGHT`, `DK`). Russian names: `lib/vendor/archetype-labels-ru.json`,
  a committed export of HearthPulse's archetype table (edited in place; the
  Balance Radar copy was removed with the radar, #228); a name missing there stays English. Every
  `archetype` field (`Value` in `components/ui.tsx` → `ArchetypeName.tsx`: the
  table column of meta, HSGuru archetypes and decks, and the details) shows the
  class icon, the Russian name and the English one below. Icons:
  `assets/class-icons/` (HearthPulse class art, see the README there), imported by
  `components/class-icons.ts` so they are served under `/_next/static/media/`
  (nginx sends only `/`, `/api/panel` and `/_next/` to panel-next; `public/` files 404). The
  chart colours per class are `--meta-class-*` in `stats/meta-view.css` (≥ 3:1
  against the card in both themes).
- Battlegrounds and Arena views (#109, `components/stats/BattlegroundsView.tsx`,
  `ArenaView.tsx`, registered in `ModuleView.tsx` for `bg_heroes`,
  `bg_minions` and `arena`; styles `battlegrounds-view.css`, `arena-view.css`).
  Heroes: «Топ-10 по выбору» (portrait from `image_url`, name, tier, share bar,
  pick rate, average place, the date of the data from the `data_as_of` KPI) and
  a bubble chart «Выбор × среднее место» (one series per tier, size = games).
  Minions: «Топ-12 по популярности» as cards (framed card art, tavern tier chip
  on the art, popularity, combat win rate, average place) and tier counters in
  the header. Arena: win rate of every class as columns around the 50 % line
  (up is green, down is red, the line sits where the data puts it; on a phone
  they turn into rows), with `ClassIcon`, the same art as in the meta; the class
  comes from `class_slug` (#108). Art tiles never show an empty square: the
  name (and the tavern tier) stays under the picture while the file loads and
  when it is missing (`ArtTile`; the table's `Thumb` is unchanged). Empty or
  non-numeric rows are skipped; with no rows the view renders nothing. Tier and
  chip colours are scoped tokens in the CSS files (≥ 3:1 in both themes).
- Statistics filters (`panel-next/components/stats/`): one card above the KPI
  row. Every enum parameter, and a token parameter that the answer carries
  `options` for (the meta period, with the current patch), is a Valyro `Select`
  with Russian wording from `lib/format.ts` (`optionLabel`: «24 часа»,
  «Патч 37.0.2», «Легенда», «Алмаз 4–1», «Стандарт»); lists apply at once,
  typed fields on Enter or blur, the search `q` is one field. There is no
  «Применить», and `limit` / `offset` are never fields: only `decks` and
  `patches` page on the server (`serverPagedModules` in `lib/analytics-query.ts`:
  PHP applies `offset` there and the real total exceeds the `limit` maximum):
  25 rows a page (the table's own page size), a Valyro `Pagination`
  («1–25 из 812»), the `page` URL parameter turned into `limit` and `offset`.
  Every other module asks for its largest `limit`, never for `offset`, and the table pages on the
  client (`bg_minions` and `bg_heroes` do apply `offset` in PHP, the panel just
  does not send it); when the total is larger than the rows, a note says «Показаны первые
  N из T». `bg_minions` and `bg_heroes` (solo) count `total` and the KPI after the
  search `q` and before `limit`, so a search for «Imp» shows 3, not the size of
  the catalog (they now also apply `offset`, but the panel still does not send it). «Сбросить» shows only when a filter or the page differs from the
  defaults. A module with a required filter and no value («Статистика карты»)
  shows the field and a «Выберите карту» hint instead of the KPI and table.
  `components/stats/ModuleView.tsx` is the empty slot for a module's own view.
- Load failure and freshness (E26 S6a, #240). A module that does not load (502, no
  answer) is shown inside its data block as one line «Не удалось загрузить: <reason>»
  with a «Повторить» button beside it (a soft refresh, no page reload); there is no
  KPI row, no freshness badge and no «Измените фильтры» hint, and the heading, the
  tabs and the filters keep their place. An empty result without a failure keeps «По этим
  условиям данных нет». The same component serves «Расходы». Freshness is the
  note of the Overview tile (`freshnessNote`): nothing is shown for fresh data;
  older than the source's `stale_after_hours` reads «данные N-дневной давности»,
  `meta.stale` (older than the API's own threshold) reads «данные устарели», and
  «источник на резерве» is only for `meta.stale_cache` (the service did not answer
  and a saved copy is shown). «Данные на» is a `<Time>`. A paged table says its count once, in the pager («1–25 из 3 082»).
- «Колоды» (`decks`, `analytics_deck_rows`): the deck libraries
  (`hearthstone_decks`, `metastats_decks`, `vicious_syndicate_radars`) carry no
  games, and only some have a win rate, a format or a link, so the columns are Колода, Класс
  (Russian), Формат (Стандарт / Вольный), «Победы–поражения» (`score`), Винрейт, Источник
  (the site: `site_name` from `/v1/sources`, cached 60 s; without it the
  dictionary of 8 sites by the id prefix), Добавлена, Ссылка and Код. The code
  is a `deck_code` column: a «Скопировать» button (`CopyButton` with `text`)
  that announces «Скопировано» and never prints the base64. The set of columns
  is decided by the server for the WHOLE filtered result (library, class, format
  and search; `limit` and `offset` ignored), never by the rows of one page, so it
  does not change while paging (E25): a column is shown iff some row of the result
  can have a value for it (`analytics_deck_visible_columns`). Fast path: the
  library rule (`analytics_deck_columns`, `ANALYTICS_DECK_SOURCE_NO_FIELDS`) for the
  chosen library, or for the libraries that have rows in the filter (a one-row
  `limit=1` request per library, `meta.count`). The win rate is checked on the
  data with `min_win_rate=0&limit=1`. A failed check keeps the column, an empty
  result keeps the header. A column that is «—» on a page while a later page has a
  value is fine. `DataTable` hides nothing (a dash in the
  spend/volume columns of «Источники» is an answer). «Открыть» never breaks into
  letters and a date breaks only between the day and the time. The filter
  «Источник» is an `enum` of the three libraries with site names
  (`optionLabels.source_id`). Module titles and descriptions in
  `analytics_module_registry()` are Russian (only site brands stay Latin;
  `analytics_model_test.php` checks it), and the `card` module shows the site
  name, not the source id.
- Numbers: `formatPercent` takes percent units as a number or as text
  (`"7.98%"`, `"58.5"`) and writes `58,5 %` (comma, U+00A0 before the sign, one
  decimal; a share between 0 and 1 % keeps two, `0,45 %`). KPI come from the
  answer's `summary` (`Данные на`, `Игр в выборке`, the count); an older PHP
  without keyed `summary` gets the date from `meta.updated_at`, the row count
  and the sum of games counted by the panel (`lib/stats-view.ts`). On a partial
  answer (a page, or the first rows of a longer selection) the count is the real
  `meta.total` and sums PHP derived from the rows it returned («Игр в выборке»,
  «Со сборками», «Показано») are not shown, so the cards never change while
  paging. Chosen
  filters are not repeated in the KPI, and «Данные на» replaces the
  «Обновлено» line. `tests/stats-browser.mjs` walks all 13 modules.
- On the source registry (`stats=overview`) long ids wrap inside their column,
  «Что загружается» keeps two lines (full text in «Подробнее»), and the seven
  columns fit 1280 and 1440 px without sideways scrolling.
- The parser page heading matches its menu item, «Источники». A planned run
  whose time has passed renders through `formatSchedule` / `ScheduleTime` as
  «просрочен на …» in the warning colour (the summary card turns warning too),
  never as «N дней назад». A delay under five minutes reads «сейчас».
- Catalogue empty results distinguish «nothing matches the query/filters»
  (with the submitted query and a reset action) from an empty category.
- The card editor groups fields into «Карта» and «Характеристики и пул», marks
  the two required fields, names the edited card under the heading and keeps
  its action row sticky: save and cancel on the left, delete on the right as an
  outlined danger button. Field names, the confirmation dialog and mutations
  are unchanged.
- «Переводы Wiki» shows the term count and missing translations, uses the same
  search field as other pages, shows an empty state when the search matches
  nothing and keeps the save row sticky. Search only hides rows; every term is
  still submitted. Save errors render as an error notice.
- The route error page shows the server `digest` («Код для логов») when Next
  provides one and offers a link back to the catalogue next to «Повторить».
- In data tables the action buttons and «Подробнее»/«Детали» links sit on the
  first text line of a top-aligned row.
- `formatSchedule` has literal boundary tests and fast-check properties
  (a future plan is never overdue, under five minutes late is «сейчас», five
  minutes or more is always «просрочен на …»). The page behaviour above is
  covered by `panel-next/tests/ux-browser.mjs` on fixtures.

## Module `sources` (inventory of data sources)

`analytics.php?module=sources` (`lib/source_inventory.php`, read-only) returns
one row per source from four Data API answers: `/v1/sources` (ttl 60, the row
skeleton), `/ops/provider-usage?days=30` (ttl 300, `by_source` requests,
failures, traffic and cost), `/ops/storage-usage` (ttl 600, stored bytes) and
`/ops/summary?since_hours=72` (ttl 300, `vulnerabilities[].last_duration_ms`).
A failure of any request except `/v1/sources` leaves its fields `null` and adds
a Russian text to `warnings` (HTTP 200); a `/v1/sources` failure is a 502.
Fields added by the API labels slice (`site_name`, `site_url`, `group_ru`,
`title_ru`, `description_ru`, `schedule_label`) fall back to the site and
category names in Russian on an older API. Parameters: `q` (text over title,
site, group, description, schedule and id), `status` (`all` or a status key),
`site` (site id or name).

Storage totals beyond `data/` (`lib/storage_summary.php`, S11 #198) are global,
not filtered by the rows. KPI `media` («Картинки и арты») comes from
`panel/var/media-usage.json`, written after each run of
`platform/scripts/index-media-assets.php` (never the S3 mount); KPI
`catalog_db` («База каталога») from `information_schema.TABLES` of the panel
schema (read-only, cached 10 minutes in `panel/var/catalog-db-usage.json`).
Both KPI carry `raw` (bytes or `null`) and `measured_at` (ISO 8601 or `null`);
without data the value is «нет замера» and nothing is added to `warnings`.
The module answer has a top-level `storage_breakdown: [{label, bytes,
measured_at}]` — pictures by folder («Картинки: …»), then the database by
section («База каталога: …»: история карт, локализации, Поля сражений,
конструкт, прочее) — empty when nothing is measured. It stays as it was;
the page reads the grouped `volume` below.

Full spend and volume (S17 #220). Three more top-level fields of the module:

- `outside_registry: {requests, failed, traffic_bytes, cost_usd, items}` —
  collectors that spend provider budget but are not in the registry
  (`/ops/provider-usage` `by_source._outside_registry`), by name. `items` come
  from the API field `unregistered` (`label_ru`; the same label merges), the
  biggest spender first: `{label, sources, requests, failed, traffic_bytes,
  cost_usd, share}` (`share` — part of `usage_totals.cost_usd`, 0..1). An old
  API without `unregistered` gives one line «Сборщики вне реестра». `null`
  when provider usage is unavailable. Not filtered by rows.
- `usage_totals: {requests, failed, traffic_bytes, cost_usd}` — `totals` of the
  provider API for the 30 days.
- `volume: {total_bytes, complete, parts, missing}` — `parts` are `media`
  («Картинки и арты», by group), `catalog` («База каталога», by section) and
  `data` («Данные API»: «Данные источников» = sum of `by_source`, then the
  shared stores of `/ops/storage-usage` by size). The items of a part add up to
  its `bytes`; `total_bytes` is the sum of the parts, `null` (and the part in
  `missing`) while one of them is not measured.

On an unfiltered view the KPI requests, traffic and cost add the
outside-registry line, so the cost KPI equals `usage_totals.cost_usd`
(rounding apart); with a filter the KPI count the shown rows only. New KPI
`storage_total` («Всего занято») = `volume.total_bytes` = `media` + `catalog_db`
+ the `/ops/storage-usage` total.

Page (`panel-next/components/sources/SourcesOutside.tsx`, `SourcesVolume.tsx`):
«Из чего состоит объём» (three parts, six biggest lines and «Ещё N» with the
sum of the rest) between the KPI and the filters; the group «Сборщики вне
реестра» after the site groups (hidden while filters are on) and the same block
under the tab «Расходы». The old generic table of the module (`?action=analytics&stats=sources`, 13
columns, scrolled sideways) is gone: that address redirects to the list, like
`overview` and `providers`. A long source id in the breakdown table of «Расходы»
wraps. `sources-browser.mjs` checks that neither the page nor a scroll
container is wider than the screen at 1280, 1440 and 390 on all three tabs.
`tests/sources-fixture-proxy.mjs` adds these fields to
the shared fixture server for `sources-browser.mjs`.

Row: `source_id` (links and filters only, never shown), `title`, `site`,
`site_name`, `site_url`, `url`, `group`, `description`, `schedule`,
`last_success_at`, `next_run_at`, `stale_after_hours`, `status`,
`status_label`, `tone`, `requests_30d`, `failed_30d`, `traffic_bytes_30d`,
`cost_usd_30d`, `storage_bytes`, `last_duration_ms` (`null` = no data; a source
without provider calls has `0`). `summary` is computed from the returned rows:
Источников, Работают, Требуют внимания, Отключены (Работают + Требуют внимания
+ Отключены = Источников), Запросов, Трафик, Расход ($) и Объём данных; the
money and size KPI carry the raw number in `raw`. One function decides the
status; conditions run in this order:

| Condition | `status` | Label | `tone` |
| --- | --- | --- | --- |
| `enabled = false` | `disabled` | Отключён | neutral |
| `freshness_state = upstream_pending` | `waiting` | Ждём публикацию у источника | info |
| `freshness_state = missing` | `missing` | Нет данных | bad |
| `freshness_state = stale` | `stale` | Устарело | warning |
| fresh data, `diagnostics.reason` is not `none` | `degraded` | Данные свежие, последний сбор с ошибкой | warning |
| `freshness_state = provisional` | `provisional` | Предварительные данные | info |
| otherwise | `ok` | Работает | good |

Tests: `php panel/tests/source_inventory_test.php` (saved answers, no network).
Fixtures for the UI: `panel-next/tests/fixtures/analytics-data.mjs` (`sources`).

## Adding a statistics module

1. Add an allowlisted path and typed query parameters to
   `analytics_module_registry()` in `lib/analytics.php`.
2. Add a normalization branch that returns `summary`, `columns`, and `rows`.
   Keep source-specific response shapes out of the browser renderer.
3. `panel-next` lists modules from `action=analytics_registry`; a module
   missing from `lib/stats-sections.ts` appears under «Прочее». Add it to a
   group there to give it a place and a short tab name. Add special filters
   in `panel-next/components/Analytics.tsx`; prefer the existing generic table.
4. Use a bounded `limit`, a short upstream timeout, and a cache TTL appropriate
   for the source. Never add a user-controlled upstream URL.

## Maintenance rules

1. In `panel-next`, text on filled controls uses `--on-accent` or `--on-bad`,
   never a literal white: the three dark themes have light accents.
   `tests/theme-contrast.test.ts` enforces 4.5:1 for every theme.
2. The Next deck-tile grid uses `auto-fill` columns of at least 256 px. Do not
   restore the shared example's fixed `min-width`; it forces sideways scrolling
   below 1500 px.
3. `panel-next/app/globals.css` defines the scales once: `--space-*`,
   `--radius-*`, `--text-*`, `--z-*`, and per-theme `--good`, `--bad`,
   `--warn`, `--info` with their `-soft` fills. Use them instead of raw px or
   colours; the contrast test covers every text/fill pair.
4. Format values only through `panel-next/lib/format.ts` (dates, relative
   times, numbers, percents, statuses, slugs, field and filter labels) and
   render them through `components/ui.tsx` (`Value`, `StatusBadge`, `Time`,
   `KpiCard`, `EmptyState`). Do not print raw ISO dates, status codes or
   slugs; the parser run history JSON is the one remaining exception.
5. Icons come from `@phosphor-icons/react` with `aria-hidden`; the control
    keeps a text label or an `aria-label`.
6. `npm run check` starts with `prettier --check` and `biome lint`. Biome is
    used instead of ESLint because `eslint-config-next` pulls a dependency with
    an unpatched high advisory and typescript-eslint cannot load TypeScript 7.
    A deliberate exception carries a `biome-ignore` comment with its reason.
7. The open catalogue record lives in `?card=<id>` (`lib/card-detail.ts`:
    `cardKey`, `matchesCard`, `cardHref`). `Catalog` writes it with
    `history.pushState`, which Next syncs into `useSearchParams` without a
    server round trip; arrows use `replaceState`, and closing goes back when
    the card was opened in this tab. Keep one inspector dialog mounted while
    flipping, or the dialog closes, reopens and drops focus. `app/page.tsx`
    strips `card` before calling PHP and resolves a card outside the current
    page with `q=<id>&per_page=150` plus an exact identifier match, because
    PHP search is a LIKE match.
8. Table columns come from `lib/catalog-columns.ts`, one list per category,
    with field names from `panel/sql/schema.mysql.sql`. A new category adds
    its columns and a case in `tests/catalog-columns.test.ts`. Do not add a
    client-side column sort: `next-data.php` has no sort parameter, and
    sorting one page of a paginated list misleads.
9. Ctrl+K is `components/CommandPalette.tsx`, a WAI-ARIA combobox with
    `aria-activedescendant`. Pages and tabs come from `lib/palette-index.ts`
    with synonyms (расход, стоимость, цена, деньги, траты → «Расходы»; запуски,
    прогоны, ошибки → «Запуски»; токен, ключ → «API-токены»; case and «ё» do
    not matter, words match by their start). Cards are searched in every
    section through the shared `card_search` contract (`lib/card-search.ts`),
    three per section with the section's name under the card; Enter opens a
    single match. Fallback rows search the catalogue, BG heroes, archetypes,
    runs and sources. An empty palette opens nothing on Enter.
10. `.table-scroll` is `position: relative`, so `.sr-only` text inside cells
    scrolls with the table instead of widening the page on phones.

## Verification

Before deployment, from the repository root:

```bash
make panel-check
make platform-check
```

Then open the Next.js panel and verify the default catalogue, one filtered
result, statistics, sources and API tokens at desktop, tablet and mobile widths
with a clean browser console. Test an empty card-statistics search and a known
card such as `Fire Fly`; a golden ID such as `BG31_835_G` must still resolve to
its base-card row.
