# Каталог маршрутов Koloda Hearthstone API

Список маршрутов, параметров и требований доступа. Для форматов ответов и примеров интеграции см. [справочник API](API.md) и [руководство по подключению](INTEGRATION_GUIDE.md).

## Переводы архетипов

Единый сервис перевода названий архетипов Hearthstone для HearthPulse,
`archetype.manacost.app`, Deckview, `kolodahs.ru`, WordPress и Balance Radar.
Подробный контракт: [ARCHETYPE_TRANSLATIONS.md](ARCHETYPE_TRANSLATIONS.md).

| Метод | Path | Доступ | Назначение |
| --- | --- | --- | --- |
| GET | `/translate/archetype` | Public | Перевод по `?name=`/`?names=` или список справочника (`search`, `source`, `class_key`, `has_latin`, `only_duplicates`, `sort`, `include_map`, `ETag`) |
| POST | `/translate/archetype/batch` | Public | Пакетный перевод до 1000 названий архетипов (`names`, `mode`, `disambiguate`) |
| GET | `/translate/archetype/dictionary` | Public | Полный снимок справочника (`items`, `layered_map`, `table_map`, `stats`, `duplicates`) с сильным `ETag` |
| GET | `/translate/archetype/coverage` | `admin` | Быстрая сверка таблицы с локальными датасетами HSGuru (матчапы, мета, каталоги Стандарта и Вольного) |
| GET | `/translate/archetype/deck-code` | `admin` | Подбор кода колоды архетипа (`name`): кэш, все локальные каталоги/архивы, `hs_parses.db`, HSGuru (`legend` + `all`), похожий локальный архетип |
| GET | `/translate/archetype/suggestions` | `admin` | Подсказки перевода (`name`, `deck_code`, `limit`): улучшенный автоперевод (правила, словарь, карты HearthstoneJSON) + похожие переводы из мета-отчётов VS и статей `hs-manacost.ru` |
| POST | `/translate/archetype/items` | `admin` | Создание ручного перевода архетипа |
| PATCH | `/translate/archetype/items/{item_id}` | `admin` | Обновление перевода архетипа |
| DELETE | `/translate/archetype/items/{item_id}` | `admin` | Удаление перевода архетипа (с возможностью отката) |
| POST | `/translate/archetype/bulk-upsert` | `admin` | Атомарное пакетное добавление/обновление переводов (`dry_run`, `overwrite_manual`) |
| POST | `/translate/archetype/bulk-replace` | `admin` | Массовая замена (строка или regex, `dry_run`-превью, фильтры, атомарный откат) |
| GET | `/translate/archetype/history` | `admin` | История одиночных и массовых правок переводов |
| POST | `/translate/archetype/undo/{batch_id}` | `admin` | Атомарный откат правки или массовой операции |

## Быстрый поиск и MCP

| Метод | Path | Доступ | Назначение |
| --- | --- | --- | --- |
| GET | `/v1/search` | Public | Поиск по названиям и смыслу; `q`, `kind`, `limit`, `mode` |
| GET | `/v1/materials/{material_id}` | Public | Актуальный текст, metadata и изображения материала |
| POST | `/v1/mcp/` | Public | Streamable HTTP MCP: инструменты `search` и `fetch` |

Модель OpenRouter: `perplexity/pplx-embed-v1-0.6b`. Semantic-поиск включается
через `HS_SEARCH_ENABLED=true` после сборки индекса. По умолчанию доступен поиск
по названиям. Контракт, кэширование и инструкция включения:
[Поиск материалов и MCP](material-search-mcp.md).

## Авторизация

Публичные `GET` endpoints не требуют токена. Закрытые операции принимают:

```http
Authorization: Bearer khs_v1_<token-id>_<secret>
```

`X-API-Key` временно поддерживается для совместимости. Не отправляйте оба
заголовка с разными значениями.

| Доступ | Что разрешает |
| --- | --- |
| Public | Публичные каталоги, статистика, datasets и typed GraphQL queries |
| Любой действующий токен | `GET /v1/auth/token` |
| `database:read` | GraphQL `collections` и `records` |
| `admin` | `/admin/*`, `/ops/*`, `/health/premium` и административные маршруты `/translate/archetype/*`, кроме управления токенами |
| `tokens:manage` | Выпуск, список и отзыв API‑токенов |
| `X-Orchestrator-Key` | Только `/admin/orchestrator/*` |

## GraphQL

### Endpoint

| Метод | Path | Доступ | Назначение |
| --- | --- | --- | --- |
| POST | `/v1/graphql` | Public / `database:read` для полной базы | Канонический GraphQL endpoint |
| POST | `/v1/` | Public / `database:read` для полной базы | Deprecated GraphQL alias |

```bash
curl -fsS https://api.kolodahearthstone.com/v1/graphql \
  -H 'Content-Type: application/json' \
  --data '{"query":"query { health { status databaseConnected sourceCount latestSyncAt } }"}'
```

### Query roots

| Query | Доступ | Данные |
| --- | --- | --- |
| `health` | Public | Состояние PostgreSQL и синхронизации |
| `cards`, `card` | Public | Constructed и Battlegrounds cards |
| `battlegroundHeroes` | Public | BG‑герои, изображения, силы героев и buddies |
| `statistics` | Public | Нормализованная статистика режимов и сущностей |
| `statisticHistory` | Public | История показателей одной сущности по snapshots и патчам |
| `compareStatisticPatches` | Public | Сравнение метрик сущности между двумя патчами |
| `archetypes` | Public | Архетипы по формату, рангу и региону |
| `battlegroundMinions` | Public | BG‑существа по tier, MMR и периоду |
| `sources` | Public | Источники и состояние синхронизации |
| `search` | Public | Единый поиск карт, существ, героев, архетипов и источников |
| `datasets`, `dataset` | Public | Версии и полные snapshots datasets |
| `collections` | `database:read` | Таблицы/views, колонки и primary keys |
| `records` | `database:read` | Строки любой разрешённой PostgreSQL collection |

GraphQL pagination возвращает `items` и `pageInfo`. Максимальный `limit` —
`200`, максимальный `offset` — `100000`. Все большие коллекции возвращают
`pageInfo.nextCursor`, который передаётся в `after` для быстрой глубокой
пагинации. Ошибки находятся в `errors[].extensions.code`.

## REST v1 — Constructed, Battlegrounds и Arena

