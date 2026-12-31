# Koloda Hearthstone API

Актуальная документация REST API для `api.kolodahearthstone.com`.

[Полный каталог маршрутов](API_ROUTES.md) перечисляет пути, фильтры и требования доступа.

Практический каталог наборов, полей и готовых запросов:
[DATA_CATALOG.md](DATA_CATALOG.md).

Production base URL:

```text
https://api.kolodahearthstone.com
```

Локально:

```text
http://127.0.0.1:8000
```

## Auth

Публичные read-only endpoints доступны без ключа. Закрытые endpoints используют
scoped-токены:

```http
Authorization: Bearer khs_v1_<token-id>_<secret>
```

`X-API-Key` и `HS_API_KEY` временно поддерживаются как bootstrap-совместимость.
Выпуск, scopes и ротация описаны в [API_TOKENS.md](API_TOKENS.md).

## Public Endpoints

Сохранённое поле `state` принимает только значения `ok`, `partial`, `fetch_error`, `http_error`, `blocked_by_protection`, `proxy_required`, `quality_error`, `timed_out`, `never_fetched`. Значение `ok_cached` встречается только в вычисляемом `effective_state`, когда API продолжает безопасно отдавать предыдущий успешный dataset после неудачного refresh.

| Method | Path | Назначение |
| --- | --- | --- |
| `GET` | `/translate/archetype` | Единый перевод названий архетипов (`?name=`/`?names=`) и публичный справочник (`ETag`). Контракт: [ARCHETYPE_TRANSLATIONS.md](ARCHETYPE_TRANSLATIONS.md). |
| `POST` | `/translate/archetype/batch` | Пакетный перевод до 1000 названий архетипов. |
| `GET` | `/translate/archetype/dictionary` | Полный снимок словаря архетипов (`items`, `layered_map`, `stats`, `duplicates`, `ETag`). |
| `GET` | `/health` | Лёгкий liveness API. Не раскрывает список источников, пути и premium auth детали. |
| `GET` | `/sources` | Список источников с URL, категорией, статусом и наличием dataset. |
| `GET` | `/sources/{source_id}` | Метаданные одного источника. |
| `GET` | `/datasets` | Список источников и наличие сохранённого dataset. |
| `GET` | `/datasets/{source_id}` | Основной endpoint данных: статус refresh и `data.structured`. |
| `GET` | `/demo/overview` | Сводка для UI. |
| `GET` | `/demo/view/{source_id}` | Подготовленное представление одного источника для UI. |
| `GET` | `/system/technologies` | Публичная техническая карточка источников и parser stack без секретов. |
| `GET` | `/ui` | Web UI. |
| `GET` | `/ui/logs` | UI логов. |
| `GET` | `/ui/technologies` | UI страницы технологий. |
| `GET` | `/api/bg/trinkets` | Объединенный BG endpoint малых/больших аксессуаров с tier и race variants. |
| `GET` | `/api/db/decks` | SQL-backed поиск колод. |
| `GET` | `/api/db/cards/trends` | SQL-backed история популярности карт. |
| `GET` | `/api/db/bg/minions` | SQL-backed последние snapshots BG существ HSReplay. |
| `GET` | `/api/db/bg/minions/{dbfId}` | Детали BG существа: summary + combat-round stats. |
| `GET` | `/api/db/bg/minions/{dbfId}/history` | Time series для графиков BG существа. |
| `GET` | `/api/bg/heroes` | HSReplay BG hero tier list: `mode=solo` или `mode=duos`. |
| `GET` | `/api/bg/heroes/duos` | Быстрый alias для duos tier list без best composition. |
| `GET` | `/api/bg/heroes/{dbfId}` | Детали solo-героя: таверна, hero power, combat WR, составы. |
| `GET` | `/api/bg/heroes/{dbfId}/tavern-up` | Только статистика "когда улучшать таверну". |
| `GET` | `/api/bg/heroes/{dbfId}/hero-power` | Только статистика "когда прожимать силу героя". |
| `GET` | `/api/bg/heroes/{dbfId}/best-composition` | Лучший состав героя и топ составов. |
| `GET` | `/api/patches` | SQLite-backed база патчей Hearthstone с привязкой к hs-manacost.ru и wiki. |
| `GET` | `/api/patches/{version}` | Детали одного патча по wiki-версии или версии hs-manacost.ru. |
| `GET`, `HEAD` | `/api/bg/compositions/screenshot/latest` | Метаданные последнего проверенного снимка композиций полей сражений. |
| `GET`, `HEAD` | `/api/bg/compositions/screenshot/latest/image` | Файл последнего screenshot BG compositions. |
| `GET` | `/api/db/archetypes` | SQL-backed список последних HSReplay archetype snapshots. |
| `GET` | `/api/db/archetypes/{id}` | Детали архетипа: summary, mulligan, matchups, decks, history. |
| `GET` | `/api/db/archetypes/{id}/mulligan` | Mulligan guide архетипа. |
| `GET` | `/api/db/archetypes/{id}/matchups` | Матчапы архетипа. |
| `GET` | `/api/db/archetypes/{id}/decks` | Сборки архетипа, опционально с картами. |
| `GET` | `/api/db/archetypes/{id}/history` | Popularity/winrate time series. |

## API v1

Обзор и время последнего публичного обновления используют индекс метаданных
по версии файла. Они повторно проверяют, какой канал публикации сейчас доступен.
Для сравнения дат учитывается часовой пояс. Повреждённый или устаревший индекс
восстанавливается из исходного файла. Содержимое отчётов проверяет отдельный
проход полной диагностики. Ответ `/health` показывает, что процесс обслуживает
запросы. Для оценки свежести проверяйте `/v1/health` и фактические даты срезов.

Версионированные endpoints добавлены независимо от legacy API. Старые `/datasets/*` и `/api/*` не редиректятся и сохраняют прежнюю форму JSON.

| Method | Path | Data |
| --- | --- | --- |
| `GET` | `/v1/constructed/decks` | Колоды Phoenix и архив, для отдельных источников сохранён старый индекс. |
| `GET` | `/v1/constructed/deck-radar` | Beta: новые точные deckstrings из HSGuru streamer snapshots, отфильтрованные против current HSGuru catalog; `status=candidate|confirmed`. |
| `GET` | `/v1/constructed/archetypes` | Последние успешные snapshots архетипов. |
| `GET` | `/v1/battlegrounds/heroes` | Solo/duos герои с пагинацией. |
| `GET` | `/v1/battlegrounds/heroes/compositions` | Композиции каждого героя одним ответом (игры, среднее место, распределение мест, трайбы). |
| `GET` | `/v1/battlegrounds/heroes/stats` | Герои HSReplay одного среза MMR/периода: тир, среднее место, топ-1, топ-4, выбор, броня, сила героя, ключевые существа, лучший состав. |
| `GET` | `/v1/battlegrounds/heroes/stats/slices` | Какие срезы статистики героев сохранены и их `stale`. |
| `GET` | `/v1/battlegrounds/minions` | Последний успешный snapshot существ. |
| `GET` | `/v1/battlegrounds/minions/stats` | Полная статистика HSReplay по всем существам среза: итоги обычной и золотой версии. |
| `GET` | `/v1/battlegrounds/minions/stats/slices` | Какие срезы MMR/периода сохранены и когда обновлены. |
| `GET` | `/v1/battlegrounds/minions/{minion}/stats` | Страница существа как на HSReplay: по ходам, позиции, покупки, медианы. |
| `GET` | `/v1/battlegrounds/minions/{minion}/stats/history` | История итогов существа по снимкам («как изменилось»). |
| `GET` | `/v1/battlegrounds/timewarped` | Хрономальные карты HSReplay одного среза MMR/периода: тир, среднее место, распределение мест, топ-1, выбор, популярность. |
| `GET` | `/v1/battlegrounds/timewarped/slices` | Какие срезы хрономальных карт сохранены, их уровень данных и `stale`. |
| `GET` | `/v1/arena/classes` | Классы арены из выбранного кешированного источника. |
| `GET` | `/v1/arena/cards` | Компактные строки карт Арены: только запрошенные поля, признак среза в `meta`. |
| `GET` | `/v1/sources` | Типизированный каталог источников. |
| `GET` | `/v1/datasets` | Состояние кешей всех источников. |
| `GET` | `/v1/health` | Диагностика в v1-конверте; HTTP-кеш выключен. Сама диагностика — снимок процесса: до 15 с отдаётся как есть, до 10 мин отдаётся сразу и обновляется в фоне; возраст в `X-Health-Snapshot-Age`. |
| `GET` | `/v1/system/parsing-reliability` | Честная надёжность и проверенная полнота за 24h, 7d и 30d; `no-store`. |

Старые `/v1/bg/*` и `/v1/system/{sources,datasets,health}` остаются
deprecated aliases и возвращают тот же JSON.

### `GET /v1/sources`: русские подписи и расписание

Каждая строка (и `/v1/system/sources`, `/api/v1/sources`) кроме прежних полей
содержит подписи для панели. Словарь живёт в `app/source_labels_ru.py`; тест
полноты не даёт добавить источник без русской подписи.

| Поле | Тип | Смысл |
| --- | --- | --- |
| `site_name` | `string` | Название сайта-источника (`HSReplay`, `Firestone`, ...). |
| `site_url` | `string` | `https://`-ссылка на сайт. |
| `group_ru` | `string` | Группа («Поля сражений», «Арена», «Мета», ...). |
| `title_ru` | `string` | Уникальное название среза: ранг, период, режим, MMR. |
| `description_ru` | `string` | Что собираем, по-русски. |
| `schedule_label` | `string` | Основное расписание из `build_schedule_inventory`; `Отключён` у отключённого источника, `Расписание не задано` без расписания. |
| `recovery_schedule_label` | `string` | Расписание восстановления; поле отсутствует, когда его нет (ответ без `null`-полей). |

Поля только добавлены, прежние не менялись. Те же поля есть в `/v1/datasets`.

Все v1-ответы используют конверт:

```json
{
  "data": [],
  "meta": {
    "source_id": "hsreplay_archetypes",
    "fetched_at": "2026-07-12T08:00:00+00:00",
    "stale": false,
    "count": 42,
    "limit": 100,
    "offset": 0
  }
}
```

Большинство публичных `GET /v1/*`, `GET /api/*` и `GET /datasets*` возвращают:

```http
Cache-Control: public, max-age=300, stale-while-revalidate=600
ETag: "..."
```

`ETag` учитывает путь, query string и время актуального snapshot/dataset. Условный запрос с `If-None-Match` возвращает `304` без тела. `/health`, `/v1/health`, `/v1/system/health`, `/v1/system/parsing-reliability`, `/ops`, `/admin` и `/ui` исключены из публичного кеша.

### `GET /v1/system/parsing-reliability`

Отчёт пересчитывается при обращении. Первые одновременные запросы разделяют
один расчёт. В течение 15 секунд используется готовый результат, затем
запускается фоновое обновление. Возраст последнего расчёта в секундах
передаётся в `X-Reliability-Snapshot-Age`. Если прошло 10 минут,
требуется новый расчёт. При недоступности SQLite в этот момент вернётся
`503` с `Retry-After`.

Отчёт содержит независимые окна `24h`, `7d` и `30d`. LKG означает
доступность старого набора и не попадает в `fresh_published` или
`verified_completeness.complete_fresh`. Ответ всегда имеет
`Cache-Control: no-store`.

`full_fresh_rate_pct` измеряет надёжность парсера только для eligible-попыток.
`end_to_end_fresh_rate_pct` дополнительно включает в знаменатель доказанные
`upstream_pending_attempts`: источник ещё не выпустил артефакт, поэтому это не
ошибка парсера, но свежих данных у пользователя всё равно нет.

`outcome_recovery` объясняет исторические `provisional` и `lkg_served`, не
удаляя их из исходного окна и SLO-знаменателя. Для каждого типа сумма
`recovered_to_fresh + reclassified_upstream_pending + unresolved` строго равна
`events` и соответствующему значению в `counts`. Переклассификация upstream
означает только доказанную задержку публикации: обслуживаемые данные всё ещё
были несвежими.

Поля `verified_completeness`:

| Поле | Знаменатель и смысл |
| --- | --- |
| `instrumented_sources / catalog_sources` | Охват completeness-телеметрией текущего operational-каталога. Отсутствие строгого retrieval-доказательства даёт `unknown`, а не успех. |
| `observed_instrumented_sources / instrumented_sources` | Сколько инструментированных источников реально наблюдалось в окне. |
| `tracked_attempts / eligible_attempts` | Доля parser-attempts с явным completeness-состоянием; отсутствие строгого evidence сохраняется как `unknown`, включая влияние terminal deficits на знаменатель. |
| `complete_fresh / tracked_attempts` | Взвешенный процент попыток: опубликован новый кандидат, retrieval полный и freshness доказана. |
| `states` | Число `complete`, доказанно `incomplete` и `unknown`; сумма равна `tracked_attempts`. |
| `macro_complete_fresh_rate_pct` | Невзвешенное среднее per-source rates по всем инструментированным источникам; ненаблюдавшийся источник даёт 0. |
| `macro_target_met` | Результат точного сравнения неокруглённого среднего per-source rates с целью 99%; интерфейс не восстанавливает его из округлённого процента. |
| `worst_observed_source_rate_pct` | Худший rate среди реально наблюдавшихся инструментированных источников. |
| `sources_meeting_target / instrumented_sources` | Доля источников, каждый из которых отдельно выполняет цель 99%. |
| `objective_status` | `met` только при полном измеряемом окне и прохождении всех coverage/rate gates; иначе `collecting` или `miss`. |

Поля `scheduled_reliability`:

| Поле | Смысл |
| --- | --- |
| `schedule_coverage_ratio` | Доля primary-расписаний, уже подключённых к durable ledger. |
| `temporal_coverage_ratio` | Доля выбранного окна между `coverage_started_at` и непрерывным `materialized_through`. |
| `due_slots` | Eligible-слоты, дедлайн которых уже наступил. |
| `on_time_fresh` | Новая публикация завершена не позже дедлайна. |
| `on_time_upstream_pending` | До дедлайна независимо подтверждено, что upstream ещё не опубликовал нужный артефакт. Не считается `missing` или parser failure. |
| `on_time_nonfresh` | До дедлайна был terminal, но не fresh publication. |
| `late` | Первый пригодный terminal появился только после дедлайна. |
| `missing` | После дедлайна нет ни одного non-skipped terminal. |
| `excluded_slots` | Сохранённые, но не включённые в знаменатель решения (`section-disabled` или `operationally-disabled`). |
| `parser_eligible_due_slots` | `due_slots` без `on_time_upstream_pending`; знаменатель условной надёжности парсера. |
| `parser_on_time_fresh_rate_pct` | Доля своевременных fresh-публикаций после исключения только независимо доказанного отсутствия upstream. |

Граница 99% проверяется по целым счётчикам до округления. Ledger охватывает все
15 primary-расписаний и обнаруживает полностью не стартовавшие запуски;
условный post-patch timer вне активного окна материализуется как исключённый.
Пока выбранное временное окно не накоплено полностью, `ledger_status=partial`,
а его `measurement_status` и `objective_status` остаются `collecting`.

### `GET /health`

Публичный liveness endpoint. Он специально минимальный: подробные diagnostics перенесены в `/ops/health`.

```json
{
  "ok": true,
  "serving_ok": true,
  "degraded": false,
  "checked_at": "2026-06-07T21:34:41.682806+00:00"
}
```

### `GET /sources`

Query parameters:

| Parameter | Type | Описание |
| --- | --- | --- |
| `site` | string | Фильтр по сайту: `hsreplay`, `hsguru`, `firestone`, `metastats`, `vicious-syndicate`, `hearthstone-decks`, `heartharena`. |
| `category` | string | Фильтр по категории: `ranked`, `meta`, `matchups`, `arena`, `battlegrounds`, `streamer_decks`. |

Пример:

```bash
curl -s "https://api.kolodahearthstone.com/sources?site=hsreplay" | jq .
```

Ответ:

```json
{
  "sources": [
    {
      "id": "hsreplay_meta_archetypes_legend_eu_1d",
      "site": "hsreplay",
      "category": "ranked",
      "url": "https://hsreplay.net/meta/#rankRange=LEGEND&tab=archetypes&region=REGION_EU&timeFrame=LAST_1_DAY&popularitySortBy=rank51",
      "fetch_url": "https://hsreplay.net/meta/",
      "fragment": "rankRange=LEGEND&tab=archetypes&region=REGION_EU&timeFrame=LAST_1_DAY&popularitySortBy=rank51",
      "description": "HSReplay meta archetypes grouped by class, Legend EU, last 1 day.",
      "status": {
        "state": "ok",
        "fetched_at": "2026-06-07T21:31:29.446191+00:00",
        "backend": "hsreplay_meta_api"
      },
      "has_dataset": true,
      "dataset_fetched_at": "2026-06-07T21:31:29.446191+00:00",
      "upstream_freshness": {
        "status": "fresh",
        "age_seconds": 3600,
        "body_as_of": "2026-06-07T20:31:29.446191+00:00"
      },
      "fresh_only_eligible": true
    }
  ]
}
```

### `GET /datasets/{source_id}`

Основной endpoint потребления данных. Верхний уровень содержит состояние последнего успешного refresh; данные лежат в `data.structured`.

```json
{
  "state": "ok",
  "fetched_at": "2026-06-07T21:33:28.080730+00:00",
  "http_status": 200,
  "final_url": "https://hsreplay.net/cards/#rankRange=GOLD&sortBy=includedPopularity&timeRange=LAST_14_DAYS",
  "content_length": 514780,
  "backend": "hsreplay_cards_api",
  "data": {
    "source_id": "hsreplay_cards_legend_included_popularity",
    "site": "hsreplay",
    "category": "ranked",
    "title": "HSReplay cards, Gold rank, 14 days, sorted by included popularity.",
    "structured": {
      "type": "card_stats",
      "cards": []
    },
    "schema_validation": {
      "ok": true,
      "type": "card_stats",
      "validated": true
    },
    "counts": {
      "tables": 0,
      "json_scripts": 0,
      "deck_codes": 0,
      "links": 0,
      "text_lines": 0,
      "api_bytes": 514780
    }
  }
}
```

Если live refresh упал, но старый cache рабочий, endpoint обычно может продолжать
отдавать старый dataset. В status тогда появляются `serving_cached_dataset`,
`effective_state=ok_cached`, `last_refresh_state`, `last_refresh_error`,
`cached_dataset_age_hours`. Это не ломает публичный `/health`, но видно в
`/ops/health`, `/ops/summary` и `python -m app.cli freshness-check`. Исключение —
четыре HSReplay daily meta-среза: `hsreplay_meta_archetypes_legend_eu_1d`,
`hsreplay_meta_top_1000_legend_1d_firecrawl`, `hsreplay_meta_legend_1d_firecrawl`
и `hsreplay_meta_diamond_4to1_1d_firecrawl`. Для них старый или непроверенный
LKG не считается fresh-only: при отсутствии
`data.structured.upstream_freshness.status="fresh"` dataset endpoint возвращает
`503` с причиной, а не маскирует проблему успешным HTTP 200.

