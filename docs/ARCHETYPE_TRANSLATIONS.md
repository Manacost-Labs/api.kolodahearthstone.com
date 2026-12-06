# Переводы архетипов (`/translate/archetype`)

Единый справочник и сервис перевода названий архетипов Hearthstone с английского
на русский для всей экосистемы (`hearthpulse.net`, `archetype.manacost.app`,
`api.blizzcore.ru` / Deckview, `kolodahs.ru`, WordPress-плагины `hs-manacost.ru`,
Balance Radar).

## Хранилище и слои сопоставления

Данные хранятся в отдельной WAL-базе SQLite
`<HS_API_DATA_DIR>/archetype-translations.sqlite3` (по умолчанию
`data/archetype-translations.sqlite3`):

- `archetype_translations` — ручные (`manual`) и импортированные (`blizzcore`)
  записи. Допускаются одинаковые русские названия у разных английских написаний
  одного архетипа (`C'Thun DH` / `C'Thun Demon Hunter`).
- `archetype_translation_meta` — монотонный номер ревизии `revision` (инкремент
  на каждую запись; используется в сильном `ETag` и межуоркерном кэше).
- `archetype_translation_history` — аудит одиночных и массовых правок с
  `batch_id` и поддержкой атомарного отката (`POST /translate/archetype/undo/{batch_id}`).
- `archetype_deck_codes` — кэш найденных кодов колод по ключу архетипа.

Слои перевода в режиме `mode=layered` (по умолчанию):

1. Точное совпадение в ручных записях (`manual`).
2. Встроенный словарь (`FALLBACK_MAP`, исправления транслитов и алиасов).
3. Точное совпадение в записях `blizzcore`.
4. Полный автоперевод по словарю терминов и классов (`auto`, без неизвестных слов).
5. Самый длинный вложенный ключ из объединённого словаря + остаток в скобках (`partial`).
6. Частичный автоперевод (`auto`) либо исходная строка без изменений (`none`).

## Публичные маршруты (без авторизации)

### `GET /translate/archetype`

Два режима:

1. **Перевод по имени** — если передан `name` (можно повторять:
   `?name=Dragon+Warrior&name=Control+Priest`) или `names` (через запятую):

```bash
curl -fsS 'https://api.kolodahearthstone.com/translate/archetype?name=Dragon+Warrior'
```

Ответ для одного имени включает поля верхнего уровня `name`, `translated`,
`match` (`exact | fallback | auto | partial | none`), `source`, `borrowed_from`
и массив `items`. Поддерживаются `mode=layered|table` и `disambiguate=true|false`.

2. **Справочник** — без `name`/`names`. Фильтры: `search`, `source`
   (`manual | blizzcore`), `class_key`, `has_latin`, `only_duplicates`,
   `sort` (`name | recent`), `include_map`, `limit` (до `5000`), `offset`.
   Поддерживает `If-None-Match` → `304 Not Modified` со специфичным для набора
   параметров сильным `ETag`. Поле `updated_by` в публичных ответах скрыто.

### `POST /translate/archetype/batch`

Пакетный перевод до `1000` названий (каждое до `180` символов) за один запрос:

```bash
curl -fsS -X POST https://api.kolodahearthstone.com/translate/archetype/batch \
  -H 'Content-Type: application/json' \
  --data '{"names":["Dragon Warrior","Harold Egglock"],"disambiguate":true}'
```

### `GET /translate/archetype/dictionary`

Полный снимок справочника для сервисов-потребителей (`items`, `layered_map`,
`table_map`, `stats`, `duplicates`, `revision`) с сильным `ETag`
(`"at-r<revision>-<hash>"`).

## Административные маршруты (`admin` scope)

Все маршруты ниже требуют `Authorization: Bearer khs_v1_...` со scope `admin`
(или legacy `X-API-Key`) и отвечают с `Cache-Control: private, no-store`.
Необязательные заголовки `X-Actor-Name` / `X-Actor-Id` (заполняет доверенный
SSO-прокси `archetype.manacost.app`) фиксируются в `updated_by` и истории вместе
с идентификатором токена (`<actor> (<token_id>)` и `details.token_id`).

| Метод | Path | Назначение |
| --- | --- | --- |
| `GET` | `/translate/archetype/coverage` | Сверка таблицы с локальными датасетами HSGuru (матчапы, мета, каталоги Стандарта и Вольного; опционально `?include_extra=true`); возвращает расширенный автоперевод, локальные коды колод и подсказки `manacostHint` |
| `GET` | `/translate/archetype/deck-code` | Подбор кода колоды (`?name=...`, `allow_upstream=true|false`, по умолчанию `true`): кэш → все каталоги HSGuru (включая архив периодов/патчей), стримеры, эспорт, `hs_parses.db` → HSGuru (`legend` + `all`) → похожий локальный архетип (`approximate: true`) |
| `GET` | `/translate/archetype/suggestions` | Подсказки перевода (`?name=...`, опционально `deck_code`, `limit`): улучшенный автоперевод (правила + выученные термины из словаря + HearthstoneJSON карты и состав колоды) + похожие редакторские переводы из мета-отчётов VS и статей `hs-manacost.ru` (по пересечению карт и русским основам) |
| `POST` | `/translate/archetype/items` | Создание ручного перевода (`name_en`, `name_ru`) |
| `PATCH` | `/translate/archetype/items/{item_id}` | Изменение перевода |
| `DELETE` | `/translate/archetype/items/{item_id}` | Удаление перевода (записывается в историю для отката) |
| `POST` | `/translate/archetype/bulk-upsert` | Атомарное пакетное добавление/обновление до `1000` строк (`overwrite_manual`, по умолчанию `true`; `dry_run`, по умолчанию `false`) |
| `POST` | `/translate/archetype/bulk-replace` | Массовая замена по тексту или безопасному regex (`find`, `replace`, `field`, `use_regex`, `match_case`, `whole_word`, `source`, `class_key`, `ids`, `dry_run`, по умолчанию `true`) |
| `GET` | `/translate/archetype/history` | Журнал последних правок и пакетов (`batch_id`, `can_undo`, `count`, `samples`) |
| `POST` | `/translate/archetype/undo/{batch_id}` | Атомарный откат одиночной или массовой операции |

## CLI

```bash
python -m app.cli archetype-translations import-sqlite /path/to/users.sqlite
python -m app.cli archetype-translations stats
```