Все endpoints этого раздела публичные.

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/v1/constructed/hsguru-deck` | `archetype` (required), `format_name`, `rank` | Точные HSGuru decks архетипа |
| GET | `/v1/constructed/decks` | `class_name`, `format_name`, `source_id`, `min_win_rate`, `q`, `limit`, `offset` | Поиск колод |
| GET | `/v1/constructed/deck-radar` | `status`, `limit`, `offset` | Новые точные deckstrings из HSGuru streamer snapshots |
| GET | `/v1/constructed/balance-radar` | `format` | Радар нерфов и баффов: последний прогон ([docs](BALANCE_RADAR.md)) |
| GET | `/v1/constructed/balance-radar/runs` | `format`, `status`, `limit`, `offset` | История прогонов радара нерфов и баффов |
| GET | `/v1/constructed/balance-radar/runs/{run_id}` | — | Один прогон радара нерфов и баффов |
| GET | `/v1/constructed/balance-radar/history` | `card`, `direction`, `class`, `since`, `limit`, `offset` | История балансных патчей Blizzard с точными изменениями карт |
| GET | `/v1/constructed/balance-radar/patterns` | — | Закономерности Blizzard: пороги, типы правок, сроки патчей |
| GET | `/v1/constructed/balance-radar/backtest` | — | Бэктест радара на прошлых балансных патчах: precision/recall |
| GET | `/v1/constructed/balance-radar/confidence-history` | `format`, `ref`, `side`, `runs` | История уверенности кандидатов по прогонам для графика |
| GET | `/v1/constructed/archetypes` | `class_name`, `q`, `rank_range`, `game_type`, `limit`, `offset` | HSReplay archetypes |
| GET | `/v1/battlegrounds/heroes` | `mode`, `q`, `limit`, `offset` | BG‑герои Solo/Duos |
| GET | `/v1/battlegrounds/heroes/compositions` | `mmr` | Композиции всех BG‑героев одним ответом: игры, среднее место, распределение мест, трайбы |
| GET | `/v1/battlegrounds/heroes/stats` | `mmr`, `period`, `sort`, `limit`, `offset` | Герои HSReplay по срезу MMR/периода: тир, среднее место, топ-1, топ-4, выбор, броня, сила героя, ключевые существа, лучший состав с трайбами |
| GET | `/v1/battlegrounds/heroes/stats/slices` | — | Сохранённые срезы статистики героев и `stale` |
| GET | `/v1/battlegrounds/minions` | `q`, `tavern_tier`, `limit`, `offset` | BG‑существа |
| GET | `/v1/battlegrounds/minions/stats` | `mmr`, `period`, `tavern_tier`, `sort`, `limit`, `offset` | Полная статистика всех BG‑существ: итоги обычной и золотой версии |
| GET | `/v1/battlegrounds/minions/stats/slices` | — | Последний снимок и `stale` для каждого среза MMR/периода |
| GET | `/v1/battlegrounds/minions/{minion}/stats` | `mmr`, `period`, `composition`, `snapshot_id` | Страница существа: по ходам, позиции, покупки копий, медианы |
| GET | `/v1/battlegrounds/minions/{minion}/stats/history` | `mmr`, `period`, `limit` | История итогов существа по снимкам |
| GET | `/v1/battlegrounds/timewarped` | `mmr`, `period`, `timewarp`, `card_type`, `sort`, `limit`, `offset` | Хрономальные карты HSReplay: тир, среднее место, распределение мест, топ-1, выбор, механики и русский текст карты |
| GET | `/v1/battlegrounds/timewarped/slices` | — | Сохранённые срезы хрономальных карт, уровень данных и `stale` |
| GET | `/v1/bg/heroes` | `mode`, `q`, `limit`, `offset` | Deprecated alias BG‑героев |
| GET | `/v1/bg/minions` | `q`, `tavern_tier`, `limit`, `offset` | Deprecated alias BG‑существ |
| GET | `/v1/arena/classes` | `source_id`, `limit`, `offset` | Статистика классов Arena |
| GET | `/v1/arena/cards` | `fields`, `class`, `limit`, `offset` | Компактная статистика карт Arena: только выбранные поля |

## REST v1 — HSGuru

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/v1/meta-intelligence/health` | X-API-Key; scope filters | Meta Lab freshness |
| GET | `/v1/meta-intelligence/budget` | X-API-Key; scope filters | Meta Lab acquisition budget |
| GET | `/v1/meta-intelligence/archetypes` | X-API-Key; scope filters | Meta Lab archetypes |
| GET | `/v1/meta-intelligence/archetypes/{archetype}` | X-API-Key; scope filters | Meta Lab archetype details |
| GET | `/v1/meta-intelligence/archetypes/{archetype}/compare` | X-API-Key; scope filters | Compare builds |
| GET | `/v1/meta-intelligence/archetypes/{archetype}/timeline` | X-API-Key; scope filters | Archetype history |
| GET | `/v1/meta-intelligence/cards` | X-API-Key; scope filters | Card observations |
| GET | `/v1/meta-intelligence/signals` | X-API-Key; scope filters | Research signals |
| GET | `/v1/meta-intelligence/signals/{signal_id}` | X-API-Key; scope filters | Signal evidence |
| GET | `/v1/meta-intelligence/snapshots/{snapshot_id}` | X-API-Key; scope filters | Immutable research snapshot |
| GET | `/v1/hsguru/meta` | `format`, `rank`, `period`, `coin`, `min_games` | Meta Standard/Wild; `meta.current_period` указывает активное patch/named-окно |
| GET | `/v1/hsguru/archetypes` | `format`, `period`, `q`, `min_games`, `has_decks`, `sort`, `order`, `limit`, `offset` | Каталог архетипов: текущий, `period=black_empire_ban` (Bans) или `period=patch_<версия>` (текущий патч, `meta.current_patch_period`) |
| GET | `/v1/hsguru/archetypes/history` | `archetype` (required), `format` (required), `limit` | История архетипа |
| GET | `/v1/hsguru/archetypes/analysis` | `archetype` (required), `format` (required) | Полный анализ архетипа |
| GET | `/v1/hsguru/matchups` | `format`, `rank`, `period`, `coin`, `min_games`, `min_archetype_games`, `limit` | Матрица матчапов архетипов HSGuru любого среза (по умолчанию окно банов) |
| GET | `/v1/hsguru/matchups/slices` | — | Срезы матчапов: состояние, свежесть, размер, расход |
| GET | `/v1/hsguru/mulligan` | `archetype`+`format` или `deck_id`, `rank`, `period`, `coin`, `opponent_class`, `min_mull_count`, `min_drawn_count` | Муллиган HSGuru архетипа или колоды: mulligan/drawn/not drawn/kept impact и count по картам |
| GET | `/v1/hsguru/class-matchups` | `archetype`+`format` или `deck_id`, `rank`, `period`, `coin` | Винрейт архетипа или колоды против каждого класса |
| GET | `/v1/hsguru/mulligan/slices` | `archetype` или `deck_id`, `format` | Сохранённые срезы муллигана и матчапов |
| GET | `/v1/hsguru/mulligan/history` | срез, `kind`, `card`, `limit` | Снимки среза и строка одной карты по времени |
| GET | `/v1/hsguru/mulligan/coverage` | `runs` | Покрытие сбора, последние запуски и расход Scrape.do |
| GET | `/v1/hsguru/brawl/meta` | `rank`, `coin`, `opponent_class`, `min_games` | Мета текущей Потасовки HSGuru ([docs](HSGURU_BRAWL_ESPORTS.md)) |
| GET | `/v1/hsguru/brawl/decks` | `rank`, `class`, `archetype` | Колоды текущей Потасовки с кодами |
| GET | `/v1/hsguru/esports/upcoming` | — | Ближайшие и идущие турниры HSGuru /esports |
| GET | `/v1/hsguru/esports/tournaments` | `kind`, `limit`, `offset` | Турниры: победитель, стадии, игроки, топ архетипов составов |
| GET | `/v1/hsguru/esports/tournaments/{tournament_id}` | — | Турнир: standings стадий, составы, популярность архетипов |
| GET | `/v1/hsguru/esports/points` | `season`, `leaderboard`, `region`, `limit`, `offset` | Очки HSEsports сезона |
| GET | `/v1/hsguru/esports/points/seasons` | — | Собранные сезоны очков HSEsports |
| GET | `/v1/hsguru/esports/legacy/{table}` | `selector`, `limit`, `offset` | Архив Masters Tour: `mt-stats`, `qualifier-stats`, `mt-points` |
| GET | `/v1/hsreplay/mulligan` | `deck` (required), `format`, `rank`, `initiative`, `period`, `opponent_class` | Муллиган HSReplay v2 колоды: % оставляют, винрейт в стартовой руке, при доборе, при розыгрыше, ходов в руке, ход розыгрыша |
| GET | `/v1/hsreplay/mulligan/decks` | `format`, `rank`, `limit` | Набор колод муллигана HSReplay по формату и рангу |
| GET | `/v1/hsreplay/mulligan/slices` | `deck` (required), `format` | Срезы одной колоды и их состояние |
| GET | `/v1/hsreplay/mulligan/history` | срез, `card`, `limit` | Снимки среза и строка одной карты по времени |
| GET | `/v1/hsreplay/mulligan/coverage` | `runs` | Покрытие, статус премиум-сессии HSReplay, запуски и расход Scrape.do |
| GET | `/v1/hsreplay/card-choices` | `card` (required), `format`, `rank` | Что берут из Раскопки/Адаптации: «берут» и винрейт по вариантам HSReplay + полный пул карты (Добыча — сокровища по уровням) |
| GET | `/v1/hsreplay/card-choices/cards` | `format`, `kind` | Карты с выбором (Раскопка, Адаптация, Улов, «Выберите эффект», Добыча) и собранные срезы |
| GET | `/v1/hsreplay/card-choices/coverage` | — | Покрытие выборов HSReplay и последний запуск |
| GET | `/v1/hsreplay/assemble` | `card` (required), `format`, `base` (`top` или dbf) | Механика «Собирает»: базы, доноры и выбор половин HSReplay с собранным текстом ru/en |
| GET | `/v1/hsreplay/assemble/cards` | `format` | 13 карт со «Собирает» и состояние их статистики |
| GET | `/v1/hsguru/streamers` | `q`, `format`, `player_class`, `language`, `live`, `days`, `sort`, `limit`, `offset`, `decks` | Стримеры HSGuru: Twitch/YouTube/X, эфир, последние колоды |
| GET | `/v1/hsguru/streamers/coverage` | `runs` | Покрытие сбора стримеров и последние запуски |
| GET | `/v1/hsguru/streamers/{streamer}` | — | Стример: профиль, эфир, колоды по формату и классу, VOD |
| GET | `/v1/hsguru/streamers/{streamer}/decks` | `format`, `player_class`, `days`, `limit`, `offset` | Колоды стримера с VOD-ссылками |
| GET | `/v1/hsguru/streamer-decks` | `format`, `player_class`, `archetype`, `max_rank`, `days`, `limit`, `offset` | Колоды всех стримеров, новые сверху |
| GET | `/v1/hsguru/streaming-now` | `language`, `mode`, `known`, `limit` | Кто сейчас в эфире, с какой колодой и в каком режиме |