Для источников, которые временно не публикуют полноценные upstream-данные,
structured/status diagnostics содержат `upstream_state`. Например,
`vicious_syndicate_live_beta` использует `upstream_unclassified`, пока Firebase
после выхода дополнения содержит только агрегаты `Other <Class>`; такие строки
не выдаются как реальные архетипы и кандидат не проходит publish-gate. Последний
полный Radar использует `upstream_stale`, если его issue отстаёт от последнего
Data Reaper report. Во время незавершённой публикации новый кандидат и status
получают `upstream_publication_pending`, а прежний полный snapshot отдаётся
только как явный LKG (`serving_cached_dataset=true`,
`fresh_candidate_published=false`). Известные официальные radar URL сначала
проверяются дешёвым direct-readiness запросом; платные fallback-провайдеры для
подтверждённо отсутствующего upstream-файла не вызываются. Пустой, повреждённый
или смешанный граф по-прежнему блокируется contract-gate.

#### `GET /datasets/hearthstone_decks`

Возвращает 20 Standard и 20 Wild Legend-постов. Основной маршрут выполняет
ровно два прямых WordPress REST GET для категорий `3` и `13`. Поля включают
`wordpress_post_id`, `published_at`, `modified_at`, `title`, `url`, `format`,
`archetype`, `rank`, `player`, `score`, `deck_code`, `deck_code_status` и
provenance. REST-кандидат проходит проверку структуры и декодирование deck
codes. Для отсутствующего кода разрешены LKG и точечный detail fetch; при
отказе REST целиком используется валидированный HTML fallback.

Верхнеуровневые поля `data.structured` показывают `fetch_strategy`,
`wordpress_rest_requests`, `html_list_pages`, `cached_deck_codes_reused`,
`deck_code_fill_rate`, `standard_count` и `wild_count`. К публикации допускаются
ровно 40 строк и не менее 95% заполненных deck codes; иначе продолжает
обслуживаться предыдущий LKG.

#### `GET /datasets/firestone_standard` и `GET /datasets/firestone_wild`

Каждый источник возвращает массивы Firestone `decks[]` и `archetypes[]`
для своего формата на Легенде за `last-patch`. Парсер параллельно делает два прямых CDN GET к
ZeroToHeroes и не использует Scrape.do, Firecrawl, Bright Data, Scrapfly или
residential proxy. Общие поля строки: `archetype_id`, `archetype_name`,
`player_class`, `games`, `wins`, `winrate`, `core_cards`, `hero_card_ids`;
колода также содержит `decklist`/`deck_code` и `card_variations`. `winrate` —
доля в диапазоне `0..1`, не процент `0..100`.

Контракт требует минимум 20 строк суммарно, минимум 10 колод и 10 архетипов,
оба metadata-блока и прохождение schema, semantic и regression gates.
`last_updated` каждого среза должен быть timezone-aware ISO не старше 36 часов
и не более чем на 6 часов впереди серверного времени; регрессия числа строк
считается отдельно для `decks` и `archetypes`. Если один CDN-срез невалиден или
контракт не выполнен, новый snapshot не публикуется и endpoint продолжает
отдавать LKG.

```bash
# Запускайте отдельно внутри штатного production-контейнера.
docker exec hs-data-api python -m app.cli refresh \
  --source hearthstone_decks --require-all-ok
docker exec -e HS_FIRESTONE_STANDARD_AUTHORIZED=true hs-data-api \
  python -m app.cli refresh \
  --source firestone_standard --require-all-ok
docker exec -e HS_FIRESTONE_WILD_AUTHORIZED=true hs-data-api \
  python -m app.cli refresh \
  --source firestone_wild --require-all-ok
```

Для автоматического сбора Docker Compose читает эти флаги из
`/etc/hs-data-api-firestone-constructed.env`. Путь можно задать
через `HS_FIRESTONE_CONSTRUCTED_ENV_FILE`.

