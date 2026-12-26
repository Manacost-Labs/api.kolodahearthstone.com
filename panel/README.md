# Web panel

Battlegrounds imports recognize HearthstoneJSON `ABERRATION` as `aberration`
(«Аберрация») in the API and panel filters. After deploying this change, run
the existing `kolodahs-sync@cards.service` job to repair previously imported
cards with a null creature type. The normal import updates existing rows even
when their source payload hash is unchanged; no schema migration is needed.
Regression check: `php panel/tests/battleground_creature_types_test.php`.

This directory owns the PHP data operations and authentication of the
authenticated database panel at `https://api.kolodahearthstone.com/`.
The interface lives in [panel-next](../panel-next/README.md); the former PHP
view at `/index.php` has been retired. Only GitHub user `Zulut30` is allowed to
open it. The public REST compatibility surface is under `/api/v1`, while the
central GraphQL API is under `/v1/`.

Runtime-only files are deliberately excluded from Git:

- `config.php` contains the database connection settings;
- `uploads/` contains generated media;
- `var/` contains caches and synchronization state;
- GitHub OAuth and API-token credentials live below `/var/lib/koloda/`.

Production layout:

| Path | Purpose |
|---|---|
| `/srv/api-kolodahearthstone/panel/releases/<id>` | immutable code release |
| `/srv/api-kolodahearthstone/panel/current` | active release symlink |
| `/srv/api-kolodahearthstone/panel-data/uploads` | persistent media |
| `/srv/api-kolodahearthstone/panel-data/var` | persistent cache and job state |
| `/etc/api-kolodahearthstone/panel-config.php` | private database config |

Deploy from the repository root with `sudo scripts/deploy-panel.sh`. The script
creates a new release and switches `current` atomically. It never copies or
deletes the persistent data directories.

Before deploying a release that creates a new MariaDB table, apply its
PostgreSQL mirror with `sudo platform/scripts/apply-migrations.sh`: the shadow
sync stops on unknown tables. Manual card corrections need
`010_battlegrounds_card_overrides`; see
[SYNC_RELIABILITY.md](docs/SYNC_RELIABILITY.md#battlegrounds-manual-corrections).

## Пул Полей сражений 36.6.1

`data/battleground-pool-36.6.1.json` фиксирует официальную ротацию от
22 сентября 2026: 35 удалений, 22 возвращённых существа таверны, новые
существа и пять игровых версий Dark Paradox. Три создаваемых Volumizer,
божества и карточка-заглушка Dark Paradox не становятся предложениями таверны.

HearthstoneJSON от 16 сентября уже содержит новые карты, но ещё старые флаги
пула. Импортер применяет поправку только к проверенному SHA-256 состава пула
и сохраняет источник поправки в истории изменений. Исходные карточки не
удаляются; `in_pool=0` оставляет их доступными в архиве. Золотые версии
сохраняют отдельные исходные флаги и связь с обычной картой.

Когда upstream полностью совпадает с поправкой, она автоматически перестаёт
применяться. Если пришёл другой, противоречащий список, импорт останавливается
до записи карточек с сообщением `review patch`: сверить очередной официальный
патч, обновить либо удалить временную поправку и повторить синхронизацию.
Не менять контрольную сумму без проверки нового состава.

Проверка: `php panel/tests/battleground_pool_patch_test.php`. После выкладки
запустить `kolodahs-sync@cards.service` и проверить 304 обычных существа в
актуальном пуле, включая 27 аберраций. Общий аудит изображений может отдельно
сообщать о внешних картинках золотых Dark Paradox; это не отменяет импорт.

## Constructed preview metadata

Constructed previews resolve class, card type and rarity IDs through Blizzard's
metadata endpoint, including cards not yet published in HearthstoneJSON. A missing
metadata dictionary stops publication. Constructed Wiki sync uses the newest of
its default index and the shared Wiki index; an explicit custom index is preserved.

## Aberration classification repair

The scanner and REST vocabulary share `lib/battleground_creature_types.php`.
`ABERRATION` maps to `aberration` / `Аберрация`. Repair existing unclassified
minions from their latest stored upstream snapshot with:

```bash
php panel/scripts/repair_aberration_types.php          # read-only plan
php panel/scripts/repair_aberration_types.php --apply  # transaction after backup
```

Run against the approved runtime release with its private configuration, never
copy credentials into the repository. The repair requires agreement between
available source locales. It does not change stats, pool membership or source
hashes. Publish the API vocabulary and scanner together; then verify
`/api/v1/cards?creature_type=aberration&in_pool=1` and the library's client filters.

## Nginx configuration

`scripts/deploy-panel.sh` copies the templates into the panel release. Install
the host configuration separately. Before enabling the updated `/uploads/`
location, check `nginx -V` for `--with-threads` and allow three threads per
worker. Include `nginx/koloda-images-main.conf` once at the top level of
`nginx.conf`, before `http {}`. Keep it outside the HTTP `conf.d` directory.
Reuse the same `koloda_images` pool across sites. Run `nginx -t` with the pool
and vhost together before reloading. On rollback, remove the pool only after
all sites have stopped referencing it.

The pool handles file reads. A slow filesystem lookup during `try_files`
can still block the worker.

The public compatibility API's Nginx cache needs both
`nginx/api.kolodahearthstone.com.conf` (server configuration) and
`nginx/koloda-rest-cache.conf` (install as
`/etc/nginx/conf.d/31-koloda-rest-cache.conf` in the HTTP context). Validate with
`nginx -t` before reloading. Keep the cache key's API version synchronized with
`api/index.php`. The cache applies only to public `/api/v1`, not auth, token
issuance or the panel bridge. See `../docs/card-tiles.md` for client layers.