## REST v1 — официальные таблицы лидеров Blizzard

Подробно: [docs/BLIZZARD_LEADERBOARDS.md](BLIZZARD_LEADERBOARDS.md).

| Метод | Путь | Параметры | Что возвращает |
| --- | --- | --- | --- |
| GET | `/v1/leaderboards` | `mode`, `region`, `season`, `day`, `q`, `limit`, `offset` | Страница снимка таблицы: ранг, ник, рейтинг, ранг за прошлый день; поиск по нику |
| GET | `/v1/leaderboards/stats` | `mode`, `region`, `season`, `bucket` | Пороги топ-100/1000/5000, число игроков и пороги по дням, распределение рейтинга |
| GET | `/v1/leaderboards/players` | `q` (≥2 символа), `region`, `limit` | Игроки по началу ника и их места в текущих сезонах |
| GET | `/v1/leaderboards/player` | `name`, `region`, `mode` | Профиль: все сезоны, лучший и последний ранг, пик рейтинга, финал сезона, ранг по дням |
| GET | `/v1/leaderboards/player/history` | `name`, `mode`, `region`, `from`, `to` | Ранг и рейтинг игрока по дням через все сезоны одного режима, пики и финалы сезонов |
| GET | `/v1/leaderboards/seasons` | — | Режимы, регионы и сезоны Blizzard и что из них сохранено |
| GET | `/v1/leaderboards/coverage` | `runs` | Прогресс сбора и последние запуски (без кэша) |