> Источники Firestone для Стандарта и Вольного нельзя включать в публичном или коммерческом production
> без письменного разрешения Firestone/ZeroToHeroes. См.
> [Firestone Terms of Service](https://github.com/Zero-to-Heroes/firestone/blob/master/tos.md).
> По умолчанию `HS_FIRESTONE_STANDARD_AUTHORIZED` и
> `HS_FIRESTONE_WILD_AUTHORIZED` выключены. Сетевой fetch и
> scheduled refresh заблокированы, старый кэш не выдаётся через dataset/demo/v1,
> а источник не входит в denominator verified completeness. Флаг `true` —
> явное подтверждение оператора, что необходимое разрешение получено.

Опциональная сессия Vicious Syndicate хранится отдельно от HSReplay и
используется только при запросах к домену `vicioussyndicate.com`:

```bash
python -m app.cli vicious-import-storage /secure/path/vicious-cookies.json
python -m app.cli refresh --source vicious_syndicate_radars
python -m app.cli refresh --source vicious_syndicate_live_beta
```

Файл сохраняется с правами `0600` по пути
`VICIOUS_SYNDICATE_STORAGE_PATH` (по умолчанию
`/var/lib/hs-data-api/vicious-syndicate-auth.json`). Cookies помогают пройти
сессионную защиту страниц, но не превращают устаревшие или ещё не
классифицированные upstream-данные в валидный dataset.

Отдельный Docker timer проверяет Vicious каждые два часа:

```bash
systemctl list-timers hs-data-api-docker-refresh-vicious-syndicate.timer
systemctl start hs-data-api-docker-refresh-vicious-syndicate.service
```

### Колоды стримеров HSReplay

При включённом Phoenix запросы GET и HEAD к `/datasets/hsreplay_streamer_decks`
возвращают одну проверенную версию. Время в `publication.published_at` и
`fetched_at` относится к получению данных. Поле `publication.stale` учитывает
заданный для источника срок актуальности и время каждого непустого формата.
Поле `publication.serving_cached_dataset` показывает, сохранилось ли содержимое
всего прежнего файла после ошибки. Значение `null` означает, что состояние
задания не удалось сопоставить с выбранной версией. Если обновилась только
часть форматов, смотрите `data.structured.formats.<format>.kept_previous` и
`fetched_at` для каждого формата. Ошибка поставщика сама по себе не меняет
возраст исправного снимка.

Для колоды проверяется время последней партии и её принадлежность к 72-часовому
окну на момент сбора. Более ранняя публикация доступна для чтения с отметкой
об устаревании. Переносить её в очередной сбор за пределами окна нельзя.
Если источник отдал непригодное время первой партии, значение `first_played_at`
пустое и поле `first_played_at_issue` содержит `invalid_time` или
`after_last_play`. Время последней игры и фактические результаты сохраняются.
У потасовки допустимы колоды Вольного формата.

Ответ с данными содержит `Cache-Control: no-cache`. Клиент может передать
ETag в `If-None-Match`. Когда снимок устаревает или API переходит
на сохранённую копию, ETag меняется даже при неизменном файле. Повреждённая публикация даёт HTTP 503 с `Cache-Control: no-store`.

### `GET /api/bg/trinkets`

Публичный маршрут для `bg.kolodahearthstone.ru` возвращает выбранный срез и сохраняет варианты одной карты по расе. Для верхнего 1% за семь дней он объединяет `hsreplay_battlegrounds_trinkets_lesser` и `hsreplay_battlegrounds_trinkets_greater`. При фильтрации по одному из двух типов нужен только соответствующий источник. Остальные девять срезов используют по одному общему файлу для обоих типов.

Каждый источник читается по правилам публикации `/datasets/{source_id}`. При закрытии раннего окна ответ переключается на проверенную полную версию. Если отсутствует хотя бы одна нужная часть или данные не проходят проверку, маршрут возвращает HTTP 503 с `Cache-Control: no-store`. Поле `source_fetched_at` содержит даты участвующих публикаций. Поля `fetched_at` и `oldest_fetched_at` показывают последнюю и самую раннюю из этих дат соответственно. Для GET и HEAD значение ETag зависит от фактического ответа, включая выбор версии и фильтры. Проверка `If-None-Match` выполняется после проверки данных.

Query parameters:

| Parameter | Type | Описание |
| --- | --- | --- |
| `mmr` | `ALL`, `TOP_50_PERCENT`, `TOP_20_PERCENT`, `TOP_5_PERCENT`, `TOP_1_PERCENT` | Рейтинг. По умолчанию `TOP_1_PERCENT`. |
| `timeRange` | `CURRENT_BATTLEGROUNDS_PATCH`, `LAST_7_DAYS` | Период. По умолчанию `LAST_7_DAYS`. |
| `trinket_tier` | `all`, `lesser`, `greater` | Фильтр по малым/большим аксессуарам. По умолчанию `all`. |
| `active_only` | boolean | Показывать только строки с `pick_rate` или `avg_placement`. По умолчанию `true`. |

Важные поля строки:

| Field | Описание |
| --- | --- |
| `trinket_tier` / `type` | Lesser или Greater. |
| `tier` | HSReplay tier-группа (`S`, `A`, `B`...), если есть в странице. |
| `cost` | Число на медальоне аксессуара. |
| `tribe`, `race`, `tribe_ru` | Вариант расы для карт вроде `Colorful Compass`. |
| `variant_key` | Стабильный ключ варианта: не дедупить Compass только по `name`. |

Пример:

```bash
curl -s "https://api.kolodahearthstone.com/api/bg/trinkets?trinket_tier=lesser" | jq '.trinkets[] | select(.name=="Colorful Compass")'
```

### `GET /datasets/hsreplay_battlegrounds_comps`

HSReplay BG strategies парсятся через Firecrawl: список стратегий берется с `/battlegrounds/comps/`, затем каждая detail-страница обогащает карточку стратегии.

Ключевые поля `data.structured.comps[]`:

| Field | Описание |
| --- | --- |
| `tier` | HSReplay tier стратегии (`S`, `A`, `B`...). |
| `name` | Семейство стратегии, например `Mechs`. |
| `title` / `strategy_title` | Полное название, например `Mechs - Magnetics`. |
| `difficulty` | Сложность HSReplay: `Easy`, `Medium`, `Hard`. |
| `main_cards` / `core_cards` | Ключевые карты стратегии. |
| `additional_cards` / `addon_cards` | Дополнительные синергичные карты. |
| `when_to_commit_cards` | Карты из блока `When to Commit`; использовать как “когда выходить в стратегию”. |
| `enabler_cards` | Карты из блока `Common Enablers`. |
| `how_to_play_cards` | Карты, упомянутые в гайде `How to Play`. |

Пример:

```bash
curl -s "https://api.kolodahearthstone.com/datasets/hsreplay_battlegrounds_comps" \
  | jq '.data.structured.comps[] | {tier, title, difficulty, core: [.main_cards[].name], when: [.when_to_commit_cards[].name]}'
```

## HSGuru Archetype Catalogs

При включённом Phoenix запросы `GET /v1/hsguru/meta` и
`GET /v1/hsguru/archetypes` используют одну проверенную копию матрицы в каждом
процессе API. Замена файла сбрасывает эту копию, даже если его размер и дата
модификации совпадают. Запрос проверяет дату среза и состояние последнего
обновления заново. Поле `meta.stale` относится к возрасту выбранных данных.
При неудачной попытке с пригодной предыдущей версией оба поля
`meta.serving_cached_dataset` и `meta.cached_after_failure` равны `true`.
У полноценной матрицы, которую обновляют по частям, флаг
`meta.fresh_candidate_published` остаётся `false`. Если состояние относится
к другой версии или повреждено, оба признака кеша опускаются, свежесть новой
публикации не подтверждается.

Перед повторным использованием матрицы проверяются источник, даты, фильтры,
число и уникальность срезов, их строки и каталог обоих форматов. Снимок,
который не прошёл проверку, не учитывается как доступные данные при отказе.
Без пригодного снимка оба запроса возвращают HTTP 503.

Полный ответ `GET /datasets/hsguru_meta_matrix` проходит ту же проверку.
Его `ETag` относится к версии файла. Обновление колод в каталоге меняет
версию даже при неизменной дате статистики. При совпадении `If-None-Match`
API возвращает HTTP 304 без повторной сериализации матрицы. Если чтение или
проверка не удались, ответ HTTP 503 не кешируется.

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsguru/archetypes` | Каталог архетипов текущего окна; с `period=black_empire_ban` — окна Bans, с `period=patch_<версия>` — текущего патча HSGuru (номер не зашит: это патч последнего прогона матрицы, он же `meta.current_patch_period`; `null`, если отдельного каталога патча нет; предыдущий патч отвечает 422 с `allowed_periods`). Опубликованные окна — `meta.available_periods`. Фильтры: `format`, `q`, `min_games` (по умолчанию 10), `has_decks`, `sort`, `order`, `limit`, `offset` |

Строка архетипа: `format`, `archetype`, `games`, `winrate`, `popularity_pct`,
`avg_turns`, `avg_duration_minutes`, `climbing_speed_stars_per_hour`,
`archetype_url`, `decks_url`, `decks[]`, `deck_count`, `has_decks` и поля
происхождения сборок:

- `decks_period` — окно, из которого взяты сборки (`null` без сборок);
- `decks_source` — `stats` (страница `/decks`, сборки от 50 игр), `replays`
  (реальные колоды из публичных реплеев, без `games`/`win_rate`) или
  `mixed`;
- `decks_fallback` — `true`, если сборки не из окна каталога или из реплеев.

Подробнее: [DATA_CATALOG.md](DATA_CATALOG.md).

```bash
curl -s "https://api.kolodahearthstone.com/v1/hsguru/archetypes?period=black_empire_ban&format=standard&limit=5" \
  | jq '.data[] | {archetype, games, deck_count, decks_period, decks_source, decks_fallback}'
```

### Анализ архетипа HSGuru

`GET /v1/hsguru/archetypes/analysis?format=standard&archetype=Tempo%20Mage`
возвращает одну опубликованную пару «формат и название». Форматы `standard`
и `wild` различаются, регистр и внешние пробелы в названии игнорируются.
В анализе используются `rank=legend`, `period=past_week`. Список публикации
может отличаться от текущего списка меты. Выборки с другими параметрами
и наблюдения из других периодов не объединяются.

Для Phoenix обработчик сверяет источник, схему, состав выборки, показатели
и времена обоих компонентов. Общая дата строки соответствует более раннему
из доступных наблюдений. Время файла означает начало сбора и может быть
раньше отдельных наблюдений. Неполные данные, истёкший срок 36 часов или
неподтверждённое обновление не получают признак свежей публикации. Корректная
предыдущая копия доступна с исходными датами. Проверенные малые выборки
`sparse_valid` могут не содержать статистики карт.

При локальной паузе Phoenix сбор прекращается. Поле `http_status` остаётся
пустым, а `provider_failures_this_run` и `provider_failures_total` не растут
из-за паузы. У начатой ранее задачи, которая не успела выполнить ни одного
запроса, сохраняются время контрольной точки и уже полученные строки.
Новый план или изменение состава меты записываются один раз. Если перед
паузой удалось получить часть данных, эта часть сохраняется для продолжения.
Реальный отказ сервиса учитывается в лимите ошибок.

Пустое название даёт 422. Если пары нет в корректной публикации, ответ будет
404. Если саму публикацию нельзя проверить, ответ будет 503. Содержимое
`GET /datasets/hsguru_archetype_analysis` и его `ETag` зависят от проверенной
версии файла. Изменение при той же дате получения также меняет `ETag`.
Одиночный анализ читает свежий статус отдельно и возвращается с `no-store`.

## Срезы меты HSGuru с противником и регионом

`GET /v1/hsguru/meta/slice` отдаёт один срез страницы HSGuru `/meta`, который
Phoenix загрузил в PostgreSQL (`phoenix_import.phoenix_meta_members` и
`phoenix_import.archetype_meta`). Запрос только читает базу и не обращается к
HSGuru.

| Параметр | Значения |
| --- | --- |
| `format` | `standard` (по умолчанию), `wild`, `brawl` (Потасовка) |
| `rank` | `all`, `bronze_plat`, `diamond_4to1`, `diamond_to_legend` (по умолчанию), `legend`, `top_5k`, `top_legend`, `top_500`, `top_100` |
| `period` | `past_3_hours`, `past_6_hours`, `past_day`, `past_3_days`, `past_week` (по умолчанию), `past_2_weeks`, `past_30_days`, `patch_<версия>` или именованное событие HSGuru |
| `coin` | `any_player`, `going_first`, `on_coin` |
| `opponent_class` | `any` или класс заглавными буквами: `MAGE` |
| `region` | `any`, `EU`, `AM`, `AP`, `CN`, `unknown` |
| `mode` | `aggregated` (сводные данные) или `fresh` (свежие) |
| `min_games` | от 10 |

`data.items[]` содержит `archetype`, `winrate`, `popularity`, `games`, `turns`,
`duration_minutes` и `climbing_speed`. Доля `popularity` посчитана источником по
всему срезу и от `min_games` не зависит.

Собраны не все сочетания. Если срез не загружен или пуст, ответ остаётся `200`,
но `data.available` равен `false`, а `items` пуст: другой срез не
подставляется. `data.dimensions` перечисляет значения каждого фильтра, которые
встречаются в выбранном формате; `available` показывает, есть ли данные при
остальных выбранных фильтрах. Список срезов обновляется раз в минуту.
При `available: true` список `items` тоже может быть пуст: у среза есть
архетипы, но ни один не набрал `min_games`.

`meta.fetched_at` — время загрузки отданных строк, `meta.stale` становится
`true` через 24 часа. У среза, которого нет в базе, `fetched_at` равен `null`,
а `stale` — `true`. Неверный параметр возвращает `422`. Недоступная база и срез,
у которого строк меньше, чем архетипов в его списке, возвращают `503`. После
неудачного чтения списка срезов API отвечает `503` сразу и повторяет чтение
через 5 секунд. Ответ передаёт `Cache-Control: no-store`.

Таблицы создаёт импорт Phoenix, а не миграции. Миграция 028 выдаёт роли
`hs_data_reader` право чтения, только если таблицы уже есть. На новой базе
после первого импорта выполните её ещё раз: повторный запуск безопасен.

```bash
docker exec -i hs-data-postgres-1 psql -X -v ON_ERROR_STOP=1 -U hs_data_admin \
  -d hs_data < platform/sql/028_phoenix_meta_reader.sql
```

```bash
curl -s "https://api.kolodahearthstone.com/v1/hsguru/meta/slice?rank=legend&opponent_class=MAGE" \
  | jq '.data | {available, top: .items[:3], regions: .dimensions.region}'
```

## HSGuru Matchup Matrices

Подробно (что отдаёт HSGuru, срезы, TTL, расход Scrape.do): [HSGURU_MATCHUPS.md](HSGURU_MATCHUPS.md).

Источник `hsguru_matchups` (pipeline). Таймер
`hs-data-api-docker-refresh-hsguru-matchups.timer` каждый час в :10 читает
просроченные срезы `/matchups`. При заданном `HS_PHOENIX_SOCKET` сборщик
работает последовательно через локальный транспорт. При отказе он сохраняет
последние проверенные матрицы и их исходные даты. Отдельная ежедневная
очередь трёх отчётов о матчапах также проверяет общую паузу HSGuru перед
запуском браузера.

При активном Phoenix результат `access_blocked` для HSGuru или HSReplay
переводит повторное задание в `pause_provider`. Повтор, поставленный прежней
версией, завершается локально с `skipped`, без запуска парсера. Новые
плановые проверки продолжаются. Когда каждый источник группы получает
свежую штатную публикацию, цепочка восстановления закрывается. Для временных
ошибок транспорта интервалы отсчитываются от завершения попытки.

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsguru/matchups` | Матрица одного среза: `archetypes[]` (`archetype`, `class`, `games`, `winrate`, `popularity_pct`) по убыванию игр и `matchups[]` (`archetype`, `opponent`, `winrate`, `games`); `total_games`, `checked_at`, `changed_at`, `stale`, `source_url`. `meta.available` — форматы, ранги, периоды, монетка, пресеты порогов, `default_period`, `current_period` |
| `GET /v1/hsguru/matchups/slices` | Все срезы с состоянием, временем чтения, числом архетипов и ячеек; `meta.last_run` и `meta.estimate` (кредиты в сутки) |

Параметры: `format` (`standard`, `wild`), `rank` (`all`, `top_legend`,
`top_5k`, `legend`, `diamond_to_legend`, `diamond_4to1`, `bronze_plat`),
`period` (из `meta.available.periods`; по умолчанию окно банов), `coin`
(только `any_player`: HSGuru не публикует матчапы по монетке, другие значения
— `422`), `min_games` (минимум игр ячейки, от 1), `min_archetype_games`
(минимум игр архетипа, от 1), `limit` (N самых популярных архетипов, до 200).
Несобранный срез — `404`.

```bash
curl -s "https://api.kolodahearthstone.com/v1/hsguru/matchups?format=standard&rank=legend&period=black_empire_ban&min_games=100&limit=2"
```

```json
{
  "data": {
    "format": "standard",
    "rank": "legend",
    "period": "black_empire_ban",
    "coin": "any_player",
    "min_games": 100,
    "min_archetype_games": 1,
    "total_games": 936588,
    "checked_at": "2026-10-25T16:31:28.884000+00:00",
    "changed_at": "2026-10-25T16:31:28.884000+00:00",
    "stale": false,
    "source_url": "https://www.hsguru.com/matchups?format=2&rank=legend&period=black_empire_ban&min_archetype_sample=1&min_matchup_sample=1",
    "archetypes": [
      {"archetype": "Aggro Warlock", "class": "WARLOCK", "games": 182401, "winrate": 56.5, "popularity_pct": 19.48},
      {"archetype": "C'Thun DH", "class": "DEMONHUNTER", "games": 121862, "winrate": 51.0, "popularity_pct": 13.01}
    ],
    "matchups": [
      {"archetype": "Aggro Warlock", "opponent": "Aggro Warlock", "winrate": 50.0, "games": 41382},
      {"archetype": "Aggro Warlock", "opponent": "C'Thun DH", "winrate": 54.3, "games": 26669},
      {"archetype": "C'Thun DH", "opponent": "Aggro Warlock", "winrate": 45.7, "games": 26669},
      {"archetype": "C'Thun DH", "opponent": "C'Thun DH", "winrate": 50.0, "games": 18124}
    ]
  },
  "meta": {
    "source_id": "hsguru_matchups",
    "fetched_at": "2026-10-25T16:31:28.884000+00:00",
    "stale": false,
    "count": 4,
    "available": {
      "formats": ["standard", "wild"],
      "ranks": ["all", "top_legend", "top_5k", "legend", "diamond_to_legend", "diamond_4to1", "bronze_plat"],
      "periods": ["past_3_hours", "past_6_hours", "past_day", "past_3_days", "past_week", "past_2_weeks", "past_30_days", "patch_36.6.3", "black_empire", "black_empire_ban"],
      "coins": ["any_player"],
      "min_games": [1, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000],
      "min_archetype_games": [1, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000],
      "current_period": "black_empire",
      "default_period": "black_empire_ban"
    }
  }
}
```

`/v1/hsguru/matchups/slices` отдаёт в `data[]` по строке на срез: `key`,
`format`, `rank`, `period`, `coin`, `active`, `state` (`ok`, `no_data`,
`failed`, `unavailable`, `pending`), `checked_at`, `changed_at`,
`total_games`, `archetypes`, `cells`, `stale`, `last_error`; в `meta` —
`available`, `last_run` (страницы, кредиты, `stop_reason`) и `estimate`
(кредиты в сутки по TTL).

## HSGuru Mulligan And Class Matchups

Подробное описание (что отдаёт HSGuru, срезы, очередь обновления, бюджет
Scrape.do, все параметры и поля): [HSGURU_MULLIGAN.md](HSGURU_MULLIGAN.md).

Источник `hsguru_mulligan` (pipeline). Таймер
`hs-data-api-docker-refresh-hsguru-mulligan.timer` каждый час читает самые
просроченные страницы `/card-stats`, `/archetype/<name>` и `/deck/<id>` для
архетипов `hsguru_meta_matrix` и колод каталогов HSGuru. Страницы идут
через Scrape.do по 40 параллельно, сначала без браузера (1 кредит);
FlareSolverr — запасной маршрут.

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsguru/mulligan` | Муллиган одного среза: `rows[]` с `card_id`, `dbf_id`, `card_name`, `mulligan_impact/count`, `drawn_impact/count`, `not_drawn_impact/count`, `kept_impact/count`; `games`, `changed_at`, `checked_at`, `stale` |
| `GET /v1/hsguru/class-matchups` | `rows[]` с `opponent_class`, `winrate`, `games`, `share_pct`; итог в `games`/`winrate` |
| `GET /v1/hsguru/mulligan/slices` | Какие срезы сохранены у архетипа или колоды |
| `GET /v1/hsguru/mulligan/history` | Снимки среза; с `card` — строка карты в каждом снимке |
| `GET /v1/hsguru/mulligan/coverage` | Покрытие и последние запуски с расходом Scrape.do (без кэша) |

Срез: ровно один из `archetype` (с `format`) или `deck_id`; `rank` (`all`,
`diamond_4to1`, `diamond_to_legend`, `legend`, `top_5k`, `top_legend`),
`period` (период HSGuru, включая `*_ban`, или `current`), `coin`
(`any_player`, `on_coin`, `going_first`), `opponent_class` (`any` или класс
заглавными буквами). Несобранный срез возвращает `404`.
В Phoenix период `current` берётся из той же проверенной матрицы, что и
в `/v1/hsguru/meta`. При её недоступности запрос текущего периода возвращает
`503` (в GraphQL код `SERVICE_UNAVAILABLE`). Явный период продолжает работать.
Несовпадение ссылки на снимок с выбранным срезом также означает временную
недоступность. Сервер не подставляет другую колоду, ранг или период.

Для истории действует тот же срок актуальности, что и для статистики среза.
У каждого элемента `/mulligan/slices` есть `stale`. Признак `meta.stale`
там установлен, если отсутствуют актуальные срезы. Все эти ответы передают
`Cache-Control: no-store`, поскольку возраст меняется без записи в базу.

## HSGuru Brawl And Esports

Описание наборов, полей и аудит покрытия HSGuru:
[DATA_CATALOG.md](DATA_CATALOG.md#hsguru-потасовка-и-киберспорт).

Источники `hsguru_brawl` (таймер `hs-data-api-docker-refresh-hsguru-brawl.timer`,
каждые 3 часа), `hsguru_esports_tournaments`, `hsguru_esports_points` и
`hsguru_esports_legacy` (таймер `hs-data-api-docker-refresh-hsguru-esports.timer`,
ежедневно; архив — не чаще раза в неделю). Вручную:
`python -m app.cli refresh-hsguru-brawl`,
`python -m app.cli refresh-hsguru-esports [--part tournaments|points|legacy] [--force-legacy]`.

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsguru/brawl/meta` | `items[]` архетипов Потасовки: `archetype`, `winrate`, `popularity`, `games`, `turns`, `duration_minutes`, `climbing_speed`; `rank`, `coin`, `opponent_class`, `total_games` |
| `GET /v1/hsguru/brawl/decks` | `items[]` колод: `archetype`, `class`, `deck_code`, `win_rate`, `games`, `url` |
| `GET /v1/hsguru/esports/upcoming` | `items[]`: `tournament_id`, `name`, `start_time`, `tags`, `url` |
| `GET /v1/hsguru/esports/tournaments` | Сводки турниров (пагинация): `winner`, `stages`, `players`, `top_archetypes`, `complete` |
| `GET /v1/hsguru/esports/tournaments/{tournament_id}` | Полный турнир: `stages[].standings[]`, `lineups[].decks[]`, `lineup_popularity`; неизвестный id — `404` |
| `GET /v1/hsguru/esports/points` | Сезон очков: `headers`, `items[]` (`rank`, `player`, колонки месяцев/турниров, `total`); без `season` — текущий год |
| `GET /v1/hsguru/esports/points/seasons` | Пары сезон × лидерборд и число игроков |
| `GET /v1/hsguru/esports/legacy/{table}` | `mt-stats`, `qualifier-stats` (`selector` — период), `mt-points` (`selector` — сезон); `options` — доступные значения |

Невалидный параметр — `422`, ещё не опубликованный набор — `503`. Все ответы —
конверт `/v1`: `data` и `meta` (`source_id`, `fetched_at`, `stale`, `count`,
для списков с пагинацией — `limit`, `offset`). Эксплуатация, расход и
ограничения: [HSGURU_BRAWL_ESPORTS.md](HSGURU_BRAWL_ESPORTS.md).

### `GET /v1/hsguru/brawl/meta`

| Parameter | Default | Описание |
| --- | --- | --- |
| `rank` | `all` | `all`, `top_legend` (Top 1k), `top_5k`, `legend`, `diamond_4to1`, `diamond_to_legend`, `bronze_plat`. В Потасовке почти все игры попадают в `all`. |
| `coin` | `any_player` | `any_player`, `on_coin`, `going_first`. |
| `opponent_class` | `any` | `any` или класс заглавными буквами (`MAGE`); собирается для `rank=all`. |
| `min_games` | `10` | Отбросить архетипы с меньшим числом игр. |

```json
{
  "data": {
    "rank": "all", "coin": "any_player", "opponent_class": "any",
    "min_games": 10, "total_games": 11740,
    "source_url": "https://www.hsguru.com/meta?format=-1&period=brawl&rank=all&min_games=10",
    "items": [
      {"archetype": "C'Thun Priest", "winrate": 72.6, "popularity": 21.0, "games": 2525,
       "turns": 9.2, "duration_minutes": 8.5, "climbing_speed": 3.21}
    ]
  },
  "meta": {"source_id": "hsguru_brawl", "fetched_at": "2026-10-25T16:28:34+00:00", "stale": false, "count": 72}
}
```

### `GET /v1/hsguru/brawl/decks`

| Parameter | Default | Описание |
| --- | --- | --- |
| `rank` | `all` | `all`, `legend`, `diamond_to_legend`. |
| `class` | — | Класс (`Priest`), без учёта регистра. |
| `archetype` | — | Точное название архетипа, без учёта регистра. |

```json
{
  "data": {
    "rank": "all", "min_games": 50,
    "items": [
      {"archetype": "Shaman", "class": "Shaman", "format": "Brawl",
       "deck_code": "AAEBAaoIAA/X6Qf87gfF8Afr8Af79QeT9geW+geJ+we3/ge//wfA/wf1/weAgQjegQidgggAAA==",
       "win_rate": 60.5, "games": 816, "url": "https://www.hsguru.com/deck/42479368"}
    ]
  },
  "meta": {"source_id": "hsguru_brawl", "stale": false, "count": 13}
}
```

### `GET /v1/hsguru/esports/upcoming`

Без параметров.

```json
{
  "data": {"items": [
    {"tournament_id": "6acf43976090a5001347461c", "name": "Aventa Cup #3 - 50€ Cashprize",
     "start_time": "2026-10-23T17:00:17+00:00", "tags": ["Open", "Bo3", "Europe"],
     "url": "https://www.hsguru.com/battlefy/tournament/6acf43976090a5001347461c"}
  ]},
  "meta": {"source_id": "hsguru_esports_tournaments", "stale": false, "count": 15}
}
```

### `GET /v1/hsguru/esports/tournaments`

| Parameter | Default | Описание |
| --- | --- | --- |
| `kind` | — | `tour_stop` (официальные MT) или `community` (стартовавшие за 14 дней из `/esports`). |
| `limit` | `50` | 1–500. |
| `offset` | `0` | Смещение. |
## HSGuru fun decks

With Phoenix enabled, the detector timestamps each candidate using the
observation in its actual streamer or catalog snapshot. An undated, future
or expired sample cannot extend retention. The envelope's `fetched_at` is
when the detector produced a publication. Individual `last_seen_at` values
can precede that date. Legacy runs used the detector clock for both dates.

When the streamer refresh is denied and the scheduled format has no newer
usable catalog, the job skips decoding and scoring. It reports the dependency
failure without an HTTP status of its own. A validated, nonempty copy of
that format remains readable with its original dates. A scheduled job exits
10 when serving such a copy and 1 when no usable copy exists. Empty inputs
cannot erase the last good publication. This does not imply active coverage
of other formats or that a historical copy is still current.

## HSGuru Streamers

The optional Legend 1000 recovery job runs its age and empty-window checks
before consulting local Phoenix health. A reported HSGuru cooldown, exhausted
daily quota or failed health check skips this tick via the first systemd
`ExecCondition`. It does not update the source status, record another HTTP
response or start the downstream containers. The next recovery tick rechecks
eligibility. The regular streamer schedule remains independent.

Подробно: [HSGURU_STREAMERS.md](HSGURU_STREAMERS.md). Источник
`hsguru_streamers` (pipeline). Таймер
`hs-data-api-docker-refresh-hsguru-streamers.timer` раз в 5 минут читает:

* `/streaming-now`;
* новые строки `/streamer-decks` — все форматы, ранги и окна;
* профили каналов Twitch — аватар, YouTube, X, Telegram и записи
  трансляций для VOD-ссылок.

Ответ — конверт `{ data, meta }`. `meta.count` — всего строк, которые
подходят под фильтры. `meta.fetched_at` — окончание последнего запуска.
`meta.stale` выставляется, если данные старше `stale_hours` источника (2 ч).

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsguru/streamers` | Стримеры с ссылками, эфиром и последними колодами |
| `GET /v1/hsguru/streamers/{streamer}` | Профиль, эфир, колоды по формату и классу (`facets`), записи (`vods`), последняя колода (`last_deck`) |
| `GET /v1/hsguru/streamers/{streamer}/decks` | Колоды стримера, новые сверху; в ответе ещё `streamer` |
| `GET /v1/hsguru/streamer-decks` | Колоды всех стримеров, новые сверху; у каждой `streamer` (`id`, `slug`, `display_name`, `avatar_url`) |
| `GET /v1/hsguru/streaming-now` | Кто в эфире, с какой колодой и в каком режиме; `meta.observed_at`, `meta.stale` (старше 20 минут); без кэша |
| `GET /v1/hsguru/streamers/coverage` | Число стримеров, профилей, колод, VOD, эфиров и последние запуски с расходом Scrape.do; без кэша |

`{streamer}` — Twitch login, ник HSGuru (без учёта регистра) или Twitch user
id. Неизвестный стример — `404`.

Параметры:

| Параметр | Где | Значения |
| --- | --- | --- |
| `format` | все списки | `standard`, `wild`, `classic`, `twist` |
| `player_class` | все списки | класс заглавными: `PRIEST`, `DEATHKNIGHT`, … |
| `days` | `/streamers` (30), `/streamers/{s}/decks` (0), `/streamer-decks` (7) | последняя игра за N дней; `0` — за всё время |
| `q` | `/streamers` | поиск по нику или логину |
| `language` | `/streamers`, `/streaming-now` | двухбуквенный язык эфира; HSGuru даёт только языки из `HS_HSGURU_STREAMERS_LANGUAGES` (по умолчанию `ru`) |
| `live` | `/streamers` | `true` — только те, кто сейчас в эфире |
| `sort` | `/streamers` | `active` (по умолчанию: в эфире, потом недавние), `followers`, `decks`, `rank` |
| `decks` | `/streamers` | сколько последних колод у каждого (0–10, по умолчанию 3) |
| `archetype`, `max_rank` | `/streamer-decks` | точное имя архетипа HSGuru; пик Легенды не хуже ранга |
| `mode`, `known` | `/streaming-now` | режим (`standard`, `battlegrounds`, …); `true` — только стримеры с колодами на HSGuru |
| `limit`, `offset` | все списки | страницы; `limit` до 100 (`/streamers`), 200 (колоды), 300 (эфиры) |

Колода: `deck_id`, `deck_code`, `archetype` (имя HSGuru), `player_class`,
`format`, `peak_rank`, `latest_rank`, `worst_rank` (`null` вне Легенды),
`wins`, `losses`, `games`, `winrate`, `last_played_at`, `first_seen_at`,
`hsguru_url`, `on_current_stream`, `stream_url`, `vod` (`url` с таймкодом,
`title`, `started_at`, `offset_seconds` — или `null`).

```bash
curl -s "https://api.kolodahearthstone.com/v1/hsguru/streamers?days=0&limit=1&decks=1" | jq .
```

Ответ живого прогона 25.10.2026; название эфира сокращено:

```json
{
  "data": [
    {"tournament_id": "6a6c88f821e3c30013db3d46",
     "name": "2026 Hearthstone Masters Tour Summer Championship", "kind": "tour_stop",
     "start_time": "2026-07-31T14:00:00+00:00", "complete": true,
     "players": 16, "lineups_complete": true,
     "stages": ["Group A", "Group B", "Group C", "Group D", "Top 8"],
     "winner": {"name": "demoshadow", "country": "UA"},
     "top_archetypes": [{"archetype": "Void Soul DH", "lineups": 16, "share": 1.0}]}
  ],
  "meta": {"source_id": "hsguru_esports_tournaments", "stale": false, "count": 32, "limit": 1, "offset": 0}
}
```

### `GET /v1/hsguru/esports/tournaments/{tournament_id}`

`tournament_id` — id Battlefy из списка. Неизвестный id — `404`.

```json
{
  "data": {
    "tournament_id": "6a6c88f821e3c30013db3d46", "kind": "tour_stop",
    "stages": [{"stage_id": "6a6f3a399e7a410019bde4e0", "name": "Top 8",
                "standings": [{"place": 1, "player": {"name": "demoshadow", "country": "UA"},
                               "score": "3 - 0", "wins": 3, "losses": 0}]}],
    "lineups": [{"player": {"name": "Che0nsu", "country": "KR"},
                 "decks": [{"archetype": "Void Soul DH", "class": "DEMONHUNTER",
                            "deck_code": "AAECAea5AwaongbNngaKqgeSqgeTqgfosQcM4fgFzp4G0J4G054G3v8GtpcHkr8Hlb8HxN0Hxt0Hx90HteEHAAA=",
                            "url": "https://www.hsguru.com/deck/41269302"}]}],
    "lineups_total": 16, "lineups_complete": true,
    "lineup_popularity": {"lineups": 16,
      "archetypes": [{"archetype": "Void Soul DH", "lineups": 16, "share": 1.0}],
      "classes": [{"class": "DEMONHUNTER", "lineups": 16, "share": 1.0}]},
    "complete": true, "reused": true
  },
  "meta": {"source_id": "hsguru_esports_tournaments", "stale": false, "count": 1}
}
```

### `GET /v1/hsguru/esports/points`

| Parameter | Default | Описание |
| --- | --- | --- |
| `season` | последний годовой | `2026`, `2026_summer`, `china_2026_spring` …; список — `/points/seasons`. |
| `leaderboard` | `STD` | `STD` или `BG_LL` (Battlegrounds). |
| `region` | — | `EU`, `AM`, `AP`, `CN`. |
| `limit` / `offset` | `500` / `0` | `limit` 1–3000. |

```json
{
  "data": {
    "season": "2026", "leaderboard": "STD", "leaderboard_label": "Standard",
    "headers": ["#", "Player", "January", "February", "March", "April", "May", "June", "Total"],
    "items": [{"rank": 1,
               "player": {"name": "Gaby59", "battletag": "Gaby59", "region": "EU", "country": "FR",
                          "profile_url": "https://www.hsguru.com/player-profile/Gaby59"},
               "january": 6, "february": 7, "march": 7, "april": 7, "may": 7, "june": 6, "total": 40}]
  },
  "meta": {"source_id": "hsguru_esports_points", "stale": false, "count": 227, "limit": 1, "offset": 0}
}
```

### `GET /v1/hsguru/esports/points/seasons`

```json
{
  "data": [{"season": "2026", "season_label": "2026", "leaderboard": "STD",
            "leaderboard_label": "Standard", "players": 1182}],
  "meta": {"source_id": "hsguru_esports_points", "stale": false, "count": 36}
}
```

### `GET /v1/hsguru/esports/legacy/{table}`

| Parameter | Default | Описание |
| --- | --- | --- |
| `table` | — | `mt-stats`, `qualifier-stats`, `mt-points`. |
| `selector` | `all` / новейший сезон | `qualifier-stats`: `current`, `all`, год или тур-стоп; `mt-points`: сезон (`2022_fall`). Доступные значения — `data.options`. |
| `limit` / `offset` | `500` / `0` | `limit` 1–5000. |

```json
{
  "data": {
    "table": "qualifier-stats", "options": ["current", "all", "2020", "2021", "2022"],
    "period": "2021", "headers": ["#", "Player", "Cups", "Top 8", "Top 16", "Winrate %"],
    "items": [{"rank": 1, "player": {"name": "Rine", "battletag": "Rine#21929"},
               "cups": 108, "top_8": 15, "top_16": 18, "winrate_pct": 70.57}]
  },
  "meta": {"source_id": "hsguru_esports_legacy", "stale": false, "count": 753, "limit": 1, "offset": 0}
}
## Повторные отказы через аккаунт HSReplay

После подтверждённой проверки интервал составляет не менее 30 минут.
Если после окончания паузы сайт повторяет проверку, интервал растёт до
часа, затем до двух часов. Более длительный срок из `Retry-After` действует
до суток. Локальные остановки не меняют счётчик. Ограничения сохраняются
между запусками и не зависят от даты UTC.

Успешный ответ через аккаунт или шесть часов тишины после истечения паузы
сбрасывают серию. У обычных HTTP 429 и ошибок сервиса собственные сроки.
Публичные запросы идут независимо от аккаунта. Подтверждение прав доступа
к отдельным отчётам проверяется отдельно.

## HSReplay Mulligan v2 (deck mulligan guide)

Подробно (эндпоинт HSReplay, набор колод, очередь, бюджет Scrape.do,
премиум-сессия, все поля, сравнение с HSGuru):
[HSREPLAY_MULLIGAN.md](HSREPLAY_MULLIGAN.md).

Источник `hsreplay_mulligan` (pipeline). Таймер
`hs-data-api-docker-refresh-hsreplay-mulligan.timer` каждые 3 часа (в :50 с
01:50) читает просроченные срезы `https://hsreplay.net/api/v1/mulligan/` для
топ-колод HSReplay Стандарта и Вольного на Легенде, Алмазе 4–1, Алмазе и
Бронзе–Золоте: `ALL`/`FIRST`/`COIN` × `last_30_days`/`current_patch`/
`current_expansion`. Запросы идут через Scrape.do без рендера (1 кредит),
не больше 5 параллельно, около 150 кредитов в сутки (UTC).

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsreplay/mulligan` | Муллиган одного среза колоды: `source: "hsreplay"`, `games`, `base_winrate`, `scope` (`deck`/`archetype`/`class`), `deck` (архетип, класс, список), `opponent_classes`, `premium_session`, `rows[]` с `dbf_id`, `card_id`, `card_name`, `keep_percentage`, `opening_hand_winrate`, `winrate_when_drawn`, `winrate_when_played`, `avg_turns_in_hand`, `avg_turn_played_on` и `opening_hand_impact`/`drawn_impact`/`played_impact` |
| `GET /v1/hsreplay/mulligan/decks` | Набор колод по формату и рангу: архетип, класс, игры, винрейт, причина выбора (`popular`/`winrate`), сколько срезов собрано, `deck_list` — карты колоды парами `[dbfId, count]` |
| `GET /v1/hsreplay/mulligan/slices` | Все срезы одной колоды: состояние, последняя проверка, премиум или нет |
| `GET /v1/hsreplay/mulligan/history` | Снимки среза; с `card` — строка карты в каждом снимке |
| `GET /v1/hsreplay/mulligan/coverage` | Покрытие, статус премиум-сессии, последние запуски с расходом Scrape.do (без кэша) |

Срез: `deck` (shortid HSReplay, обязательно), `format` (`standard`/`wild`,
необязательно), `rank` (`legend`, `diamond_4to1`, `diamond`, `bronze_gold`),
`initiative` (`all`, `first`, `coin`), `period` (`last_30_days`,
`current_patch`, `current_expansion`), `opponent_class` (`any` или класс
заглавными буквами). Несобранный срез — `404`. При недоступности премиум-среза
из-за блокировки или паузы API возвращает `503` с `detail.premium_session`.
В выдаче муллигана и выбора карт `premium_session` сохраняет отдельно код
ответа HSReplay (`http_status`), причину (`failure_reason_code`) и признак
локальной паузы (`local_hold`), если они известны. Код 403 означает
`access_blocked` и не подтверждает ошибку входа. Трактовка времени повторной
проверки приведена в [описании муллигана](HSREPLAY_MULLIGAN.md). Если у колоды в срезе нет игр (HSReplay 204), ответ `200`
с `no_data: true` и пустым `rows`.

```bash
curl -s "https://api.kolodahearthstone.com/v1/hsreplay/mulligan?deck=5Tf8XCaMoKKU7Fk4yaqa8c&rank=legend&initiative=coin" \
  | jq '.data | {source, games, base_winrate, scope, top: .rows[:3]}'
```
    {
      "id": 86728139,
      "slug": "moquaitv",
      "display_name": "MoquaiTV",
      "login": "moquaitv",
      "twitch_url": "https://www.twitch.tv/moquaitv",
      "youtube_url": null,
      "x_url": null,
      "links": [],
      "avatar_url": null,
      "followers": null,
      "language": null,
      "decks_total": 102,
      "last_played_at": "2026-10-25T16:24:05+00:00",
      "hsguru_url": "https://www.hsguru.com/streamer-decks?twitch_id=86728139",
      "live": {
        "platform": "twitch",
        "title": "[EU] Legend | WarlockStone",
        "viewers": 14,
        "mode": null,
        "language": null,
        "started_at": "2026-10-25T15:54:23.312736+00:00",
        "thumbnail_url": "https://static-cdn.jtvnw.net/previews-ttv/live_user_moquaitv-384x216.jpg",
        "stream_url": "https://www.twitch.tv/moquaitv",
        "observed_at": "2026-10-25T16:24:11.312736+00:00"
      },
      "window": { "decks": 33, "best_rank": 609, "last_played_at": "2026-10-25T16:24:05+00:00" },
      "recent_decks": [
        {
          "deck_id": 42692433,
          "deck_code": "AAECAa0GAufYB/OJCAnwnwSFhgevyQes2Qf04Afo8Qfh+gf7iQj8iQgAAA==",
          "archetype": "Thief Priest",
          "player_class": "PRIEST",
          "format": "standard",
          "peak_rank": 6623,
          "latest_rank": null,
          "worst_rank": 8560,
          "wins": 11,
          "losses": 8,
          "games": 19,
          "winrate": 57.9,
          "last_played_at": "2026-10-25T16:24:05+00:00",
          "hsguru_url": "https://www.hsguru.com/deck/42692433",
          "on_current_stream": true,
          "stream_url": "https://www.twitch.tv/moquaitv",
          "vod": null
        }
      ]
    }
  ],
  "meta": { "source_id": "hsguru_streamers", "fetched_at": "2026-10-25T16:26:22.512647+00:00", "stale": false, "count": 226, "limit": 1, "offset": 0 }
}
```

Колода с записью трансляции (`/v1/hsguru/streamers/nohandsgamer/decks`):

```json
{
  "deck_id": 42709303,
  "archetype": "Egg Priest",
  "player_class": "PRIEST",
  "format": "standard",
  "peak_rank": 20,
  "wins": 33,
  "losses": 17,
  "winrate": 66.0,
  "last_played_at": "2026-10-25T00:42:46+00:00",
  "on_current_stream": false,
  "vod": {
    "url": "https://www.twitch.tv/videos/2909721478?t=5h41m20s",
    "title": "Egg Priest going for #1 Legend !hsreplay",
    "started_at": "2026-10-24T18:56:26+00:00",
    "offset_seconds": 20480
  }
}
```

Эфир (`/v1/hsguru/streaming-now`): поля `live`, а ещё `login`,
`display_name`, `mode`, `mode_source` (`hsguru` или `deck`, если режим взят из
формата колоды эфира), `streamer` (профиль или `null`) и `current_deck`
(колода, сыгранная после начала эфира, или `null`).

## HSReplay: что берут из Раскопки (card choices)

Подробно (эндпоинт HSReplay, правила пулов, очередь, бюджет, все поля):
[HSREPLAY_CARD_CHOICES.md](HSREPLAY_CARD_CHOICES.md).

Источник `hsreplay_card_choices` (pipeline). Таймер
`hs-data-api-docker-refresh-hsreplay-card-choices.timer` раз в сутки (04:35
Europe/Warsaw) читает просроченные цели
`https://hsreplay.net/analytics/query/single_card_choices_by_winrate_v2/` —
50 самых играемых карт с выбором Стандарта и 10 Вольного на Легенде и
Бронзе–Золоте. Цель перечитывается раз в неделю и один раз через сутки после
патча. В режиме Phoenix задание читает срезы по очереди, до 40 запросов за запуск
с учётом проверки аккаунта. Локальная пауза не расходует запрос. Лимиты
старого режима Scrape.do составляют 40 кредитов за запуск и 60 за сутки UTC.

Для отдельных срезов `/v1/hsreplay/card-choices` и `/v1/hsreplay/mulligan`
методы GET и HEAD вычисляют ETag по текущему ответу. При изменении `stale`
прежний ETag даёт HTTP 200 даже без нового снимка. Пока ответ совпадает,
условный запрос возвращает HTTP 304. Клиенту передаётся `Cache-Control: no-cache`.

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsreplay/card-choices` | `card` (id или dbf), `format` (`standard`/`wild`, по умолчанию Стандарт, если карта в нём), `rank` (`legend`, `bronze_gold`; `diamond_4to1`, `diamond` — если включены). `data.card` (вид выбора `kind`, `name_ru`, текст), `data.stats` (`state`: `ok`/`no_data`/`not_collected`/`not_tracked`/состояние цели, `checked_at`, `as_of`, `stale`, `source_url`), `data.options[]` (вариант HSReplay: `popularity` — как часто берут, когда предложен, сумма > 100%; `win_rate`; `low_sample`; `undervalued`; `in_pool`), `data.pool` (полный пул из базы карт: `resolved`, `reason`, `class_dependent`, `cards[]` с `has_stats`, `tiers[]` для Добычи), `data.available` (собранные формат/ранг) |
| `GET /v1/hsreplay/card-choices/cards` | Все карты с выбором: `kind` (`discover`, `adapt`, `dredge`, `choose_one`, `excavate`), форматы, `has_hsreplay_stats`, собранные срезы |
| `GET /v1/hsreplay/card-choices/coverage` | Цели с данными по формату и рангу, последний запуск с расходом Scrape.do (без кэша) |

Неизвестная карта или карта без выбора — `404`. HSReplay не считает выборы
«Выберите эффект» и Добычи (отвечает 204): для них `stats.state` =
`not_tracked`, а пул (варианты, сокровища по уровням) отдаётся из базы карт.

```bash
curl -s "https://api.kolodahearthstone.com/v1/hsreplay/card-choices?card=CORE_YOP_001&rank=legend" \
  | jq '.data | {state: .stats.state, top: [.options[:3][] | {name_ru, popularity, win_rate, undervalued}]}'
```

## HSReplay: «Собирает» (Assemble)

Подробно (запрос HSReplay и его поля, проверки публикации, сборка текста, все
поля ответа): [HSREPLAY_ASSEMBLE.md](HSREPLAY_ASSEMBLE.md).

Источник `hsreplay_assemble` (pipeline). Таймер
`hs-data-api-docker-refresh-hsreplay-assemble.timer` каждые 6 часов читает
`https://hsreplay.net/analytics/query/assemble_choices_by_middle/` для Стандарта и
Вольного (Scrape.do без рендера, 1 кредит на формат, формат перечитывается,
когда чтению больше 20 ч или оно упало; не больше 6 кредитов в сутки UTC).
Снимок, не прошедший проверки, не публикуется: отдаётся прошлый.

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/hsreplay/assemble/cards` | `format` (`standard`/`wild`). 13 карт со «Собирает»: `card`, `formats`, `state` (`ok`/`no_data`/`not_collected`/`failed`), `checked_at`, `stale`, `bases_total`, `win_rate` |
| `GET /v1/hsreplay/assemble` | `card` (id или dbf), `format`, `base` (не указан — доноры у всех баз; `top` — только у первой; dbf — только у этой), `class` (необязательный класс игрока для `donor_pool`, иначе 422). Добавлено: `data.donor_pool_status` (`state` `ok`/`mismatch`/`unavailable`, `class_dependent`, `player_class`, `observed_pairs`, `uncovered_pairs`, `uncovered_offer_share`) и `bases[].donor_pool` (полный пул доноров выбранной базы, `has_stats`, два `options[]` с текстами; иначе `null`). `data.card` (+ `text`, `text_ru`), `data.stats`, `data.summary`, `data.bases[]` с `offer_rate`, `win_rate`, `donors_total`, `donors[]` и у каждого донора два `options[]` (`half` `effect`/`trigger`, `text.ru`/`text.en` = `{trigger, effect}`, `pick_rate`, `win_rate`, `picks`, `low_sample`, `undervalued`) |

Проценты — `float` 0–100 без округления. Не Assemble-карта или неизвестная база —
`404`; формат без данных — `200` с `stats.state = "not_collected"`. Ответы не
кэшируются по ETag.

```bash
curl -s "https://api.kolodahearthstone.com/v1/hsreplay/assemble?card=BE_044&base=top" \
  | jq '.data.bases[0] | {base: .card.name_ru, offer_rate, donors: [.donors[:2][] | {donor: .card.name_ru, options: [.options[] | {half, ru: .text.ru, pick_rate, win_rate}]}]}'
```

## Official Blizzard Leaderboards

Подробно (охват, частота, вежливость к API, хранение, поля):
[BLIZZARD_LEADERBOARDS.md](BLIZZARD_LEADERBOARDS.md).

Источник `blizzard_leaderboards` (pipeline). Таймер
`hs-data-api-docker-refresh-blizzard-leaderboards.timer` каждые 6 часов
полностью перечитывает текущие сезоны всех режимов и регионов;
`hs-data-api-docker-refresh-blizzard-leaderboards-history.timer` каждый час,
кроме часов живого обхода, дочитывает прошлые сезоны (каждый — один раз).

| Endpoint | Что возвращает |
| --- | --- |
| `GET /v1/leaderboards` | `board`, `snapshot` (`day`, `captured_at`, `total_size`, `stored_rows`, `truncated`, `stale`), `days[]`, `total`, `rows[]` с `rank`, `name`, `rating`, `previous_rank` |
| `GET /v1/leaderboards/stats` | `top_rating`, `thresholds[]` (`rank` 100/1000/5000, `reached`, `rating`), `rating` (min/max/mean/median), `histogram[]` (`from`, `to`, `players`), `series[]` по дням |
| `GET /v1/leaderboards/players` | `[{region, name, current: [{mode, season_id, rank, rating}]}]` |
| `GET /v1/leaderboards/player` | `player`, `shared_name`, `seasons[]` с `best_rank`, `peak_rating`/`peak_rating_day`, `final_rank`/`final_rating`, `first_day`, `last_rank`, `last_rating`, `days`, `series[]` (`day`, `rank`, `rating`, `total_size`, `final`) |
| `GET /v1/leaderboards/player/history` | `mode` обязателен, `from`/`to` (UTC-дни): `points[]` (`season_id`, `day`, `rank`, `rating`, `total_size`, `final`, `read_day`) по сезону, затем по дню через все сезоны режима; `day` финала — конец сезона и `seasons[]` — сводка сезона как в `/player`, без `series` |
| `GET /v1/leaderboards/seasons` | `modes[].regions.{EU,US,AP}.seasons[]` с `has_data`, `final`, `is_latest`, `total_size` |
| `GET /v1/leaderboards/coverage` | Прогресс по режимам и регионам, `live_days[]` (дни текущих сезонов и `missing_days`), `shared_snapshots` и последние запуски (без кэша) |

`mode`: `standard`, `wild`, `battlegrounds`, `battlegroundsduo`, `arena`,
`undergroundarena`, `twist`; `region`: `EU`, `US`, `AP`. Несобранная таблица —
`404`.

Пример `GET /v1/leaderboards?mode=battlegrounds&region=EU&limit=2` (живой
прогон 25.10.2026):

```json
{
  "data": {
    "board": {"region": "EU", "mode": "battlegrounds", "season_id": 19, "season_start": null,
              "is_latest": true, "final": false, "rated": true},
    "snapshot": {"day": "2026-10-25", "captured_at": "2026-10-25T16:42:14+00:00", "total_size": 6549,
                 "stored_rows": 6547, "truncated": false, "final": false, "stale": false},
    "days": ["2026-10-25"],
    "query": null,
    "total": 6547,
    "rows": [
      {"rank": 1, "name": "XQN", "rating": 20104.0, "previous_rank": null},
      {"rank": 2, "name": "СтоякБезДела", "rating": 19861.0, "previous_rank": null}
    ]
  },
  "meta": {"source_id": "blizzard_leaderboards", "fetched_at": "2026-10-25T16:42:14+00:00",
           "stale": false, "count": 6547, "limit": 2, "offset": 0}
}
```

Пример `GET /v1/leaderboards/stats?mode=battlegrounds&region=EU` (сокращён):

```json
{
  "data": {
    "top_rating": 20104.0,
    "thresholds": [
      {"rank": 100, "reached": true, "rating": 13259.0},
      {"rank": 1000, "reached": true, "rating": 9563.0},
      {"rank": 5000, "reached": true, "rating": 8035.0}
    ],
    "rating": {"rated_players": 6547, "min": 8000.0, "max": 20104.0, "mean": 8753.79, "median": 8230.0},
    "histogram": [{"from": 8000, "to": 8500, "players": 4101}, {"from": 8500, "to": 9000, "players": 858}],
    "histogram_bucket": 500,
    "series": [{"day": "2026-10-25", "total_size": 6549, "rating_at_1": 20104.0, "rating_at_100": 13259.0,
                "rating_at_1000": 9563.0, "rating_at_5000": 8035.0}]
  }
}
```

## HSReplay Archetype Database

Полная архитектура и эксплуатация описаны в
[`docs/HSREPLAY_ARCHETYPE_DATABASE.md`](HSREPLAY_ARCHETYPE_DATABASE.md).

### `GET /api/db/archetypes`

Возвращает последние успешные snapshots по каждому Standard архетипу.

Query parameters:

| Parameter | Default | Описание |
| --- | --- | --- |
| `class_name` | empty | HSReplay class key, например `ROGUE`, `PALADIN`, `DEATHKNIGHT`. |
| `q` | empty | Поиск по имени, slug или exact `archetype_id`. |
| `rank_range` | `LEGEND` | Rank filter. |
| `game_type` | `RANKED_STANDARD` | Game type. |
| `limit` | `100` | 1..500. |
| `offset` | `0` | Offset для pagination. |

Пример:

```bash
curl -s "https://api.kolodahearthstone.com/api/db/archetypes?class_name=ROGUE" | jq .
```

### `GET /api/db/archetypes/{id}`

Пример для Herald Rogue:

```bash
curl -s "https://api.kolodahearthstone.com/api/db/archetypes/856" | jq .
```

Ответ содержит:

- `snapshot`: summary, фильтры, `as_of_*`, total games, winrate, popularity.
- `mulligan`: display mulligan guide (`rank <= 40`, технические token dbf ids исключены).
- `matchups`: все matchup строки.
- `decks`: популярные сборки без раскрытых карт.
- `history`: popularity/winrate over time.

### `GET /api/db/archetypes/{id}/mulligan`

```bash
curl -s "https://api.kolodahearthstone.com/api/db/archetypes/856/mulligan?limit=40" | jq .
```

`display_only=true` включён по умолчанию и соответствует тому, что показывает
вкладка HSReplay Mulligan Guide. Для сырого списка всех карт архетипа используйте
`display_only=false`.

### `GET /api/db/archetypes/{id}/matchups`

```bash
curl -s "https://api.kolodahearthstone.com/api/db/archetypes/856/matchups?min_games=100&limit=20" | jq .
```

### `GET /api/db/archetypes/{id}/decks`

```bash
curl -s "https://api.kolodahearthstone.com/api/db/archetypes/856/decks?include_cards=true&limit=5" | jq .
```

`include_cards=true` раскрывает карты каждой сборки из `archetype_deck_cards`.

## Firestone Battlegrounds

`GET /v1/battlegrounds/firestone/{feed}` returns a paginated summary. The item route
`GET /v1/battlegrounds/firestone/{feed}/{item_id}` returns the details for the
same slice, including turn history for cards and tribe splits for heroes.
Both routes use already published snapshots and never fetch Firestone live.
Existing HSReplay routes and `/datasets/{source_id}` are unchanged.

Each row below is a list endpoint. To fetch one item, append the URL-encoded
`data[].id` to that list path and keep the same slice filters. For example, take
an ID from the `compositions?mmr=10` response and request
`/v1/battlegrounds/firestone/compositions/{item_id}?mmr=10`.

| GET path | Item ID | Slice filters | Production example |
| --- | --- | --- | --- |
| `/v1/battlegrounds/firestone/heroes` | Hero card ID | `mode`, `period`, `mmr` | [Solo](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/heroes?mode=solo&limit=1), [Duos](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/heroes?mode=duos&mmr=10&limit=1) |
| `/v1/battlegrounds/firestone/cards` | Card ID | `period`, `mmr`, `turn` | [Cards on turn 8](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/cards?mmr=25&turn=8&limit=1) |
| `/v1/battlegrounds/firestone/timewarped-cards` | Card ID | `period`, `mmr`, `turn` | [Timewarped on turn 6](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/timewarped-cards?mmr=25&turn=6&limit=1) |
| `/v1/battlegrounds/firestone/timewarped-catalog` | Card ID | None | [Timewarped catalogue](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/timewarped-catalog?limit=1) |
| `/v1/battlegrounds/firestone/compositions` | Firestone archetype ID | `period`, `mmr` | [Compositions at top 10% MMR](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/compositions?mmr=10&limit=1) |
| `/v1/battlegrounds/firestone/trinkets` | Trinket card ID | `period`, `mmr` | [Trinket stats](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/trinkets?limit=1) |
| `/v1/battlegrounds/firestone/quests` | Quest card ID | `period`, `mmr` | [Quests](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/quests?limit=1) |
| `/v1/battlegrounds/firestone/rewards` | Reward card ID | `period`, `mmr` | [Quest rewards](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/rewards?limit=1) |
| `/v1/battlegrounds/firestone/mmr` | Percentile as a string | `mode`, `period` | [Solo cutoffs](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/mmr?mode=solo), [Duos cutoffs](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/mmr?mode=duos) |
| `/v1/battlegrounds/firestone/leaderboards` | Region (`AP`, `CN`, `EU`, `US`) | `mode` | [Duos regions](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/leaderboards?mode=duos), [Top 5 in EU Solo](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/leaderboards/EU?mode=solo&entry_limit=5) |
| `/v1/battlegrounds/firestone/anomalies` | Anomaly card ID | None | [Anomalies](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/anomalies?limit=1) |
| `/v1/battlegrounds/firestone/perfect-games` | Public `reviewId` | None | [Perfect Games catalogue](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/perfect-games?limit=1) |
| `/v1/battlegrounds/firestone/composition-strategies` | Composition ID | None | [Composition strategies](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/composition-strategies?limit=1) |
| `/v1/battlegrounds/firestone/hero-strategies` | Hero card ID | None | [Hero strategies](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/hero-strategies?limit=1) |
| `/v1/battlegrounds/firestone/hero-curves` | Curve ID | None | [Tavern curves](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/hero-curves?limit=1) |
| `/v1/battlegrounds/firestone/trinket-strategies` | Trinket card ID | None | [Trinket strategies](https://api.kolodahearthstone.com/v1/battlegrounds/firestone/trinket-strategies?limit=1) |

Defaults are `mode=solo` and `period=last-patch` where applicable.
`mode=duos` is available only for heroes, MMR cutoffs, and leaderboards.
Supported periods are `last-patch`, `past-three`, `past-seven`, and `all-time`.
`mmr` accepts `1`, `10`, `25`, `50`, or `100` (all ratings).
The hero, card, and quest feeds
default to the `100` slice. Composition and trinket MMR filters select the
matching breakdown in the same snapshot. Missing buckets do not fall back
to all ratings. Use `turn` for one exact turn, or omit it and open a card
detail to get its full turn history.

Lists use `limit` (1–200, default 50) and `offset` (0–20,000, default 0).
`meta.count` is the number of matching rows before pagination. Leaderboard
details use `entry_limit` (1–200, default 100) and `entry_offset`
(0–20,000, default 0) to page through entries in a single region.

Rows have an `id`, optional `sample_size` and `average_placement`, and
feed-specific `metrics` with snake_case keys. Meta carries the source ID,
selected filters, snapshot timestamp, Firestone update timestamp when
available, freshness flag, and result count. The upstream
`snapshot_data_points`, row `sample_size`, and placement histogram need not
count the same observations. Keep them separate when computing percentages.
An unsupported filter returns `422`. Disabled or unavailable snapshots and
unknown items return `404`. A valid event snapshot with no rows returns `200`
with an empty array.

```http
GET /v1/battlegrounds/firestone/heroes?mode=duos&mmr=10
GET /v1/battlegrounds/firestone/cards?mmr=25&turn=8
GET /v1/battlegrounds/firestone/timewarped-cards?mmr=25&turn=6
GET /v1/battlegrounds/firestone/timewarped-cards/BG37_170?mmr=25
GET /v1/battlegrounds/firestone/compositions/elemental_bonus_keyword?mmr=10
GET /v1/battlegrounds/matches?archetype=elemental_bonus_keyword&patch=37.2&complete=true
```

The Timewarped catalogue is collected from Firestone's reference cards using
the `BACON_TIMEWARPED` marker. The Timewarped statistics view intersects that
catalogue with the chosen card-statistics slice. The catalogue itself is not
proof that a card was played or is active on the selected patch.
Examples in the match archive are selected games, not observations used to
compute the aggregation. Use the composition ID as `archetype` to find examples.

| GET path | What it returns |
| --- | --- |
| `/v1/battlegrounds/matches?archetype={comp_id}` | Public archive matches for an exact Firestone composition. Add `patch` to pin the patch or `complete=true` to require both match stats and a replay. |
| `/v1/battlegrounds/matches/{review_id}` | One archived match with the final board and available post-match data. |
| `/v1/battlegrounds/matches/{review_id}/replay` | The archived ZIP containing `replay.xml`. |

## HSReplay Battlegrounds Minion Database

`refresh-bg-minions-db` сохраняет все BG существа HSReplay в SQLite: карточку
существа, последний snapshot метрик, combat-round breakdown и историю между
запусками. Плановый systemd timer запускается по понедельникам и четвергам.

### `GET /api/db/bg/minions`

Возвращает последние snapshots по каждому BG существу.

Query parameters:

| Parameter | Default | Описание |
| --- | --- | --- |
| `q` | empty | Поиск по английскому/русскому имени или card id. |
| `tavern_tier` | empty | Фильтр таверны 1..7. |
| `limit` | `100` | 1..500. |
| `offset` | `0` | Offset для pagination. |

Пример:

```bash
curl -s "https://api.kolodahearthstone.com/api/db/bg/minions?limit=20" | jq .
```

### `GET /api/db/bg/minions/{dbfId}`

Детали одного существа: latest snapshot, raw HSReplay row и `rounds` для
графиков impact/combat winrate/popularity по combat round.

```bash
curl -s "https://api.kolodahearthstone.com/api/db/bg/minions/98592" | jq .
```

### `GET /api/db/bg/minions/{dbfId}/history`

История между refresh runs. `chart_series` уже подготовлен в формате
`{x: fetched_at, y: value}` для frontend-графиков.

```bash
curl -s "https://api.kolodahearthstone.com/api/db/bg/minions/98592/history" | jq .
```

## HSReplay Battlegrounds Minion Statistics

Подробное описание с параметрами, всеми полями, формулами, ошибками и примерами:
[BG_MINION_STATS.md](BG_MINION_STATS.md).

Источник `hsreplay_battlegrounds_minion_stats` (pipeline). Раз в сутки
(`hs-data-api-docker-refresh-bg-minion-stats.timer`, 16:20 Europe/Warsaw)
CLI `python -m app.cli refresh-bg-minion-stats --scheduled` забирает четыре
analytics-запроса HSReplay. Каждый отдаёт сразу все существа среза:

| Запрос | Что хранится |
| --- | --- |
| `battlegrounds_minion_list` | Итоги и ходы 1–16 обычной и золотой версии: игры с существом и без, суммы мест, победы/поражения боёв, `at_least_one`. |
| `battlegrounds_minion_position` | Позиции 1–7 на доске (обычная и с провокацией), суммированные по составу. |
| `battlegrounds_purchase_rates_by_turn` | Сколько раз существо предлагали и брали при 0, 1, 2 копиях, включая «Раскопку». |
| `battlegrounds_minion_stats` | Медианные атака и здоровье по ходам. |

Режим Phoenix использует штатный клиент аккаунта HSReplay. Если доступ
приостановлен, запросы оставшихся срезов в этом запуске прекращаются.
Повторно обращаться через платного провайдера не требуется.

**Срезы.** Позиции весят около 24 МБ на срез, поэтому их собирает только
основной MMR:

| `mmr` | `period` | Позиции |
| --- | --- | --- |
| `TOP_50_PERCENT` | `LAST_7_DAYS` (по умолчанию) | да |
| `TOP_50_PERCENT` | `CURRENT_BATTLEGROUNDS_PATCH` | да |
| `TOP_20_PERCENT`, `ALL` | `LAST_7_DAYS`, `CURRENT_BATTLEGROUNDS_PATCH` | нет (`positions: null`) |

`TOP_5_PERCENT` и `TOP_1_PERCENT` HSReplay для этих запросов не отдаёт
(`not supported or enabled for query`), поэтому API их не принимает (`422`).

**Проверки перед публикацией.** Каждый срез проверяется отдельно:

- схема каждого ответа (типы, раунды 1–16, суммы мест 1–8 на игру, пары победа/поражение, дубликаты);
- не меньше 150 существ и падение не больше 35 % к прошлому снимку;
- популярность заполнена у 80 % существ;
- покрытие: покупки у 75 % существ, медианы у 80 %, позиции у 80 %.

Срез с ошибкой не пишется: API продолжает отдавать его прошлый снимок
(last-known-good, `serving_cached_dataset` в статусе источника). Если
`as_of` всех запросов не изменился, новый снимок не создаётся.

**Хранение и история.** SQLite `bg_minion_stat_snapshots`, `_summaries`,
`_rounds`, `_positions`, `_purchases`, `_medians` (одна транзакция на
снимок). Инкрементальная теневая синхронизация зеркалит их в PostgreSQL
`analytics.bg_minion_stat_*`; там же представления `hub.bg_minion_stat_latest` и
`hub.bg_minion_stat_history`. Снимки и итоги хранятся бессрочно. Ходы хранятся
60 дней (`HS_BG_MINION_STATS_ROUND_RETENTION_DAYS`). Позиции, покупки и медианы
хранятся 30 дней (`HS_BG_MINION_STATS_DETAIL_RETENTION_DAYS`, минимум 7).
Последний снимок каждого среза ретенция не трогает.

**Формулы** повторяют страницу HSReplay (проверено на dbf 104551, поле
`methodology` в ответе). Вес хода r: `distinct_games / pct_players_remaining[r]`.

- `popularity` = Σ `at_least_one`·вес / Σ вес.
- `impact` = Σ (среднее место без − с) · `games_with`/`pct_remaining` / Σ `games_with`/`pct_remaining`.
- `combat_winrate` = 100·победы/(победы+поражения).

Итог равен `null`, если выборка меньше 30. По ходам: влияние и популярность
скрыты, когда игр с существом или без него меньше 30; доля побед скрыта при
боях < 30. Частота покупки k‑й копии: `picked_{k-1}/offered_{k-1}`, если
предложений > 30. Позиции: `composition=0` суммирует все строки существа, как
«Все составы» на сайте; иначе суммируются строки этого состава. Влияние
позиции скрыто при < 200 появлений. HSReplay отдаёт и строки‑итоги
(состав или соперник `-1`), а сайт суммирует их вместе с остальными. Поэтому
`occurrences` при `composition=0` больше реального числа досок. Доли и влияние
от этого не меняются. Рядом с каждым производным значением отдаются исходные
счётчики. PostgreSQL хранит значения как `real`, поэтому GraphQL может
отличаться от REST в последнем знаке.

Если пул существ легитимно сократился больше чем на 35 % (ротация), разовый
прогон с `HS_BG_MINION_STATS_ALLOW_POOL_DROP=1` снимает защиту от регрессии.
Деградированный ответ без каталога (`images: null`) приходит с
`Cache-Control: no-store`. Старый `snapshot_id`, у которого детали уже удалены
ретенцией, отдаёт `404`; итоги таких снимков есть в `/stats/history`.

Для статистики существ API проверяет возраст снимка и данных HSReplay
при каждом запросе. Срок свежести составляет 48 часов. Для списка и истории
важна дата исходной сводки. Для страницы существа учитываются также даты
покупок, медиан и позиций, если они есть. В истории проверяется последняя
точка. В перечне срезов достаточно одного устаревшего среза, чтобы в общих
метаданных получить `stale=true`.

После сбоя `serving_cached_dataset` и `cached_after_failure` получают
значение `true`, а `fresh_candidate_published` получает `false`, если в
ответ вошла версия, которую сохранил неудачный запуск. Учитываются MMR,
период, номер снимка и время попытки. Поля остаются пустыми, если такого
подтверждения нет. `fetched_at` сохраняет дату получения данных.
Возраст и результат последней попытки независимы.

На этих маршрутах GET и HEAD используют одну метку `ETag` для одинакового
ответа. Политика `Cache-Control: no-cache` требует повторной проверки перед
использованием сохранённой копии. При изменении данных, доступности каталога
или признака свежести клиент получает обновлённый ответ. Эти правила
проверки кэша действуют и для списка существ по обоим адресам
`/v1/battlegrounds/minions` и `/v1/bg/minions`. У списка собственный порог
свежести в 30 часов.

### `GET /v1/battlegrounds/minions/{minion}/stats`

`minion` — dbf (`104551`) или card id (`BG28_300`; золотой `BG28_300_G`
приводится к обычному). Параметры: `mmr`, `period`, `composition` (id состава
для позиций, `0` — все), `snapshot_id` (старый снимок того же среза). Имена и
картинки берутся из нашего каталога `catalog.battlegrounds_cards` по dbf.
Если PostgreSQL недоступен, имена берутся из HearthstoneJSON, а `images` будет `null`.

```json
{
  "data": {
    "minion": {
      "dbf_id": 104551, "card_id": "BG28_300", "name": "Harmless Bonehead",
      "name_ru": "Безобидная черепушка", "tavern_tier": 1, "minion_types": ["UNDEAD"],
      "golden_dbf_id": 104554, "catalog": true,
      "images": {
        "card": "https://api.kolodahearthstone.com/uploads/framed/BG28_300.png",
        "card_golden": "https://api.kolodahearthstone.com/uploads/golden/BG28_300-….png",
        "art": "https://api.kolodahearthstone.com/uploads/art/BG28_300.jpg",
        "horizontal": null
      }
    },
    "slice": {
      "snapshot_id": 1, "mmr_percentile": "TOP_50_PERCENT", "time_range": "LAST_7_DAYS",
      "fetched_at": "2026-10-21T16:30:00+00:00",
      "as_of": {"minion_list": "2026-10-20T21:02:05Z", "positions": "2026-10-21T13:41:22Z",
                "purchases": "2026-10-21T13:41:24Z", "medians": "2026-10-21T07:17:54Z"}
    },
    "normal": {"impact": -0.0144, "combat_winrate": 56.83, "popularity": 1.885,
               "games_with_minion": 18161, "games_without_minion": 974046, "wins": 16625, "losses": 12629},
    "golden": {"impact": -0.0874, "combat_winrate": 51.724, "popularity": 0.217, "...": "..."},
    "rounds": [
      {"combat_round": 1,
       "normal": {"impact": 0.021, "combat_winrate": 61.9, "popularity": 6.01,
                  "games_with_minion": 7905, "games_without_minion": 191262, "distinct_games": 108824,
                  "wins": 2409, "losses": 1484, "at_least_one": 6.01},
       "golden": null}
    ],
    "positions": {
      "composition_id": 0, "default_board": "normal",
      "normal": {"occurrences": 50688, "positions": [
        {"position": 1, "popularity": 6.739, "impact": -0.2602, "occurrences": 3416, "sum_placement": 21132}
      ]},
      "taunt": {"occurrences": 1687, "positions": ["..."]},
      "compositions": [{"composition_id": 2, "name": "…"}, {"composition_id": 47, "name": "…"}]
    },
    "purchases": [
      {"recruitment_round": 1, "first_copy": 20.874, "second_copy": null, "third_copy": null,
       "discover": {"first_copy": 27.651, "second_copy": null, "third_copy": null},
       "counts": {"times_offered_0_owned": 124122, "times_picked_0_owned": 25909, "...": 0}}
    ],
    "medians": [{"combat_round": 16, "normal": {"attack": 8.0, "health": 1.0},
                 "golden": {"attack": 67.0, "health": 21.0}}],
    "methodology": {"formula_source": "hsreplay.net minion page bundle, verified 2026-10-21 on dbf 104551"}
  },
  "meta": {"source_id": "hsreplay_battlegrounds_minion_stats", "fetched_at": "…", "stale": false, "count": 1}
}
```

`404`: неизвестное существо или нет снимка для среза. `422`: неверный `mmr` или `period`.

### `GET /v1/battlegrounds/minions/stats`

Сводка по всем существам последнего снимка среза: `dbf_id`, `card_id`,
`name`, `name_ru`, `tavern_tier`, `images`, `normal`, `golden`. Параметры:
`mmr`, `period`, `tavern_tier`, `sort` (`popularity`, `impact`,
`combat_winrate`, `games_with_minion`, `tavern_tier`; по обычной версии),
`limit` ≤ 500, `offset`. `meta.count` — число существ в срезе.

### `GET /v1/battlegrounds/minions/{minion}/stats/history`

Точки по снимкам (`snapshot_id`, `fetched_at`, `as_of`, `normal`, `golden` с
`impact`, `combat_winrate`, `popularity`, `games_with_minion`, `wins`, `losses`)
для страниц «как изменилось». `limit` ≤ 1000 последних снимков.

### `GET /v1/battlegrounds/minions/stats/slices`

Последний снимок каждого сохранённого среза: `snapshot_id`, `fetched_at`,
`list_as_of`, `has_positions`, `minions_total`.

GraphQL: `battlegroundMinionStats(minion, mmrPercentile, timeRange, compositionId)`
возвращает тот же объект, что `data` REST, из зеркала PostgreSQL.

## Проверка сохранённой статистики героев и искажённых карт

Для `hsreplay_battlegrounds_hero_stats` и `hsreplay_battlegrounds_timewarped`
после ошибки допускается выдача ранее полученного среза с прежней датой.
Сверяются тип документа, MMR, интервал, число строк, контрольная сумма,
состав полей и диапазоны значений. Дата среза должна содержать часовой пояс
и укладываться во время публикации.

`GET /v1/battlegrounds/heroes/stats` и `GET /v1/battlegrounds/timewarped`
возвращают HTTP 503 для повреждённого среза. Остальные проверенные срезы остаются
доступны, в том числе через списки `/slices`. Возраст определяется по времени
получения соответствующего среза. В режиме Phoenix общий маршрут
`GET /datasets/{source_id}` проверяет весь документ, выбранный политикой публикации.
При повреждении он отвечает HTTP 503 с `Cache-Control: no-store`. Изменение
содержимого при прежней дате меняет `ETag` для полного и для отдельных отчётов.

В статистике героев, искажённых карт и существ при остановке пакета Phoenix
поле `last_refresh_stop_reason` описывает причину, а `last_refresh_http_status`
содержит код ответа на фактическую попытку. При локальной паузе код равен
`null`. В списке срезов код записан только у запроса, который его получил.
Поле `http_status` у сохранённого документа относится к его публикации.

## HSReplay Battlegrounds Timewarped Cards

Источник `hsreplay_battlegrounds_timewarped` (pipeline) — статистика
хрономальных карт Полей сражений со страницы
[hsreplay.net/battlegrounds/timewarp](https://hsreplay.net/battlegrounds/timewarp/):
малые (уровень таверны 3) и большие (уровень 5) хрономалии, существа и
заклинания. Таймер `hs-data-api-docker-refresh-bg-timewarped.timer` каждые
6 часов (`02:55`, `08:55`, `14:55`, `20:55 Europe/Warsaw`) читает по одному
premium JSON HSReplay `/api/v1/battlegrounds/timewarped/` на каждый из 8 срезов:
`mmr` ∈ `ALL`, `TOP_50_PERCENT`, `TOP_20_PERCENT`, `TOP_5_PERCENT` ×
`period` ∈ `LAST_7_DAYS`, `CURRENT_BATTLEGROUNDS_PATCH`.

Срез публикуется, если в ответе не меньше 100 карт, есть оба уровня, нет
дублей, отброшено не больше 5% строк, у 90% строк есть среднее место и карт не
стало меньше чем 60% прошлого снимка. Иначе остаётся прошлый снимок. Когда
premium-запрос не удался, а premium-снимок среза моложе 72 часов, он остаётся;
иначе срез читается из бесплатного `…/timewarped/free/` (только игры и выбор,
`stats_level: "free"`, статус источника `partial`). Названия, тип, стоимость в
хрономах, типы существ и золотая версия берутся из HearthstoneJSON при чтении.

### `GET /v1/battlegrounds/timewarped`

Параметры: `mmr` (по умолчанию `TOP_50_PERCENT`), `period` (`LAST_7_DAYS`),
`timewarp` (`minor`|`major`), `card_type` (`minion`|`spell`), `sort`
(`avg_placement` — по умолчанию, лучшие первыми; `tier` — S…F, внутри по
среднему месту; `pick_rate`, `popularity`, `top1_rate`, `games` — по убыванию),
`limit` (по умолчанию 300 — весь срез одним ответом; ≤ 500), `offset`.

```json
{
  "data": [
    {
      "dbf_id": 126235, "card_id": "BG34_Giant_001",
      "name": "Timewarped Busker", "name_ru": "Хрономальный музыкант",
      "text_ru": "[x]<b>Боевой клич\nи  предсмертный хрип:</b>\nвы получаете 1 |4(золотой,золотых,золотых)\nна следующем ходу.",
      "card_type": "minion", "timewarp": "minor", "tavern_tier": 3,
      "chronum_cost": 1, "minion_types": ["PIRATE"],
      "mechanics": ["BATTLECRY", "DEATHRATTLE"],
      "golden_dbf_id": 127346, "golden_card_id": "BG34_Giant_001_G",
      "tier": "D", "avg_placement": 4.4295, "top1_rate": 14.26,
      "pick_rate": 23.03, "popularity": 0.27, "games": 4137,
      "times_offered": 17956, "times_chosen": 4137,
      "placement_distribution": [14.26, 12.4, 11.63, 12.35, 12.35, 12.5, 13.22, 11.29],
      "confidence_interval": 0.07
    }
  ],
  "meta": {
    "source_id": "hsreplay_battlegrounds_timewarped",
    "fetched_at": "2026-12-05T18:00:00+00:00", "stale": false,
    "count": 203, "limit": 300, "offset": 0,
    "mmr": "TOP_50_PERCENT", "period": "LAST_7_DAYS",
    "stats_level": "premium", "upstream_at": null
  }
}
```

`mechanics` — отсортированный список без повторов: объединение `mechanics` и
`referencedTags` карты из HearthstoneJSON enUS в исходном виде (`DEATHRATTLE`,
`TAUNT`, `BACON_RALLY`, `BACON_BLOOD_GEM_TOOLTIP`, …); `[]`, если карта
неизвестна. `text_ru` — `text` карты из HearthstoneJSON ruRU как есть (может
содержать `<b>`, `<i>`, `[x]`, `$`, `#`, `\n`); `null`, если карта или русская
база недоступны. Без базы карт ответ не кешируется.
`pick_rate` — доля показов, когда карту взяли (%), `popularity` — доля игр с
картой (%), `placement_distribution` — доли финальных мест 1…8 (%),
`confidence_interval` — полуширина интервала среднего места. При
`stats_level: "free"` поля `tier`, `avg_placement`, `top1_rate`, `popularity`,
`times_*`, `placement_distribution` и `confidence_interval` равны `null`.
`meta.stale` — снимок среза старше 18 часов. `422`: неверный `mmr`, `period`,
`timewarp`, `card_type`, `sort` или `limit`. `503`: срез ещё не собран.

### `GET /v1/battlegrounds/timewarped/slices`

Сохранённые срезы: `mmr`, `period`, `stats_level`, `fetched_at`, `count`,
`stale`. Ручной запуск: `python -m app.cli refresh-bg-timewarped`
(`--slice TOP_50_PERCENT:LAST_7_DAYS` — один срез для диагностики).

## HSReplay Battlegrounds Hero Statistics

Источник `hsreplay_battlegrounds_hero_stats` (pipeline) — статистика героев
Полей сражений (solo) со страницы
[hsreplay.net/battlegrounds/heroes](https://hsreplay.net/battlegrounds/heroes/)
по срезам MMR и периода. Таймер `hs-data-api-docker-refresh-bg-hero-stats.timer`
каждые 6 часов (`03:25`, `09:25`, `15:25`, `21:25 Europe/Warsaw`) читает по
одному premium JSON HSReplay `/api/v1/battlegrounds/heroes/` на каждый из 8
срезов: `mmr` ∈ `ALL` (все игроки), `TOP_50_PERCENT`, `TOP_20_PERCENT`,
`TOP_5_PERCENT` × `period` ∈ `LAST_7_DAYS`, `CURRENT_BATTLEGROUNDS_PATCH`.
У этого источника своё расписание. Для Solo на текущем патче его срезы
Top 20% и Top 5% можно использовать и в `/api/bg/heroes?mmr=`. Порядок
публикации списка Top 50% и подробностей героев не меняется.

Срез публикуется, если в ответе не меньше 60 героев, отброшено не больше 5%
строк (строка отбрасывается, например, когда распределение мест не даёт в
сумме 95–105%), нет дублей, хотя бы у 30 героев есть среднее место, героев
не стало меньше чем 60% прошлого снимка и ответ не совпадает с ответом другого
MMR того же периода (одинаковые числа у разных MMR — признак истёкшей
premium-сессии, которой HSReplay отдал список по умолчанию; такие срезы не
публикуются). Иначе остаётся прошлый снимок;
неудачный ответ не сохраняется. Имена, сила героя и ключевые существа берутся
из HearthstoneJSON при чтении, названия и трайбы составов — из каталога
составов `/v1/battlegrounds/heroes/compositions`.

### `GET /v1/battlegrounds/heroes/stats`

Параметры: `mmr` (по умолчанию `TOP_50_PERCENT`), `period` (`LAST_7_DAYS`),
`sort` (`avg_placement` — по умолчанию, лучшие первыми; `tier` — S…F, внутри
по среднему месту; `pick_rate`, `top1_rate`, `top4_rate`, `armor` — по
убыванию; герои без значения — в конце), `limit` (по умолчанию 300 — весь срез
одним ответом; ≤ 500), `offset`. `meta.count` — число героев среза до
`limit`/`offset`.

```json
{
  "data": [
    {
      "hero_id": "BG36_HERO_000", "dbf_id": 134502,
      "name_en": "Drest'agath", "name_ru": "Дест'агат",
      "tier": "S", "avg_placement": 3.576, "adjusted_avg_placement": null,
      "anomaly_adjusted": false, "top1_rate": 20.52, "top4_rate": 68.32,
      "pick_rate": 44.42, "armor": 12,
      "placement_distribution": [20.52, 18.93, 16.06, 12.81, 9.7, 8.77, 7.03, 6.2],
      "hero_power": {
        "id": "BG36_HERO_000p", "dbf_id": 134503, "name_ru": "Инкубация",
        "text_ru": "Вы сбрасываете карту и получаете случайную аберрацию.", "cost": 1
      },
      "key_minions": [
        {"id": "BG37_514_G", "dbf_id": 135986, "name_en": "Ominous Ooze",
         "name_ru": "Зловещий слизнюк", "tech_level": 5, "races": ["ABERRATION"]}
      ],
      "best_composition": {"id": 56, "name_en": "Aberrations", "name_ru": null,
                           "tribes": ["ABERRATION"], "tribes_source": "name"}
    }
  ],
  "meta": {
    "source_id": "hsreplay_battlegrounds_hero_stats",
    "fetched_at": "2026-12-05T21:00:00+00:00", "stale": false,
    "count": 118, "limit": 300, "offset": 0,
    "mmr": "TOP_50_PERCENT", "period": "LAST_7_DAYS", "stats_level": "premium"
  }
}
```

`pick_rate` — доля предложений, когда героя выбрали (%);
`placement_distribution` — доли финальных мест 1…8 (%); `top1_rate` — первое
место, `top4_rate` — сумма мест 1–4, округлённая до 0,01. `tier` — `tier_v2`
HSReplay в верхнем регистре (`S`, `A`, `B`, `C`, `D`, `F`) или `null`. Герой с
малым числом игр в узком срезе приходит с `null` в `tier`, `avg_placement`,
`top1_rate`, `top4_rate` и `placement_distribution`, без `key_minions` и с
`best_composition: null`. `name_ru` — русское имя HearthstoneJSON, без него —
английское. `hero_power.text_ru` — текст ruRU как есть, с разметкой
HearthstoneJSON. `key_minions` — до трёх существ в порядке HSReplay (часто
золотые версии `…_G`), неизвестные id пропускаются. `best_composition.tribes`
— типы существ состава ключами HearthstoneJSON (`BEAST`, `DEMON`, `DRAGON`,
`ELEMENTAL`, `MECHANICAL`, `MURLOC`, `NAGA`, `PIRATE`, `QUILBOAR`, `UNDEAD`,
`ABERRATION`); названия, которых нет в каталоге, равны `null`. Трайбы берутся
по порядку: из каталога составов (`tribes_source: "catalog"`), иначе по
английскому или русскому названию состава — «Aberrations»/«Аберрации» →
`ABERRATION` и т. д. (`"name"`), иначе это самый частый тип существ среди
`key_minions` без `ALL`, если он один (`"key_minions"`); если ни один способ не
дал трайба — `tribes: []` и `tribes_source: null`.
`meta.stale` — снимок среза старше 18 часов. `422`: неверный `mmr`, `period`,
`sort`, `limit` или `offset`. `503`: срез ещё не собран. Без базы карт или
каталога составов ответ отдаётся, но не кешируется.

### `GET /v1/battlegrounds/heroes/stats/slices`

Сохранённые срезы: `mmr`, `period`, `stats_level`, `fetched_at`, `count`,
`stale`. Ручной запуск: `python -m app.cli refresh-bg-hero-stats`
(`--slice TOP_50_PERCENT:LAST_7_DAYS` — один срез для диагностики).

## HSReplay Battlegrounds Hero Details

Ежедневный список и пакет подробной статистики в режиме Phoenix проверяют
повторяющиеся идентификаторы, числовые границы, указанные в ответе фильтры
и распределение мест до преобразования списка в словарь. Единица измерения
выбирается для всего распределения сразу. Доля 0,5 в массиве процентов
означает 0,5%, а в массиве долей означает 50%. Если у героя пока нет
наблюдений, его статистика мест может отсутствовать.

Для диагностического запуска `--limit` принимает целые значения от 1 до 500.
При нулевом или отрицательном лимите команда завершается до первого запроса.
Диагностическая выборка не заменяет полную публикацию. Выгрузка деталей по
расписанию хранит только `TOP_50_PERCENT` текущего патча. Для других фильтров
в режиме Phoenix нужен явный диагностический лимит. При публикации и чтении
проверяются время, режим, фильтры, состав списков Solo и Duos и принадлежность
каждой записи указанному герою. Если обновление отклонено и корректной копии
нет, у отчёта отсутствует дата публикации. В режиме Phoenix отказ
или пауза при загрузке справочника составов останавливает всю серию до запроса
деталей. Ошибка разбора одних только названий допускает сбор основной статистики.

`refresh-bg-hero-details` сохраняет HSReplay BG solo tier list, подробные solo
графики по каждому герою и отдельный duos tier list. Для solo подтягиваются
данные "когда улучшать таверну", "когда прожимать силу героя", combat winrate,
composition stats, canonical lineups и final-form minions. Duos намеренно
хранится только как тир-лист: лучший состав для duos не запрашивается.

Если новый dataset еще не собран или временно недоступен, endpoints используют
старый `hsreplay_battlegrounds_heroes` cache как fallback для базового списка
solo-героев. Автоматическое обновление выполняет systemd timer
`hs-data-api-docker-refresh-bg-hero-details.timer` дважды в неделю — по
понедельникам и четвергам в 04:35 Europe/Warsaw. Максимальный штатный разрыв
составляет 96 часов, stale-limit — 120 часов.

### `GET /api/bg/heroes`

Query parameters:

| Parameter | Default | Описание |
| --- | --- | --- |
| `mode` | `solo` | `solo` или `duos`. |
| `q` | empty | Поиск по имени героя. |
| `mmr` | `TOP_50_PERCENT` | Срез MMR: `TOP_50_PERCENT`, `TOP_20_PERCENT`, `TOP_5_PERCENT`, `TOP_1_PERCENT`. |

```bash
curl -s "https://api.kolodahearthstone.com/api/bg/heroes?mode=solo" | jq .
curl -s "https://api.kolodahearthstone.com/api/bg/heroes?mode=duos" | jq .
```

В режиме Phoenix API проверяет происхождение и дату обеих копий, а также
целостность строк. Когда пригоден только ежедневный список, Solo указывает
имя и дату этого источника, `details_fetched_at` остаётся пустым, Duos не
заполняется данными Solo. Если ежедневный список повреждён или его дата
указывает в будущее, используется проверенный пакет деталей со своей датой.
В процессе API остаётся только проекция двух списков. Замена одного файла
сбрасывает её. Для ответов этих маршрутов, зависящих от возраста и доступности
копий, действует `Cache-Control: no-store`.

Для `GET` и `HEAD` исходных документов `hsreplay_battlegrounds_hero_details` и
`hsreplay_battlegrounds_heroes` применяются те же проверки. Условный запрос
получает HTTP 304 только после проверки выбранной публикации. При повреждении
документа API возвращает HTTP 503 без кеширования.

Пакет деталей пересобирается дважды в неделю, а список героев
`hsreplay_battlegrounds_heroes` — ежедневно. Поэтому в solo-списке числа
списка (`tier`, `pick_rate`, `pick_rate_value`, `avg_placement`,
`placement_distribution`, `best_composition_id`) берутся из списка, если он
новее пакета, относится к тому же срезу (`filters`) и содержит не меньше 30
героев. Остальные поля строки (`adjusted_avg_placement`, `key_minions_top3`,
`best_composition`) остаются из пакета; герой, появившийся после сборки
пакета, отдаётся только с числами списка. Даты:

| Поле | Значение |
| --- | --- |
| `fetched_at` | Дата чисел списка (равна `list_fetched_at`). |
| `list_fetched_at` | Когда получены числа списка. |
| `details_fetched_at` | Когда собран пакет деталей (`/api/bg/heroes/{dbfId}`). |
| `list_source_id` | `hsreplay_battlegrounds_heroes`, если числа взяты из списка, иначе `hsreplay_battlegrounds_hero_details`. |

`GET /v1/battlegrounds/heroes` отдаёт те же строки; три последних поля находятся
в `meta`, `meta.fetched_at` — дата чисел списка. Duos-список и срезы
`mmr`, отличные от `TOP_50_PERCENT`, не меняются.

#### Срезы MMR по запросу

Копии `TOP_20_PERCENT`, `TOP_5_PERCENT` и `TOP_1_PERCENT` для solo и duos
хранятся отдельно. Phoenix проверяет границы значений, уникальность героев,
дату, режим, рейтинг и период. Новые копии также содержат контрольную сумму.

Для solo Top 20% и Top 5% выбирается более свежая из двух проверенных копий.
Учитывается также соответствующий срез планового отчёта
`hsreplay_battlegrounds_hero_stats` за текущий патч. Если он выбран, его
источник указан в `source.published_source_id` и `fetched_at` равен времени
наблюдения самого среза. Вариант за семь дней не подходит. Порог в три часа
относится к обоим вариантам. Без местного справочника карт сохраняются
числовые идентификаторы. Чтение планового среза не меняет ни один из файлов.

| Ситуация | Ответ |
| --- | --- |
| Копии среза меньше 3 часов | `200`, `stale: false`, запроса к HSReplay нет. |
| Копия старше, HSReplay ответил | `200`, `stale: false`, копия заменена, `fetched_at` — время чтения. |
| HSReplay не прочитан, копия есть | `200`, `stale: true`, данные и `fetched_at` прежней копии. |
| HSReplay не прочитан, копии нет | `503` с `{"detail": "…"}` и заголовком `Retry-After` (секунды). |

Ответ, который не является списком героев (меньше 30 героев в solo или 20 в
duos, ни одного героя со статистикой мест, тело ошибки), копией не становится
и клиенту не отдаётся. После неудачного чтения повтор ждёт не менее
10 минут. Если сервер или общая пауза аккаунта указывает более долгий срок,
действует он. Чтение во время общей паузы не продлевает её. Сервис
возвращает пригодную копию с исходной датой или `503`.
Ответы этих срезов идут с `Cache-Control: no-store` и без `ETag`.

В узком срезе у героя с малым числом игр HSReplay отдаёт `null` вместо
статистики мест: в строке `tier` и `avg_placement` равны `null`,
`placement_distribution` пуст, `pick_rate` есть. Такие герои стоят в конце
списка.

Копии срезов не являются источниками с расписанием: их нет в `/v1/sources`, и
сбой чтения среза не влияет на `/v1/system/health`.

### `GET /v1/battlegrounds/heroes/compositions`

Композиции всех героев одним ответом — вместо запроса
`/api/bg/heroes/{dbfId}` по каждому герою. Данные — `compositions[]` пакета
`hsreplay_battlegrounds_hero_details` без составов досок, tavern-up и hero-power.

| Parameter | Default | Описание |
| --- | --- | --- |
| `mmr` | `TOP_50_PERCENT` | Срез MMR. Хранится только `TOP_50_PERCENT`; другое значение — `422`. |

```json
{
  "data": [
    {
      "id": "BG27_HERO_801",
      "dbfId": 103477,
      "hero": "Thorim, Stormlord",
      "compositions": [
        {
          "composition_id": 8,
          "name": "Механизмы",
          "tribes": ["MECHANICAL"],
          "num_games": 3017,
          "avg_placement": 3.662,
          "placement_distribution": ["31.16%", "12.73%", "9.31%", "9.28%", "8.88%", "10.11%", "9.71%", "8.82%"]
        }
      ]
    }
  ],
  "meta": {
    "source_id": "hsreplay_battlegrounds_hero_details",
    "fetched_at": "2026-11-12T03:35:03.126608+00:00",
    "stale": false,
    "count": 116,
    "mmr": "TOP_50_PERCENT",
    "time_range": "CURRENT_BATTLEGROUNDS_PATCH",
    "tribes_source_id": "hsreplay_battlegrounds_compositions",
    "tribes_fetched_at": "2026-11-15T17:01:20.059680+00:00"
  }
}
```

`tribes` — ключи рас HearthstoneJSON (`BEAST`, `DEMON`, `DRAGON`, `ELEMENTAL`,
`MECHANICAL`, `MURLOC`, `NAGA`, `PIRATE`, `QUILBOAR`, `UNDEAD`). Они определяются
по типу композиции из `hsreplay_battlegrounds_compositions` (общий
`composition_id`), а если композиции там нет — по сохранённому названию. У
композиции, которая не является сборкой одного трайба (например `Aberrations`),
список пуст. Набор стратегий `hsreplay_battlegrounds_comps` использует другие
идентификаторы и к этим строкам не присоединяется. `meta.stale` считается по
порогу источника (120 ч). Без кешированного пакета — `404`.

### `GET /api/bg/heroes/{dbfId}`

Возвращает весь detail payload solo-героя:

```bash
curl -s "https://api.kolodahearthstone.com/api/bg/heroes/57946" | jq .
```

Узкие endpoints для фронтенда и внешних графиков:

```bash
curl -s "https://api.kolodahearthstone.com/api/bg/heroes/57946/tavern-up" | jq .
curl -s "https://api.kolodahearthstone.com/api/bg/heroes/57946/hero-power" | jq .
curl -s "https://api.kolodahearthstone.com/api/bg/heroes/57946/best-composition" | jq .
```

## Hearthstone Patch Database

`scripts/seed_hs_manacost_patches.py --all` берет свежие версии и метаданные из
официальной ленты патчей Blizzard, дополняет историю версиями из
`https://hearthstone.wiki.gg/wiki/Patches`, затем ищет соответствующие
публикации в sitemap/WP API hs-manacost.ru и сохраняет результат в SQLite.
Поэтому задержка обновления Wiki не скрывает новый официальный патч. Полные
wiki-версии с build-номером (например, `35.6.2.245096`) объединяются с
официальными данными без дубликатов, а для Manacost отдельно сохраняется
короткая версия `35.6.2`. Поля `official_url`, `official_title`,
`official_published_at`, `official_modified_at` и `official_summary` явно
показывают первичный источник. Если статья hs-manacost.ru не найдена, строка
все равно сохраняется как `match_state = "missing_manacost"`.

Временные timeout, `408`/`425`/`429` и `5xx` повторяются ограниченно. Если после
повторов не загрузилась одна статья, остальные версии продолжают обновляться,
а прежняя строка проблемной версии не перезаписывается. Такой запуск явно
завершается как `partial` (код `10`), поэтому частичный результат нельзя принять
за полностью свежий каталог. Три последовательных временных сбоя WP API
открывают circuit breaker, а весь запуск ограничен 30 минутами приложения и
35 минутами systemd. Необработанные версии перечисляются в
`not_attempted_versions`; при любом частичном результате старые строки не
удаляются. URL дочерних sitemap принимаются только с точного HTTPS-домена
`hs-manacost.ru`, и это ограничение повторно проверяется на каждом redirect.
Статьи читаются из дочерних sitemap записей: и `post-sitemap*.xml`, и
нынешних `sitemap-pt-post-N.xml`; sitemap страниц, вакансий и рубрик
пропускаются.
Если sitemap перестал показывать ранее найденную статью, полная запись не
понижается до `missing_manacost`: она сохраняется, а запуск отмечается
`partial` с причиной `PreviouslyMatchedArticleMissing`.

Автоматическое обновление выполняет systemd timer:
`hs-data-api-docker-refresh-patches.timer`.

### `GET /api/patches`

Query parameters:

| Parameter | Default | Описание |
| --- | --- | --- |
| `q` | empty | Поиск по wiki-версии, версии Manacost, заголовку и summary. |
| `match_state` | empty | Фильтр `matched` или `missing_manacost`. |
| `include_content` | `false` | Включить `content_text` в записи списка. |
| `limit` | `20` | 1..500. |
| `offset` | `0` | Offset для pagination. |

```bash
curl -s "https://api.kolodahearthstone.com/api/patches?limit=2" | jq .
```

### `GET /api/patches/{version}`

`version` принимает полную wiki-версию (`35.6.2.245096`) и короткую версию
Manacost (`35.6.2`). По умолчанию detail включает `content_text`; можно
отключить:

```bash
curl -s "https://api.kolodahearthstone.com/api/patches/35.6.2?include_content=false" | jq .
```

## HSReplay Battlegrounds Compositions Screenshot

Команда `capture-bg-compositions-screenshot` получает снимок
`https://hsreplay.net/battlegrounds/compositions/`. В режиме Phoenix она
использует открытый маршрут без данных аккаунта. Изображение публикуется после
проверки HTTP 200, конечного адреса, формата, размеров и содержимого. Имя
провайдера сохраняется в `metadata.backend`. Изображение и указатель
`latest.json` хранятся в
`data/firecrawl/screenshots/hsreplay_battlegrounds_compositions/`.
Основной таймер запускается ежедневно. Дополнительные запуски с
`--stale-only` пропускают актуальный снимок моложе 23 часов.

При отказе `fetched_at` и `http_status` у сохранённого снимка остаются
прежними. Поля `last_refresh_backend` и `last_refresh_http_status` описывают
последнюю попытку Phoenix. При локальной паузе кода HTTP нет.
`serving_cached_asset` сообщает о выдаче прежней версии после неудачи или
о восстановлении из истории при повреждении указателя. Дата отсутствующего
или недатированного снимка не заменяется временем попытки.

У метаданных и изображения отдельные `ETag`. Условные запросы `GET` и `HEAD`
возвращают 304 только после проверки выбранной публикации. Если нет ни
одной пригодной копии, оба маршрута возвращают 404 с `Cache-Control: no-store`.

```bash
curl -s "https://api.kolodahearthstone.com/api/bg/compositions/screenshot/latest" | jq .
curl -L "https://api.kolodahearthstone.com/api/bg/compositions/screenshot/latest/image" -o bg-compositions.png
```

## Admin And Ops Endpoints

Все endpoints из этого раздела требуют scope `admin` или временный bootstrap
`HS_API_KEY`.

| Method | Path | Назначение |
| --- | --- | --- |
| `POST` | `/admin/refresh` | Запустить refresh одного или нескольких источников. |
| `POST` | `/admin/refresh/hsreplay-archetypes` | Запустить обновление SQLite archetype snapshots. |
| `POST` | `/admin/refresh/bg-minions-db` | Запустить обновление SQLite BG minion snapshots. |
| `POST` | `/admin/refresh/bg-hero-details` | Запустить обновление BG hero details и duos tier list. |
| `POST` | `/admin/capture/bg-compositions-screenshot` | Обновить снимок композиций полей сражений. |
| `PUT` | `/admin/datasets/{source_id}` | Ручная загрузка JSON dataset в cache. |
| `GET` | `/ops/health` | Подробное состояние источников: states, stale, cached, semantic quality, data dir. |
| `GET` | `/health/premium` | Проверка локального premium auth состояния. |
| `GET` | `/health/premium?live=true` | Live-probe HSReplay/VS premium endpoints. |
| `GET` | `/ops/summary` | Сводка событий refresh за период. |
| `GET` | `/ops/provider-usage` | Учёт вызовов платных провайдеров парсинга по дням; `by_source` — полный расход по источникам реестра. |
| `GET` | `/ops/events` | Журнал событий refresh с фильтрами. |
| `GET` | `/ops/trace/{trace_id}` | Timeline одного source trace. |
| `GET` | `/ops/run/{run_id}` | Timeline одного refresh run. |

### `POST /admin/refresh`

Запустить refresh всех источников:

```bash
curl -s -X POST \
  -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/admin/refresh" | jq .
```

Запустить один или несколько источников:

```bash
curl -s -X POST \
  -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/admin/refresh?source_id=hsreplay_meta_archetypes_legend_eu_1d&source_id=vicious_syndicate_live_beta" | jq .
```

### `GET /ops/health`

Подробная диагностика cache/refresh. В отличие от `/health`, endpoint закрыт admin key.

```json
{
  "ok": true,
  "serving_ok": true,
  "freshness_ok": true,
  "degraded": false,
  "data_dir": "/var/lib/hs-data-api",
  "sources": 97,
  "states": {
    "ok": 97
  },
  "hard_failed_sources": [],
  "semantic_failed_sources": [],
  "semantic_failures": [],
  "cached_sources": [],
  "cached_after_failure_sources": [],
  "stale_sources": [],
  "stale_count": 0,
  "upstream_pending_sources": [],
  "cached_count": 0,
  "cached_after_failure_count": 0
}
```

`upstream_pending_sources` — источники, у которых upstream ещё не опубликовал
следующий выпуск (сейчас это возможно только для `vicious_syndicate_radars` в
состоянии `upstream_publication_pending`). API отдаёт их последний полный
dataset, парсеру нечего забирать, поэтому такой источник не входит в
`stale_sources`, `cached_sources`, `cached_after_failure_sources` и не делает
`freshness_ok=false`. Любое другое состояние того же источника (ошибка парсера
или транспорта) учитывается как обычно. CLI `freshness-check` остаётся строгим.

`serving_ok=false` выставляется не только при transport/refresh error, но и когда
уже сохранённый dataset не проходит contract или семантическую проверку (например, все
архетипы являются `Other <Class>` или radar относится к старому отчёту). В
`GET /sources/{source_id}` тот же объединённый результат доступен в поле
`semantic_quality`; подробный contract report находится во вложенном `contract`.

### `GET /health/premium`

Локальная проверка premium auth без сетевого live-probe.

```bash
curl -s -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/health/premium" | jq .
```

Live probe:

```bash
curl -s -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/health/premium?live=true" | jq .
```

Проверяет:

- HSReplay saved session и premium-readable endpoint.
- Vicious Syndicate premium Firebase data availability.

Ответ не возвращает cookie values, токены, session id и Firebase auth token.

### `GET /ops/summary`

Query parameters:

| Parameter | Type | Default | Описание |
| --- | --- | --- | --- |
| `since_hours` | float | `24.0` | Окно анализа от `1` до `168` часов. |

Пример:

```bash
curl -s -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/ops/summary?since_hours=48" | jq .
```

### `GET /ops/provider-usage`

Сводка по каждому вызову Decodo, Scrape.do, Firecrawl и Scrapfly из
`data/provider-usage.sqlite3` (хранение 90 дней, сутки в UTC). Вызов считается
успешным, если провайдер вернул 2xx и ответ прошёл проверку содержимого
каскада; иначе он неудачный с кодом причины (`http_429`, `target_403`,
`content_rejected`, `blocked_content`, `timeout`…). В учёт попадают хост и
усечённый SHA-256 адреса, но не сам URL, ключи или тело ответа.

| Parameter | Type | Default | Описание |
| --- | --- | --- | --- |
| `days` | int | `30` | Окно от `1` до `90` суток, включая текущие. |
| `provider` | enum | — | `decodo`, `scrape_do`, `firecrawl` или `scrapfly`. |
| `source_id` | string | — | Только вызовы одного источника. |

Ответ: `totals`, `providers` и `daily` (всего, успешных, неудачных,
`success_rate`, `avg_ms`, `p95_ms`, `bytes`, `cost_units`, `cost_usd`,
`usd_per_1k_success`), `sources`, `failure_reasons` и `pricing`. Стоимость
хранится в единицах провайдера: кредиты Scrape.do из заголовка
`scrape.do-request-cost`, кредиты Firecrawl и Scrapfly из ответа, у Decodo —
один оплачиваемый запрос за доставленный 2xx. Перевод в доллары использует
`HS_DECODO_USD_PER_UNIT`, `HS_SCRAPE_DO_USD_PER_UNIT`,
`HS_FIRECRAWL_USD_PER_UNIT` и `HS_SCRAPFLY_USD_PER_UNIT`; без них берутся
цены по умолчанию (`pricing.*.basis = "default"`).

### `GET /ops/events`

Query parameters:

| Parameter | Type | Описание |
| --- | --- | --- |
| `limit` | int | 1-2000 events. |
| `source_id` | string | Фильтр по source id. |
| `event` | string | Фильтр по типу event. |
| `action` | string | Фильтр по action. |
| `action_group` | string | Фильтр по группе action. |
| `level` | string | `info`, `warn`, `error`. |
| `trace_id` | string | Фильтр по trace. |
| `run_id` | string | Фильтр по refresh run. |
| `since_hours` | float | Окно анализа. |

Пример:

```bash
curl -s -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/ops/events?since_hours=48&level=error&limit=20" | jq .
```

## SQL-backed Endpoints

### `GET /api/db/decks`

Query parameters:

| Parameter | Type | Описание |
| --- | --- | --- |
| `class_name` | string | Фильтр по классу. |
| `format_name` | string | `Standard`, `Wild`, etc. |
| `source_id` | string | Фильтр по источнику. |
| `min_win_rate` | float | Минимальный win rate. |
| `q` | string | Поиск по title/archetype/deck_code. |
| `limit` | int | По умолчанию 50. |
| `offset` | int | От 0 до 2 147 483 647. |

В режиме Phoenix с PostgreSQL запрос `GET /v1/constructed/decks` без источника
для Standard, Wild и обоих форматов читает последние проверенные таблицы
`phoenix_import.deck_listing` и `deck_listing_snapshots`. Можно указать
`source_id=hsguru_decks`. Формат задаётся через `format_name` или `format`.
По умолчанию используется `period=past_week`, также доступны `past_day` и `past_30_days`.
Фильтры включают `min_games` от 10, `min_win_rate`, `class_name`,
`archetype` и `q` по архетипу или коду. Сортировки `order_by` включают
`newest_deck` (порядок источника внутри каждого формата), `total`, `winrate`,
`duration`, `turns` и `dust`. Направление задаёт `direction=asc|desc`.
Каждый формат объединяет все ранги, регионы, соперников и варианты монетки.
Запрос отдельного среза этих осей вернёт 422. Если снимок неполон,
API возвращает 503. Позиции без состава считаются в `meta.source_empty_positions`.
В расчёт статистики попадают только проверенные колоды.

Для архива составов используйте `source_id=phoenix_collection`. Здесь доступны
формат, класс, поиск по коду, limit и offset. Порядок задаётся первым наблюдением
от новых к старым, затем кодом. В архиве отсутствуют игры и процент побед.
Идентификатор записи возвращается как `collection_id`. При `quality=reference_only`
доступна ссылка на состав HSReplay без игрового кода. Одна и та же колода может
иметь разные идентификаторы источников. Значение `missing_class` помечает запись
без класса, `unsupported_size` указывает на размер вне 20, 30 и 40 карт.

В `GET /v1/hsguru/archetypes` один из этих трёх периодов
объединяет мету с примерами до пяти колод на архетип того же периода и формата.
У Рыцаря смерти приоритет у точного названия. Если в мете нет варианта с рунами,
примеры попадают в общий архетип с сохранением XL. В title остаётся исходное название.
Проверенные примеры доступны и при повторах на границах страниц источника.
Число неподтверждённых повторов указано в criteria.unresolved_boundaries,
позиций без состава — в criteria.source_empty_positions. Количество игр архетипа
берётся из меты. У полного списка колод сохраняется строгая проверка повторов.
Время актуальности учитывает более раннее наблюдение. Без периода сохраняется
каталог текущего окна патча или события.

Здесь и в `GET /v1/constructed/decks` размер страницы ограничен 200 строками.
В старом индексе сначала идут последние обновления, при одинаковом времени первым идёт меньший `id`.
Для исторических победных колод арены явно укажите
`source_id=hsreplay_arena_winning_decks`. Без этого фильтра они исключены.
`total` (в v1 это `meta.count`) и строки читаются из одной версии базы.
Снимок общий только внутри одного ответа. Между страницами возможны обновления.
`ETag` учитывает содержимое страницы и счётчик. Для условного чтения повторите
тот же запрос с `If-None-Match`. Если состав выдачи меняется во время обхода,
повторите его и сверьте уникальные `id`.

### `GET /api/db/cards/trends`

Query parameters:

| Parameter | Type | Required | Описание |
| --- | --- | --- | --- |
| `card_name` | string | yes | Название карты. |
| `source_id` | string | no | Фильтр по source id. |
| `class_name` | string | no | Фильтр по классу. |
| `limit` | int | no | По умолчанию 100. |

## Source IDs

### HSGuru

- `hsguru_streamer_decks_legend_1000`
- `hsguru_meta_standard_legend`
- `hsguru_meta_standard_diamond_4to1`
- `hsguru_meta_standard_top_5k`
- `hsguru_meta_standard_top_legend`
- `hsguru_meta_wild_legend`
- `hsguru_meta_wild_diamond_4to1`
- `hsguru_meta_wild_top_legend`
- `hsguru_meta_wild_top_5k`
- `hsguru_matchups_legend`
- `hsguru_matchups_wild_legend`
- `hsguru_matchups_diamond_4to1`
- `hsguru_matchups`
- `hsguru_archetype_analysis`
- `hsguru_mulligan`
- `hsguru_streamers`

### HSReplay

- `hsreplay_mulligan`
- `hsreplay_battlegrounds_comps`
- `hsreplay_battlegrounds_heroes`
- `hsreplay_battlegrounds_minions`
- `hsreplay_battlegrounds_compositions`
- `hsreplay_battlegrounds_trinkets_lesser`
- `hsreplay_battlegrounds_trinkets_greater`
- `hsreplay_arena`
- `hsreplay_arena_legendaries`
- `hsreplay_arena_winning_decks`
- `hsreplay_arena_cards_advanced`
- `hsreplay_decks_trending`
- `hsreplay_cards_legend_included_winrate`
- `hsreplay_cards_legend_included_popularity`
- `hsreplay_cards_legend_1d`
- `hsreplay_cards_wild_legend_1d`
- `hsreplay_meta_archetypes_legend_eu_1d`
- `hsreplay_meta_top_1000_legend_1d_firecrawl`
- `hsreplay_meta_legend_1d_firecrawl`
- `hsreplay_meta_diamond_4to1_1d_firecrawl`
- `hsreplay_arena_class_pages_firecrawl`

### Firestone

- `firestone_standard`
- `firestone_wild`
- `firestone_battlegrounds_comps`
- `firestone_battlegrounds_cards`
- `firestone_battlegrounds_spells`
- `firestone_arena_cards_normal`
- `firestone_arena_cards_underground`
- `firestone_arena_legendaries_underground`
- `firestone_arena_legendaries_normal`

### Other Sources

- `heartharena_tierlist`
- `metastats_decks`
- `metastats_matchups`
- `hearthstone_decks`
- `vicious_syndicate_radars`
- `vicious_syndicate_live_beta`

## Structured Data Types

`data.structured.type` определяет схему payload.

| Type | Основные поля | Источники |
| --- | --- | --- |
| `card_stats` | `cards[]` with `id`, `dbfId`, `deck_popularity`, `copies`, `deck_winrate`, `games_played`, `wins_when_played`, `kept`, `winrate_when_drawn`, `avg_turns_in_hand`, `avg_turn_played_on` | HSReplay cards |
| `arena_card_tiers` | `cards[]`, `by_class`, `total_cards`, `primary_class` | HSReplay Arena advanced |
| `arena_class_pages` | `classes[]` with `class`, `slug`, `win_rate`, `pct_7_plus`, `pick_rate`, `num_drafts`, per-class Firecrawl status | HSReplay Arena class pages |
| `bg_heroes` | `heroes[]` with `hero`, `dbfId`, `pick_rate`, `best_comp`, `avg_placement`, `tier`, `placement_distribution` | HSReplay BG heroes |
| `bg_minions` | `minions[]` with `minion`, `minion_dbf_id`, `impact`, `win_share`, `popularity` | HSReplay BG minions |
| `bg_compositions` | `compositions[]` with `type`, `first_place`, `avg_placement`, `popularity`, `placement_distribution` | HSReplay BG compositions |
| `hsreplay_meta_archetypes` | `classes[]` grouped by class, each with `archetypes[]` | HSReplay meta archetypes |
| `vicious_live` | `class_distribution`, `deck_distribution`, `tier_list` | VS Data Reaper Live |
| `vicious_syndicate_radars` | `classes_summary`, `radars[]`, `nodes[]`, `edges[]` | VS radars |
| `metastats_decks` | `decks[]` with archetype/deck/card details | MetaStats decks |
| `metastats_matchups` | `matchups[]`, `archetypes[]` | MetaStats matchups |
| `hearthstone_decks` | `decks[]`, `standard_count`, `wild_count` | Hearthstone-Decks |
| `firestone_standard`, `firestone_wild` | `decks[]`, `archetypes[]`, metadata/totals; `winrate` is `0..1` | Firestone Standard/Wild Legend last-patch |
| `bg_card_stats` | `tiers` keyed by tavern tier | Firestone BG cards/spells |

Structured datasets created by API-first parsers include:

```json
{
  "schema_validation": {
    "ok": true,
    "type": "card_stats",
    "validated": true
  }
}
```

If a legacy/generic dataset has no registered schema, `validated` can be `false` with `reason: "no schema registered"`.

### Контракт полноты данных v1

Новые snapshots источников `hsreplay_battlegrounds_minions`,
`hsreplay_arena_cards_advanced`, `hsreplay_arena_legendaries` и
`firestone_standard` и `firestone_wild` публикуют проверяемый контракт:

```json
{
  "completeness_schema_version": 1,
  "population_completeness": "unverifiable",
  "upstream_freshness": {
    "status": "fresh",
    "reason": null,
    "observed_at": "2026-08-14T02:20:00+00:00",
    "age_seconds": 3600,
    "evidence": ["meta_period_id", "selected_params", "last_modified"],
    "meta_period_id": 16,
    "selected_params": [
      "ArenaGameTypeFilter.BGT_UNDERGROUND_ARENA",
      "ArenaTimestampRangeFilter.LAST_4_DAYS"
    ],
    "filters_match": true,
    "response_headers": {}
  },
  "row_retrieval": {
    "raw_rows": 901,
    "eligible_rows": 901,
    "normalized_rows": 900,
    "explained_drops": 0,
    "unexplained_drops": 1,
    "drop_reasons": {
      "explained": {},
      "unexplained": {"normalizer_rejected": 1}
    },
    "scope": "primary_class:ALL"
  },
  "cards": [
    {
      "deck_winrate": null,
      "field_availability": {
        "deck_winrate": {
          "available": false,
          "reason": "no_games_in_window"
        }
      }
    }
  ]
}
```

`row_retrieval` обязан удовлетворять условиям
`raw_rows >= eligible_rows >= normalized_rows` и
`raw_rows - normalized_rows = explained_drops + unexplained_drops`. Суммы в
`drop_reasons` должны совпадать с соответствующими счётчиками. Разрешённый
список причин для `explained` сейчас пуст: произвольное объяснение не позволяет
выдать потерянную строку за успешное получение. Для Arena Cards считается
только выбранный первичный class slice, а для Arena Legendaries — уникальные
package keys, поэтому дубликаты классовых представлений не искажают процент.
Для `hsreplay_arena_legendaries` объект дополнительно содержит
`bucket_coverage`: фиксированный `expected_buckets` (`ALL` и 11 классов),
фактически полученные `observed_buckets`, отсутствующие `missing_buckets`,
неизвестные `unknown_buckets` и `duplicate_bucket_package_keys`. Пустой список
строк внутри ожидаемого bucket допустим, но отсутствие самого ключа, неизвестный
bucket или повтор пары `(bucket, package_key)` делают snapshot неполным. Поэтому
free/Firecrawl-ответ только с `ALL` может использоваться как диагностический
fallback, но не публикуется как новый полностью полученный v1 snapshot.

При заданном `HS_PHOENIX_SOCKET` сборщик легендарных карт арены выбирает
один отчёт до начала работы. По умолчанию это открытый `card_packages/free`.
Для замены полной копии нужны непустые данные по `ALL` и каждому из 11 классов.
Публикация содержит только данные из одного ответа. Смешивания с отдельной
статистикой карт или HTML нет. При отказе выбор отчёта до конца задания
не меняется. Неполная выборка, отказ или сообщение о подготовке отчёта
сохраняют прежнюю публикацию и её дату.

### Открытые винрейты легендарных наборов

Получить наблюдения по всем классам можно через
`GET /v1/arena/legendary-winrates`. Для общего итога укажите `bucket=ALL`,
для одного класса его код в верхнем регистре, например `bucket=MAGE` или
`bucket=DEMONHUNTER`. Без параметра возвращаются все 12 разбивок. Значение
`limit` по умолчанию равно 500, допустимы значения от 1 до 2 000, `offset`
от 0 до 24 000. Общее число строк после выбора класса указано в `meta.count`.
Ошибочные параметры дают HTTP 422.

Это отдельный отчёт по Подземной арене за четыре дня. В каждой строке есть
`bucket`, идентификатор основной карты `package_key_card_id`, остальные карты
`package_card_ids` с сохранением повторов и процент побед `win_rate`.
Значение `null` означает, что источник не прислал числовую оценку для этого класса.
Ноль означает 0%. Оценка набора, частоты выбора и предложения карт не переносятся
из другой публикации.

Поля `meta.groups` и `meta.class_buckets` показывают размер всего отчёта.
`meta.available_win_rates` считает числовые значения среди выбранных строк до
пагинации. В `source_modified_at` передаётся время обновления на стороне HSReplay,
в `fetched_at` и `observed_at` начало и конец сбора. После шести часов с учётом
возраста ответа в кеше `meta.stale` становится истинным. GET и HEAD используют
одинаковый ETag. Он меняется при переходе в устаревшее состояние. Отсутствие
проверенной копии даёт HTTP 503 с `Cache-Control: no-store`.

Сбор идёт в том же запросе открытого отчёта. Ответ принимается только при
подтверждённом HTTP 200 и свежем времени источника, с общим итогом и всеми
11 классами. Для одного периода проверяется сохранность состава опубликованных
наборов. Список хранится отдельно от полного отчёта в
`.phoenix/arena-winrates/current.json`. Предыдущая версия доступна как
`previous.json` в той же папке. Открытая выборка не меняет дату полной версии.
После её записи статус полной версии получает причину
`phoenix_arena_public_winrates`. Сама по себе эта причина не разрешает переход
на клиент аккаунта.

### Выбор отчёта для аккаунта

Причина `phoenix_arena_public_partial` означает, что подтверждённый ответ
HTTP 200 содержит корректный свежий итог с известными параметрами, но без
части классов. Проверяются номер обращения к поставщику, источник, запрос
открытого JSON, фактическое время обращения, статус и результат. В кеше
такого обращения нет. Поэтому попадание в кеш, ошибку разбора, отказ
в доступе или прежний полный файл нельзя принять за это наблюдение.

Полный `card_packages` через существующий клиент аккаунта допускается только
при одновременном выполнении всех условий.

- Оператору отдельно подтверждён доступ аккаунта именно к полному отчёту.
  Только в таком случае в окружении развёртывания указывают
  `HS_HSREPLAY_ARENA_PACKAGES_CONFIRMED=1`. По умолчанию подтверждение
  отсутствует. Разрешение на автоматизацию и общая подписка сами по себе
  не подтверждают право на этот отчёт.
- За последние сутки предыдущее задание зарегистрировало
  `phoenix_arena_public_partial` или опубликовало проверенный отчёт
  с `source.selection=confirmed_account`. На это указывают статус задания
  и данные публикации. После отказа или истечения срока вновь проверяется
  открытая выборка в очередном плановом запуске.
- Штатная проверка аккаунта при обработке муллигана подтвердила подписку
  менее трёх часов назад. Ей соответствует успешный ответ HTTP 200 в журнале
  и после него не было отказов 401 или 403 через аккаунт. Общая пауза
  не действует. Отдельная проверка подписки с сайта не запрашивается.

Условия повторно проверяются перед обращением к аккаунту. В случае их
изменения запущенное задание останавливается локально. Полный ответ
принимается только при подтверждённой свежести и всех 12 разбивках.
Подтверждение на этот отчёт не распространяется на другие функции HSReplay.

При чтении `/datasets/hsreplay_arena_legendaries`, записи новой публикации,
проверке доступности и восстановлении после отказа Phoenix сверяет состав
каждой группы. Число разделов считается по объединению ключей `by_class`.
Разные наборы могут предлагаться разным классам. Для каждого набора обязателен
итог `all`, совпадающий с показателями верхнего уровня. Проверяются идентификаторы
карты, уникальность групп, метрики, время, источник и согласованность полей
`structured` и `hsreplay_extracted`. При повреждении файла GET и HEAD возвращают
503 без кеширования. После замены исправного файла меняется и ETag, даже если
дата получения осталась прежней. Для повторного выбора полного отчёта подходит
только подтверждённая публикация с данными о свежести исходного ответа.

При записи отчёта Phoenix сравнивает время начала сбора, момент наблюдения
ответа и обе известные даты `Last-Modified` с сохранённой версией. Если
какая-либо из этих дат стала раньше, предыдущая публикация остаётся на месте.
Одинаковая дата источника допустима при повторном получении отчёта. Для одного
режима арены уменьшение `meta_period_id` считается конфликтом до проверки.
Между режимами идентификаторы периодов не сравниваются. При чтении и записи
даты и заголовки повторно проверяются на момент сбора. Сохранённая копия без
`Last-Modified` остаётся доступной с отметкой `unknown`, если дата наблюдения,
номер периода и фильтры согласованы. Она не доказывает свежесть или право на
полный отчёт.

`population_completeness="unverifiable"` обязателен для трёх HSReplay v1
схем: upstream не публикует total/pagination contract, поэтому API не заявляет
полноту всей популяции. `upstream_freshness.status` отделяет свежесть upstream
представления от времени нашего HTTP-запроса. BG доказывает её body-полем
`as_of` и допускает возраст до 36 часов; Arena требует точные filters,
положительный `meta_period_id` и `Last-Modified` не старше 6 часов. Заголовок
`Date` сохраняется только как контекст и не является доказательством изменения
данных.

Для открытых JSON-ответов HSReplay Phoenix передаёт значения `Last-Modified`
и `Age` в числовых полях `source_time.modified_unix` и `source_time.age_seconds`.
На стороне клиента эти значения относятся только к текущей попытке чтения.
При попадании в кеш сохраняется исходное время. Следующая загрузка того же
ключа без заголовков не получает время от предыдущей попытки. Поле с `null`
считается ошибкой формата. Отсутствие поля означает, что данных о времени нет.
Если сервис еще готовит отчёт и указывает ожидание больше 60 секунд,
текущий запуск завершается для этого запроса без раннего повтора.

`stale`, неверные filters/metadata, malformed/future timestamps и mismatch
body/header блокируют новый snapshot. Отсутствие target headers у fallback
фиксируется как `unknown` (`missing_last_modified` или
`transport_evidence_unavailable`), а не как выдуманная свежесть. Такой
кандидат может пройти остальные content gates, но не считается complete-fresh
в telemetry; LKG продолжает обслуживаться при отклонении кандидата.

Отсутствующее поле засчитывается как полученное только при согласованном
`field_availability.available=false` и детерминированной причине из списка:

| Источник | Поля | Допустимые объяснения отсутствия |
| --- | --- | --- |
| `hsreplay_battlegrounds_minions` | `impact`, `win_share`, `popularity` | `no_current_patch_aggregates`, `insufficient_current_patch_sample` |
| `hsreplay_arena_cards_advanced` | `deck_winrate`, `winrate_when_drawn`, `winrate_when_played` | `no_games_in_window` |
| `hsreplay_arena_legendaries` | `winrate`, включая каждый `by_class` bucket | `upstream_unavailable_at_zero_pick_rate` |
| `hsreplay_arena_legendaries` | `score`, включая каждый `by_class` bucket | `upstream_score_not_reported` |
| `firestone_standard`, `firestone_wild` | `core_cards` | `generic_class_bucket_without_observed_deck_cluster`, `upstream_explicit_empty_core_cards` |

Firestone может передать пустой список базовых карт при наличии колоды и
статистики архетипа. В этом случае API сохраняет запись и отмечает
недоступность `core_cards`. Отсутствие поля или неверный тип отклоняются.
Для нового снимка базовые карты должны быть указаны как минимум у 80% колод
и 80% архетипов.

В v1 числовые значения проверяются до форматирования. Arena rates должны быть
конечными числами в диапазоне `0..100`; `false`, `NaN`, бесконечность,
произвольный текст и значения вне диапазона отвергаются. `score` обязан быть
конечным числом либо `null` с согласованным
`field_availability.score=upstream_score_not_reported`; подстановка нуля вместо
отсутствующего upstream-значения запрещена. `avg_copies` — конечное
неотрицательное число. У Arena Legendaries каждый package обязан иметь
непустой `package_card_ids`, а каждый нормализованный элемент `cards[]` —
непустой `card_id` и положительный целый `count`. Уникальность идентичностей
также входит в retrieval gate: `card_id` для Arena Advanced,
`minion_dbf_id` для BG minions, `(bucket, package_key)` для Arena Legendaries,
отдельно `decklist` и `archetype_id` для Firestone.

Показатели в `status.quality` имеют разные назначения:

- `quality_score` и `metric_availability_score` показывают долю реально
  заполненных критичных метрик;
- `retrieval_completeness_score` показывает честную полноту получения и равен
  минимуму из полноты критичных полей и полноты строк;
- `retrieval_complete=true` возможен только без необъяснённых пропусков,
  конфликтов descriptors и потерь строк. Для Arena Legendaries в расчёт входит
  отдельные показатели `critical_fields["by_class.winrate"]` и
  `critical_fields["by_class.score"]` по всем class buckets.

Порог `min_field_fill_rate` строгой v1-схемы использует retrieval-долю
(`available + allow-listed explained_unavailable`), сохраняя
`metric_availability_score` как сырой процент реально заполненных значений.
Поэтому низкая выборка после патча не маскируется как наличие метрик, но и не
считается ошибкой получения, если причина согласована и входит в allow-list.
Для BG minions дополнительно проверяются placements `1..8`, физический
`impact` в `-7..7`, rates `0..100`, целые неотрицательные counts и
reconciliation placement sums.

Поддерживается только точная версия `completeness_schema_version=1`; явно
переданные `0`, `2` или неизвестная будущая версия отклоняются fail-closed.
Snapshot без `completeness_schema_version` считается legacy: он остаётся
доступным во время постепенного перехода, а `retrieval_completeness_score` и
`retrieval_complete` для него равны `null`, то есть «неизвестно», а не
«успешно». При `effective_state=ok_cached` показатели относятся к фактически
отдаваемому LKG snapshot; диагностика отклонённого свежего кандидата хранится
отдельно в `last_refresh_quality`.

Для `hsreplay_cards_legend_1d` повторная синхронизация опубликованной версии
меняет статус попытки, даже если планировщик отложил запрос. При точном
совпадении файла и проверенного снимка она сохраняет предыдущие резервные копии
и время изменения файла. В SQLite для одной пары `source_id` и `fetched_at`
повторная синхронизация сохраняет существующую запись об успешной загрузке.
Она восстанавливает недостающие записи и исправляет расхождения в статистике
карт за этот день. Старые дубликаты в журнале остаются без изменений.
При подсчёте числа загрузок за прошлые периоды считайте уникальные даты и
время `fetched_at` среди строк `state = 'ok'` этого источника.

## Examples

HSReplay cards, Legend, last 1 day:

```bash
curl -s "https://api.kolodahearthstone.com/datasets/hsreplay_cards_legend_1d" \
  | jq '.data.structured.cards[0:5]'
```

HSReplay Wild cards, Legend, last 1 day:

```bash
curl -s "https://api.kolodahearthstone.com/datasets/hsreplay_cards_wild_legend_1d" \
  | jq '.data.structured.cards[0:5]'
```

HSReplay meta archetypes grouped by class:

```bash
curl -s "https://api.kolodahearthstone.com/datasets/hsreplay_meta_archetypes_legend_eu_1d" \
  | jq '.data.structured.classes[] | {class, winrate, popularity, games, archetypes: .archetypes[0:3]}'
```

HSReplay Battlegrounds heroes:

```bash
curl -s "https://api.kolodahearthstone.com/datasets/hsreplay_battlegrounds_heroes" \
  | jq '.data.structured.heroes[0:5]'
```

Vicious Syndicate Live tier list:

```bash
curl -s "https://api.kolodahearthstone.com/datasets/vicious_syndicate_live_beta" \
  | jq '.data.structured.tier_list'
```

Detailed source diagnostics:

```bash
curl -s -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/ops/health" | jq .
```

Premium auth live probe:

```bash
curl -s -H "X-API-Key: ${HS_API_KEY}" \
  "https://api.kolodahearthstone.com/health/premium?live=true" | jq .
```