## REST v1 — System

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/v1/sources` | `site`, `category` | Канонический реестр источников |
| GET | `/v1/datasets` | — | Канонический список datasets |
| GET | `/v1/health` | — | Канонический health и freshness summary |
| GET | `/v1/system/sources` | `site`, `category` | Deprecated alias реестра источников |
| GET | `/v1/system/datasets` | — | Deprecated alias списка datasets |
| GET | `/v1/system/health` | — | Deprecated alias health summary |
| GET | `/v1/system/parsing-reliability` | — | Reliability за 24h, 7d и 30d |

В reliability-окнах `eligible_attempts` равен сумме
`observed_eligible_attempts + missing_terminal_windows`. Missing terminal
учитывается только когда в уже записанном логическом refresh ожидаемых sources
больше, чем distinct terminal rows. Runs с одинаковым `refresh_window_id`
сворачиваются вместе, поэтому успешный recovery не удваивает знаменатель.
Записанный `skipped` остаётся в `counts.skipped`, исключается из SLO и не
считается потерянным terminal.
Подтверждённое отсутствие нового upstream-артефакта сохраняется отдельно как
`upstream_pending_attempts`: оно исключается из parser SLO, но остаётся
несвежим исходом в `end_to_end_fresh_rate_pct`.
`outcome_recovery` не переписывает историю и знаменатель SLO: для каждого
`provisional` и LKG-события он отдельно показывает последующее восстановление
до fresh, позднее подтверждение задержки публикации upstream или всё ещё
незакрытый инцидент.
Каждое окно также содержит `scheduled_reliability`: долговечный журнал заранее
создаёт слоты «расписание × источник × дедлайн» и поэтому видит даже запуск,
который вообще не начался. `missing`, `late`, `on_time_nonfresh` и
`on_time_fresh` взаимно исключают друг друга; отключённые источники сохраняются
как явные `excluded_slots`. Подтверждённый `on_time_upstream_pending` является
пятым взаимоисключающим исходом: это не `missing`, но он снижает end-to-end
freshness. Журнал подключён ко всем 15 primary-расписаниям;
условный post-patch timer вне активного окна записывается как явно исключённый.
Пока выбранный период не накоплен полностью, `ledger_status` остаётся `partial`,
а процент показывается как предварительный. После полного временного охвата
статус станет `covered`/`observed`. Старый headline SLO до этого не объявляется
окончательным.

Каждое окно также содержит `verified_completeness`. Этот блок отделяет
доступность резервного snapshot от доказанного получения нового кандидата без
необъяснимых потерь при нормализации. Взвешенный процент попыток показывается
отдельно от невзвешенного среднего по источникам, худшего наблюдавшегося
источника и доли источников, которые сами выполняют цель 99%. Округлённое для
интерфейса значение не участвует в решении: граница сравнивается по исходным
счётчикам и точным per-source дробям; результат macro-gate публикуется отдельно
как `macro_target_met`.

Отдельный `parsesunix_rollout` показывает внедрение нового ядра и не смешивается
с главным SLO: direct/shadow/active, проверка транспорта, пригодность кандидата
и подтверждённая публикация считаются раздельно. Платный Scrape.do возможен
только после `BLOCKED/SOFT_BLOCK`, при явном source allowlist и двух ненулевых
лимитах; default остаётся полностью бесплатным. Долговечный ledger резервирует
worst-case credits до запроса, неизвестная стоимость останавливает расходы, а
один URL не передаётся повторно в старую платную цепочку. Bright Data этим
rollout не включается.

Каждый operational-источник сразу включён в completeness-телеметрию, поэтому
`instrumented_sources / catalog_sources` показывает полный охват каталога
наблюдением, а не автоматически доказанную полноту. Источник без своего
детерминированного retrieval-контракта записывается как `unknown`, а не как
успешный. Пока хотя бы один из трёх coverage gates ниже 99%, наблюдалось менее
99% источников, schedule ledger не покрывает всё окно или менее 99% источников
выполняют собственную цель, `objective_status` остаётся `collecting` либо
`miss`, но не `met`.

Для HSReplay проверка доказывает свежесть представления upstream и отсутствие
потерь между полученным ответом и опубликованными строками. Она не утверждает,
что upstream вернул весь возможный каталог, если endpoint не публикует
канонический `total`/pagination или независимый baseline; такой population
coverage помечается как `unverifiable`. Реально отсутствующая метрика с
разрешённой детерминированной причиной учитывается как полученная, но не
увеличивает отдельный `metric_availability_score`.

Все 42 источника `hsreplay_cards_*` публикуют completeness schema v1: число
строк JSON `card_list`, число нормализованных карт, необъяснимые потери и
уникальность `dbfId`. Любая потеря или дубликат оставляет попытку вне
`complete_fresh`, даже если обычный минимальный контракт по числу строк прошёл.
Восемь срезов `hsguru_meta_*` аналогично сверяют строки извлечённых таблиц и
уникальность архетипов; дубликат не может быть скрыт общим числом строк.
Три `hsguru_matchups_*` среза учитывают каждую ячейку матрицы: пустая диагональ
«архетип против себя» объяснена отдельно, а другая пропавшая ячейка или
повторная пара считается потерей.

## Sources и raw datasets

| Метод | Path | Query parameters | Доступ | Назначение |
| --- | --- | --- | --- | --- |
| GET | `/health` | — | Public | Liveness API |
| GET | `/sources` | `site`, `category` | Public | Все источники и их status |
| GET | `/sources/{source_id}` | — | Public | Один источник |
| GET | `/datasets` | — | Public | Наличие datasets по всем источникам |
| GET | `/datasets/{source_id}` | — | Public | Полный опубликованный dataset |
| HEAD | `/datasets/{source_id}` | — | Public | Проверка dataset без body |
| GET | `/demo/overview` | — | Public | Агрегированный обзор источников |
| GET | `/demo/view/{source_id}` | — | Public | Нормализованное представление dataset |
| GET | `/system/technologies` | — | Public | Используемые parser technologies |
| GET | `/firecrawl/hsreplay/map` | — | Public | Сохранённая карта HSReplay URLs |
| GET | `/firecrawl/hsreplay/index` | — | Public | Производный HSReplay index |

`firestone_standard` и `firestone_wild` собирают колоды и архетипы
Легенды за `last-patch`. Для каждого формата действует отдельный флаг
`HS_FIRESTONE_STANDARD_AUTHORIZED` или `HS_FIRESTONE_WILD_AUTHORIZED`.
По умолчанию оба выключены. Оператор включает нужный формат после получения
письменного разрешения Firestone/ZeroToHeroes. Пока флаг выключен, источник не делает
сетевых запросов, исключён из scheduled refresh и denominator проверки 99%, а
ранее сохранённый snapshot скрыт из raw dataset, demo и REST v1. Операционный
health и stale-monitor также не считают такой источник неисправным.

### Firestone — расширенная статистика Полей сражений

| Метод | Путь | Параметры | Описание |
|---|---|---|---|
| GET | `/v1/battlegrounds/firestone/{feed}` | `mode`, `period`, `mmr`, `turn`, `limit`, `offset` | Список записей выбранного среза Firestone |
| GET | `/v1/battlegrounds/firestone/{feed}/{item_id}` | `mode`, `period`, `mmr`, `turn`, `entry_limit`, `entry_offset` | Детали записи, включая статистику по ходам и лобби |

В статистике карт можно выбрать ход. У хрономальных карт есть
отдельный справочник и статистика по тем же MMR и периодам.
[Все 16 маршрутов Firestone с примерами на боевом API](API.md#firestone-battlegrounds).

Новые срезы Firestone включают героев Solo/Duos, карты по ходам, композиции,
аксессуары, квесты и награды, пороги MMR Solo/Duos, аномалии, лидерборды,
идеальные игры и справочники стратегий. Для статистических наборов используются
доступные у Firestone окна `last-patch`, `past-three`, `past-seven`, `all-time`
и группы MMR 100, 50, 25, 10 и 1 процента там, где API поддерживает этот фильтр.

Полный ответ провайдера сохраняется в `data.structured.payload` датасета и
попадает в PostgreSQL `raw.datasets` при синхронизации платформы.
`hub.game_stat_latest` содержит нормализованные строки в доменах
`bg_heroes`, `bg_cards`, `bg_compositions`, `bg_trinkets`, `bg_quests` и `bg_mmr`.
Вложенные показатели остаются в `metrics`, а время обновления Firestone
сохраняется в `meta.updated_at`, если провайдер его передал. Это не время
скачивания `meta.fetched_at`. Помимо общего ежедневного сбора, 40 срезов
героев Solo/Duos обновляются в 00:35, 06:35 и 12:35 по Варшаве.

Оператор включает новые источники через `HS_FIRESTONE_BG_AUTHORIZED=true`
после получения разрешения Zero to Heroes на сбор и публикацию этих данных.
После применения миграции платформы можно проверить один срез штатной командой
`python -m app.cli refresh --source firestone_bg_mmr_duos_last_patch`.
Публикации доступны через `/datasets/{source_id}`, а состояние срезов —
через фильтры `site=firestone&category=battlegrounds` реестра `/v1/sources`.

### Библиотека матчей Полей сражений

`complete` означает наличие реплея и послематчевых данных. В деталях
`board_history_coverage` отдельно показывает сохранённые и пропущенные ходы.
Пропущенный ход не означает пустую доску. Если длительность в ходах или сама
история неизвестна, признак полноты истории равен `null`.

| Метод | Path | Назначение |
| --- | --- | --- |
| GET | `/v1/battlegrounds/matches` | Список партий с фильтрами `hero`, `build`, `complete`, `day`, `patch`, `tribe`, `archetype`, `limit`, `offset` |
| GET | `/v1/battlegrounds/matches/groups` | Количество партий по дню, патчу, сборке и преобладающему типу существ |
| GET | `/v1/battlegrounds/matches/{review_id}` | Карточка партии, финальная доска, реплей и покрытие ходов `board_history_coverage` |
| GET | `/v1/battlegrounds/matches/{review_id}/replay` | Скачивание оригинального ZIP с `replay.xml` |

Firestone публикует отобранные игры в каталоге Perfect Games. Для каждого
опубликованного `reviewId` сборщик берёт подробную статистику и оригинальный
ZIP, а затем проверяет архив и сохраняет оба материала независимо. Поле
`complete` означает, что доступны оба материала. Реплей показывает записанную
перспективу. История всех сыгранных партий доступностью каталога не покрывается.

При включённом `HS_FIRESTONE_BG_AUTHORIZED` первый сбор запускается командой
`python -m app.firestone_bg_matches --limit 1000`. Штатный Docker-таймер
проверяет свежую версию каталога каждый час в :10 по Варшаве, повторяет
загрузку отсутствующих частей и сохраняет партии, которые выпали из подборки.
Список новых партий сохраняется до загрузки файлов. Очередь продолжается после
перезапуска сборщика и после того, как партия перестала появляться в каталоге.
Отдельную опубликованную партию можно добавить командой
`python -m app.firestone_bg_matches --share URL` с публичной ссылкой из просмотрщика Firestone.
Миграция 023 добавляет `raw.battlegrounds_matches` с архивом и
`hub.battlegrounds_matches` для запросов. Очередной импорт платформы переносит
новые и дополненные записи из библиотеки в PostgreSQL.

#### Пакет публичных реплеев Firestone

Для партий вне Perfect Games подготовьте UTF-8 файл `.txt` с одной публичной
ссылкой Firestone на строку. Пустые строки и комментарии с `#` пропускаются.
Для локального запуска используйте:

```bash
python -m app.firestone_bg_matches --share-file /path/to/firestone-replays.txt
```

Для автоматического импорта поместите готовые файлы `.txt` (до 1 МиБ каждый)
в `firestone-share-inbox` внутри `HS_API_DATA_DIR`. Почасовой сборщик берёт до
100 ссылок на проверку за запуск. Для ручного запуска лимит можно изменить
через `--share-limit`. Очередь хранит ID, а не содержимое ссылок. Ссылки,
которые уже попали в очередь или архив, повторно не добавляются.

После проверки метаданных или послематчевых данных Полей сражений партии получают
`catalogue.discovery=shared_replay` и входят в публичный архив. В них могут
быть любые итоговые места, если провайдер передал этот показатель. Неполные
загрузки и временно недоступные ссылки проверяются в следующих запусках.
Пакетный импорт не публикует матч, который уже хранится как часть личной истории.

Игровой день считается в часовом поясе `Europe/Warsaw`. Номер клиентской сборки
сохраняется отдельно от патча. Для хотфиксов без нового клиента используется
календарь Firestone. Если доступен исходный финальный стол, классификация берёт
его. Также поддерживается последний стол из истории партии. Карты сверяются
со справочником соответствующей сборки.

Существо с двумя типами учитывается в двух счётчиках. Существо со всеми типами
учитывается отдельно как `ALL`. Преобладающий тип присваивается при однозначном
лидерстве и наличии этого типа больше чем у половины существ на столе.
Миграция 024 добавляет поля и представление `hub.battlegrounds_match_groups`.
Существующий архив можно классифицировать командой
`python -m app.firestone_bg_matches --classify-only`.

#### Истории игроков Firestone

Игрок может загрузить в Firestone всю доступную историю в **Settings → General → Data**.
Старый файл кеша `user-match-history.json` подходит для импорта напрямую.
Текущий Firestone хранит партии в `FirestoneDB → matchHistory`. Если в окне
приложения доступны инструменты разработчика, скрипт
`scripts/export-firestone-bg-history.js` можно запустить в консоли окна Firestone.
Он читает только историю Полей сражений и скачивает JSON на устройство игрока.
Для импорта используйте только файлы, которыми игрок разрешил поделиться.

```bash
python -m app.firestone_bg_matches --history-file /path/to/firestone-battlegrounds-history.json
python -m app.firestone_bg_matches --history-report
```

Для автоматического импорта поместите готовые `.json` в закрытый каталог
`firestone-history-inbox` внутри `HS_API_DATA_DIR`. Почасовой сборщик регистрирует
все партии Solo, Duos и дружеских лобби и дозагружает до 250 партий за один проход.
Обновлённые выгрузки дополняют тот же архив по `reviewId`. Для классификации
используются финальный состав или история столов из Firestone. Если Firestone
не отдаёт архив или статистику, партия сохраняется как неполная. Если сборка
отсутствует, патч определяется по дате и получает источник `firestone_date`.

Отчёт группирует личные матчи по дню, патчу, режиму и преобладающему типу,
показывая отдельно количество игр со столом и с полными данными. Файлы игроков
и личные партии доступны оператору через локальный архив. Публичный API и
зеркало PostgreSQL используют только записи публичной библиотеки.

`/health` проверяет доступность API, но не гарантирует свежесть всех datasets.
Для freshness используйте `/v1/sources` или `/v1/health`.

## REST базы — `/api/v1`

Эти endpoints публичные и read-only. Все `GET` маршруты также поддерживают
`HEAD`; CORS preflight поддерживает `OPTIONS`.

Объекты с доступным артом содержат отдельный `images.horizontal`: публичный
URL детерминированного crop `320×64` в WebP. `images.horizontal_2x` — тот же
кадр `640×128` для экранов высокой плотности (`srcset`); у ещё не обновлённых
артов он равен `null`. Исходное изображение при этом не заменяется. Поля могут
быть `null`, если у объекта нет чистого арта без рамки карты.

Для приложений объекты карт, героев, скинов, питомцев, монеток и библиотек
также содержат `tile_image_url` (тот же URL в `images.tile`). Это готовая PNG
плитка `640×128` для показа размером `320×64`: арт, игровое название, стоимость
и значок легендарности уже нарисованы. На Полях сражений слева указан уровень
таверны, справа — цена покупки (3 для существ, стоимость заклинания); цвет
существ зависит от расы. У Standard/Wild цвет зависит от редкости.
Файл имеет прозрачные скруглённые углы. При изменении текста, стоимости или
арта меняется URL; его можно кэшировать. До генерации актуального файла поле
равно `null`. Генератор `panel/scripts/sync_card_tiles.py` использует локальные
арты и запускается после плановой синхронизации `horizontal-art`.

Для гибкой ширины используйте `tile_layout`: отдельные арт, фон, текст,
стоимость и значки с игровыми шрифтами. Приложение само размещает слои и
сокращает название. [Контракт и рабочий пример](card-tiles.md).

### API index и metadata

| Метод | Path | Назначение |
| --- | --- | --- |
| GET | `/api` | Краткий index совместимого API |
| GET | `/api/v1` | Версия, счётчики и список database endpoints |
| GET | `/api/v1/meta` | Типы, tiers, библиотеки и общие счётчики |

### Battlegrounds cards

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/v1/cards` | `q`, `tier`, `dbf`, `in_pool`, `duos_only`, `card_type`, `creature_type`, `include`, `include_variants`, `updated_since`, `page`, `per_page` | Список BG cards |
| GET | `/api/v1/cards/{card_id}` | — | Карта по `card_id` |
| GET | `/api/v1/cards/{card_id}/wiki` | — | Wiki‑метаданные карты |
| GET | `/api/v1/cards/by-dbf/{dbf}` | — | Карта по `dbf` |
| GET | `/api/v1/cards/by-dbf/{dbf}/wiki` | — | Wiki‑метаданные карты по `dbf` |

### Constructed cards

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/v1/bartender-skins` | `page`, `per_page` | Справочник проверенных скинов бармена |
| GET | `/api/v1/bartender-skins/{card_id}` | — | Скин бармена |
| GET | `/api/v1/card-history/changes` | `from`, `to`, `entity`, `page`, `per_page` | Карты с реальными изменениями за окно (до 14 суток, UTC): до/после, поля, архивные картинки. [docs/card-history-changes.md](card-history-changes.md) |
| GET | `/api/v1/card-history/waves` | `since`, `until`, `min_cards` | Волны изменений карт — подсказка «вероятный патч» |
| GET | `/api/v1/card-history/{entity}/{card_id}` | `page`, `per_page` | Сохранённые полные версии карты, новые сначала |
| GET | `/api/v1/card-history/card/{card_id}/legacy` | `page`, `per_page` | Старый журнал BG с исходными payload |
| GET | `/api/v1/constructed-cards` | `q`, `format`, `dbf`, `collectible`, `card_type`, `class`, `set`, `include`, `updated_since`, `page`, `per_page` | Карты Standard/Wild |
| GET | `/api/v1/constructed-cards/{card_id}` | — | Карта по `card_id` |
| GET | `/api/v1/constructed-cards/{card_id}/wiki` | — | Wiki‑метаданные карты |
| GET | `/api/v1/constructed-cards/by-dbf/{dbf}` | — | Карта по `dbf` |
| GET | `/api/v1/constructed-cards/by-dbf/{dbf}/wiki` | — | Wiki‑метаданные по `dbf` |
| GET | `/api/v1/diamond-cards` | `q`, `format`, `section`, `has_animated`, `updated_since`, `page`, `per_page` | Алмазные карты |
| GET | `/api/v1/diamond-cards/{card_id}` | — | Алмазная карта по base/diamond `card_id` |

### Heroes, skins, pets и coins

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/v1/heroes` | `q`, `dbf`, `updated_since`, `page`, `per_page` | BG‑герои |
| GET | `/api/v1/heroes/{card_id}` | — | Герой по `card_id` |
| GET | `/api/v1/heroes/by-dbf/{dbf}` | — | Герой по `dbf` |
| GET | `/api/v1/hero-skins` | `q`, `dbf`, `class`, `category`, `rarity`, `has_animated`, `has_gallery`, `has_sounds`, `view`, `updated_since`, `page`, `per_page` | Скины героев |
| GET | `/api/v1/hero-skins/{card_id}` | — | Скин по `card_id` |
| GET | `/api/v1/hero-skins/by-dbf/{dbf}` | — | Скин по `dbf` |
| GET | `/api/v1/pets` | `q`, `dbf`, `pet_id`, `level`, `has_gallery`, `has_background`, `view`, `updated_since`, `page`, `per_page` | Питомцы |
| GET | `/api/v1/pets/{card_id}` | — | Питомец по `card_id` |
| GET | `/api/v1/pets/by-dbf/{dbf}` | — | Питомец по `dbf` |
| GET | `/api/v1/coins` | `q`, `dbf`, `view`, `updated_since`, `page`, `per_page` | Косметические монетки |
| GET | `/api/v1/coins/{card_id}` | — | Монетка по `card_id` |
| GET | `/api/v1/coins/by-dbf/{dbf}` | — | Монетка по `dbf` |

### Timewarped cards

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/v1/timewarped-cards` | `q`, `tier`, `dbf`, `card_type`, `updated_since`, `page`, `per_page` | Хрономальные карты |
| GET | `/api/v1/timewarped-cards/{card_id}` | — | Карта по `card_id` |
| GET | `/api/v1/timewarped-cards/by-dbf/{dbf}` | — | Карта по `dbf` |
| GET | `/api/v1/chronomal-cards` | Те же параметры | Alias списка хрономальных карт |
| GET | `/api/v1/chronomal-cards/{card_id}` | — | Alias detail по `card_id` |
| GET | `/api/v1/chronomal-cards/by-dbf/{dbf}` | — | Alias detail по `dbf` |

### Battlegrounds libraries

Допустимые значения `{library}`: `anomaly`, `dark_gift`, `quest`,
`darkmoon_prize`, `reward`, `trinket` и их plural aliases.

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/v1/libraries/{library}` | `q`, `dbf`, `in_pool`, `status`, `group`, `tier`, `updated_since`, `page`, `per_page` | Список выбранной библиотеки |
| GET | `/api/v1/libraries/{library}/{card_id}` | — | Запись по `card_id` |
| GET | `/api/v1/libraries/{library}/by-dbf/{dbf}` | — | Запись по `dbf` |
| GET | `/api/v1/anomalies` | Library filters | Аномалии |
| GET | `/api/v1/anomalies/{card_id}` | — | Аномалия по `card_id` |
| GET | `/api/v1/anomalies/by-dbf/{dbf}` | — | Аномалия по `dbf` |
| GET | `/api/v1/dark-gifts` | Library filters | Тёмные дары |
| GET | `/api/v1/dark-gifts/{card_id}` | — | Тёмный дар по `card_id` |
| GET | `/api/v1/dark-gifts/by-dbf/{dbf}` | — | Тёмный дар по `dbf` |
| GET | `/api/v1/quests` | Library filters | Квесты |
| GET | `/api/v1/quests/{card_id}` | — | Квест по `card_id` |
| GET | `/api/v1/quests/by-dbf/{dbf}` | — | Квест по `dbf` |
| GET | `/api/v1/darkmoon-prizes` | Library filters | Призы Ярмарки Новолуния |
| GET | `/api/v1/darkmoon-prizes/{card_id}` | — | Приз по `card_id` |
| GET | `/api/v1/darkmoon-prizes/by-dbf/{dbf}` | — | Приз по `dbf` |
| GET | `/api/v1/rewards` | Library filters | Награды |
| GET | `/api/v1/rewards/{card_id}` | — | Награда по `card_id` |
| GET | `/api/v1/rewards/by-dbf/{dbf}` | — | Награда по `dbf` |
| GET | `/api/v1/trinkets` | Library filters | Аксессуары |
| GET | `/api/v1/trinkets/{card_id}` | — | Аксессуар по `card_id` |
| GET | `/api/v1/trinkets/by-dbf/{dbf}` | — | Аксессуар по `dbf` |

## Специализированная статистика и базы

Все endpoints этого раздела публичные.

### Decks, archetypes и card trends

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/db/decks` | `class_name`, `format_name`, `source_id`, `min_win_rate`, `q`, `limit`, `offset` | Поиск колод |
| GET | `/api/db/archetypes` | `class_name`, `q`, `rank_range`, `game_type`, `limit`, `offset` | Список archetype snapshots |
| GET | `/api/db/archetypes/{archetype_id}` | `rank_range`, `game_type` | Архетип и основная статистика |
| GET | `/api/db/archetypes/{archetype_id}/mulligan` | `rank_range`, `game_type`, `display_only`, `limit` | Mulligan карты |
| GET | `/api/db/archetypes/{archetype_id}/matchups` | `rank_range`, `game_type`, `min_games`, `limit` | Matchups |
| GET | `/api/db/archetypes/{archetype_id}/decks` | `rank_range`, `game_type`, `include_cards`, `limit` | Decks архетипа |
| GET | `/api/db/archetypes/{archetype_id}/history` | `rank_range`, `game_type` | История архетипа |
| GET | `/api/db/cards/trends` | `card_name` (required), `source_id`, `class_name`, `limit` | Ranked trends карты |
| GET | `/api/hsreplay/archetypes` | `hl` | Словарь HSReplay archetypes |

### Battlegrounds minions, heroes и trinkets

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/db/bg/minions` | `q`, `tavern_tier`, `limit`, `offset` | BG minion snapshots |
| GET | `/api/db/bg/minions/{dbf_id}` | — | Последняя запись существа |
| GET | `/api/db/bg/minions/{dbf_id}/history` | `limit` | История существа |
| GET | `/api/bg/heroes` | `mode`, `q`, `mmr` | BG hero statistics |
| GET | `/api/bg/heroes/duos` | `q` | BG Duos heroes |
| GET | `/api/bg/heroes/{dbf_id}` | — | Полная запись героя |
| GET | `/api/bg/heroes/{dbf_id}/tavern-up` | — | Статистика tavern-up |
| GET | `/api/bg/heroes/{dbf_id}/hero-power` | — | Статистика hero power |
| GET | `/api/bg/heroes/{dbf_id}/best-composition` | — | Лучшая composition героя |
| GET | `/api/bg/trinkets` | `trinket_tier`, `active_only`, `mmr`, `timeRange` | Статистика trinkets |

### Patches и compositions

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/api/patches` | `q`, `match_state`, `include_content`, `limit`, `offset` | Список патчей Hearthstone |
| GET | `/api/patches/{version}` | `include_content` | Один патч |
| GET | `/api/bg/compositions/screenshot/latest` | — | Metadata последнего BG screenshot |
| GET | `/api/bg/compositions/screenshot/latest/image` | — | Файл последнего BG screenshot |

## API‑токены

| Метод | Path | Доступ | Назначение |
| --- | --- | --- | --- |
| GET | `/v1/auth/token` | Любой действующий токен | Проверить identity и scopes |
| POST | `/admin/api-tokens` | `tokens:manage` | Выпустить токен |
| GET | `/admin/api-tokens` | `tokens:manage` | Список токенов без secrets |
| GET | `/admin/api-tokens/{token_id}/usage` | `tokens:manage` | Статистика токена за выбранный месяц |
| DELETE | `/admin/api-tokens/{token_id}` | `tokens:manage` | Немедленно отозвать токен |

## Admin и parser control

Все endpoints этого раздела требуют scope `admin`.

| Метод | Path | Parameters / body | Назначение |
| --- | --- | --- | --- |
| GET | `/admin/parser-control` | — | Политика, sections и schedules |
| PATCH | `/admin/parser-control/policy` | JSON body | Обновить policy |
| PATCH | `/admin/parser-control/sections` | JSON body | Обновить sections |
| POST | `/admin/parser-runs` | JSON body | Создать parser run |
| GET | `/admin/parser-runs` | `limit` | Список parser runs |
| POST | `/admin/refresh` | `source_id` | Refresh одного или всех sources |
| POST | `/admin/refresh/hsreplay-archetypes` | `limit`, `rank_range`, `game_type`, `region` | Обновить HSReplay archetype DB |
| POST | `/admin/refresh/bg-minions-db` | — | Обновить BG minion DB |
| POST | `/admin/refresh/bg-hero-details` | `limit`, `concurrency`, `mmr`, `time_range` | Обновить BG hero details |
| POST | `/admin/refresh/hsguru-meta-matrix` | `concurrency` | Обновить HSGuru meta matrix |
| POST | `/admin/refresh/hsguru-archetype-analysis` | `concurrency`, `limit` | Обновить HSGuru analysis |
| POST | `/admin/capture/bg-compositions-screenshot` | — | Создать проверенный BG screenshot |
| GET | `/admin/datasets/{source_id}/quarantine` | `limit` | Карантин кандидатов dataset |
| POST | `/admin/datasets/{source_id}/publication/rollback` | JSON body | Rollback опубликованного dataset |
| PUT | `/admin/datasets/{source_id}` | JSON body | Загрузить dataset вручную |
| GET | `/health/premium` | `live` | Проверить premium authentication |

## Ops

Все endpoints этого раздела требуют scope `admin`.

| Метод | Path | Query parameters | Назначение |
| --- | --- | --- | --- |
| GET | `/ops/health` | — | Полная диагностика sources и storage |
| GET | `/ops/summary` | `since_hours` | Сводка freshness/jobs |
| GET | `/ops/provider-usage` | `days`, `provider`, `source_id` | Учёт вызовов Decodo, Scrape.do, Firecrawl и Scrapfly: успешность, время ответа, трафик и расход по дням; `sources` — топ-50, `by_source` — полный агрегат по id реестра (`<id>:<суффикс>` свёрнут в `<id>`, остальное — строка `_outside_registry`); `unregistered` — та же строка `_outside_registry`, разложенная по базовому префиксу сборщика: `[{prefix, label_ru, sources, total, success, failed, success_rate, avg_ms, p95_ms, bytes, cost_usd, usd_per_1k_success, cost_units}]`, по убыванию расхода; `prefix` — известный префикс (`hsguru_deck_catalog`, `balance_radar`, …) или id до `:`, `""` — вызовы без источника; `label_ru` — русская подпись (неизвестные — «Прочие сборщики»); `sources` — число разных id в группе; суммы строк равны `_outside_registry` и входят в `totals` |
| GET | `/ops/storage-usage` | — | Админ: объём `data_dir()` на диске. `{measured_at, total_bytes, total_files, partial, by_source: [{source_id, bytes, files}], shared: [{key, label_ru, bytes, files, source_ids}]}`; `by_source` — все id из `SOURCES` (наборы, статусы, baseline-снимки, публикации, метаданные каталога), `shared` — общие хранилища (SQLite-базы с `-wal`/`-shm`, бэкапы, кэши, логи); `sum(by_source)+sum(shared)=total_*`. Обход без симлинков, кэш 10 мин, лимит 200 000 записей или 5 с (`partial: true`). Медиа и MySQL не входят. `Cache-Control: private, no-store` |
| GET | `/ops/events` | `limit`, `source_id`, `event`, `action`, `action_group`, `level`, `trace_id`, `run_id`, `since_hours` | Фильтрованные события |
| GET | `/ops/trace/{trace_id}` | — | События trace |
| GET | `/ops/run/{run_id}` | — | Состояние job run |

## External orchestrator

Эти endpoints принимают только отдельный header `X-Orchestrator-Key`.

| Метод | Path | Parameters / body | Назначение |
| --- | --- | --- | --- |
| POST | `/admin/orchestrator/parser-runs` | JSON body | Идемпотентно создать scoped run |
| GET | `/admin/orchestrator/parser-runs/{run_id}` | — | Минимальный status конкретного run |

## Служебные и UI endpoints

| Метод | Path | Доступ | Назначение |
| --- | --- | --- | --- |
| GET | `/` | GitHub OAuth | Веб‑панель базы |
| GET | `/ui` | Public | Встроенный dataset viewer |
| GET | `/ui/logs` | Public UI | Интерфейс событий и логов |
| GET | `/ui/technologies` | Public UI | Интерфейс parser technologies |
| GET | `/openapi.json` | Public | OpenAPI 3 schema |
| GET | `/docs` | Public | Swagger UI |
| GET | `/docs/oauth2-redirect` | Public | Swagger OAuth redirect |
| GET | `/redoc` | Public | ReDoc UI |
| GET | `/uploads/{path}` | Public | Изображения и media assets |

## Общие HTTP статусы

| Status | Значение |
| ---: | --- |
| `200` | Успешный ответ |
| `204` | Успешный `OPTIONS` без body |
| `304` | Ресурс не изменился по `ETag`/`Last-Modified` |
| `400` | Неверный запрос или конфликт credentials |
| `401` | Токен отсутствует, неверен, истёк или отозван |
| `403` | Недостаточный scope |
| `404` | Endpoint или сущность не найдены |
| `409` | Конфликт состояния/публикации |
| `422` | Ошибка параметров или JSON body |
| `429` | Rate limit |
| `502` | Ошибка upstream |
| `503` | Dataset или центральная база временно недоступны |

## Минимальные примеры

```bash
# Public REST
curl -fsS https://api.kolodahearthstone.com/v1/sources

# Public database REST
curl -fsS 'https://api.kolodahearthstone.com/api/v1/cards?per_page=20&tier=6'

# Private GraphQL database
curl -fsS https://api.kolodahearthstone.com/v1/graphql \
  -H "Authorization: Bearer ${KHS_API_TOKEN}" \
  -H 'Content-Type: application/json' \
  --data '{"query":"query { collections(schemaName: \"catalog\", limit: 20) { items { collection estimatedRowCount } pageInfo { total } } }"}'
```

## История наблюдённых версий карт

`panel/scripts/install_card_history.py` без флага показывает план. `--apply`
устанавливает транзакционные триггеры и начальные снимки текущих записей.
Перед активацией нужны резервная копия каталога/триггеров, общий sync-lock и
PostgreSQL migrations `platform/sql/011_card_versions.sql` и `platform/sql/012_bartender_catalog.sql`. Старые релизы API
сохраняются; откат API не удаляет журнал. TRUNCATE и замена таблиц обходят
строчные триггеры: такие операции запрещены для каталога после установки.
При добавлении столбцов нужна явная миграция триггеров; установщик проверяет
совпадение их определения и отказывается молча сохранять старую схему.

`entity`: `constructed_card`, `card`, `hero`, `hero_skin`, `library_card`,
`timewarped_card`, `pet`, `coin`, `bartender_skin`. Для библиотек идентификатор
составной: `library:card_id` (например `reward:BG_EXAMPLE`). Золотые BG-карты
имеют собственный `card_id` и отдельную историю. Стандарт/Вольный используют
одну историю Constructed, независимо от текущей доступности в формате.

Полные снимки записываются при добавлении, изменении, удалении и смене ID.
Обновления дат проверки и повторный raw payload без изменения нормализованных
данных не создают версий. Дата `observed_at` — UTC-момент наблюдения;
`coverage.before_first_observation=unknown` явно обозначает неизвестное прошлое.
Старый BG-журнал доступен отдельно и не выдаётся за полные нормализованные снимки.
Изображения пока остаются ссылками, архивирование их байтов не заявляется.

Панель: карточка → «История изменений». Можно выбрать обычную/золотую карту,
сравнить две версии и загрузить ранние снимки. История загружается отдельно от
каталога, приватный relay сохраняет обязательную авторизацию и no-store.

Золотые изображения: `sync_battlegrounds_images.py --golden-only --card-id ID`
ремонтирует выбранную карту; `--include-archived` включает архив без изменения
пула. Непроверенный локальный золотой файл перезагружается даже с новой mtime.
Сканер не заменяет опубликованный `/uploads/golden/` устаревшим `/uploads/cards/`.

`install_card_history.py --catalog-schema --apply` сначала создаёт справочник
барменов, затем устанавливает захват всех девяти каталогов.
`reconcile_card_catalog.py` без `--apply` возвращает проверенный план дополнения
скинов, архивных связей, библиотек и текстов; не меняет актуальные форматы/пул.
При применении требует уже установленный журнал и сохраняет каждую правку.
Золотые рендеры записываются в отдельные файлы с SHA-256 в URL; прежние файлы
остаются доступными, а обычная запись и её golden variant используют один
проверенный BG-рендер. Это не означает архивирование всех остальных медиа.
