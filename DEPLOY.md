# Развёртывание и перенос на другой сервер

Репозиторий: **https://github.com/Manacost-Labs/api.kolodahearthstone.com**

Канонический production checkout для Docker deployment: `/srv/hs-data-api`. Старые non-Docker units в репозитории сохраняют `/opt/hs-data-api` как legacy default; Docker units и новые установки должны использовать `/srv/hs-data-api`.

Перед продакшеном:

- **[docs/API.md](docs/API.md)** — публичные/admin endpoints, source IDs, JSON-схемы.
- **[docs/GRAPHQL_API.md](docs/GRAPHQL_API.md)** — центральная PostgreSQL-база через GraphQL.
- **[docs/API_TOKENS.md](docs/API_TOKENS.md)** — выпуск и ротация scoped-токенов.
- **[docs/HSREPLAY_ARCHETYPE_DATABASE.md](docs/HSREPLAY_ARCHETYPE_DATABASE.md)** — SQLite база HSReplay архетипов, API, CLI и расписание.
- **[docs/SECURITY_AND_PARSING.md](docs/SECURITY_AND_PARSING.md)** — секреты, API, прокси, парсинг, чеклист.

## Быстрая установка с нуля

На чистом сервере (Debian/Ubuntu, нужен root):

```bash
curl -fsSL https://raw.githubusercontent.com/Manacost-Labs/api.kolodahearthstone.com/main/scripts/bootstrap-server.sh | sudo bash
```

Скрипт доставит недостающие зависимости, склонирует репозиторий в
`/srv/hs-data-api`, соберёт образ, поставит systemd-таймеры и дождётся `200`
на `/v1/health`. Повторный запуск безопасен и работает как обновление.

Секретов в репозитории нет, поэтому на первом запуске создаётся
`/srv/hs-data-api/.env.docker` из `.env.example`, и установка останавливается.
Заполните ключи и поднимите сервис:

```bash
sudo nano /srv/hs-data-api/.env.docker
sudo /srv/hs-data-api/scripts/deploy-server.sh
```

Проверить готовность окружения, ничего не устанавливая:

```bash
sudo ./scripts/bootstrap-server.sh --check
```

После установки:

```bash
sudo /srv/hs-data-api/scripts/server-readiness.sh --strict
sudo /srv/hs-data-api/scripts/server-readiness.sh --strict --refresh-all
```

> `scripts/install.sh` — установка прежнего образца, без Docker: venv и юнит
> `hs-data-api.service`, которого на боевом сервере нет. Оставлен для старых
> установок в `/opt/hs-data-api`, для новых не используется.

## Перенос с текущего сервера (с сохранением кэша)

**На старом сервере:**

```bash
cd /srv/hs-data-api
./scripts/export-bundle.sh /tmp/hs-migrate.tar.gz
scp /tmp/hs-migrate.tar.gz user@NEW_SERVER:/tmp/
```

**На новом сервере:**

```bash
sudo ./scripts/install.sh
sudo ./scripts/import-bundle.sh /tmp/hs-migrate.tar.gz
sudo systemctl restart hs-data-api
sudo systemctl start hs-data-api-refresh.timer hs-data-api-refresh-api.timer hs-data-api-freshness-check.timer
sudo ./scripts/server-readiness.sh --strict
```

Архив содержит `/etc/hs-data-api.env`, `datasets/`, `statuses/`, сессию HSReplay и индекс карт — **не публикуйте его в открытый доступ**.

## Проверка надёжности парсера

```bash
./scripts/audit.sh
sudo ./scripts/server-readiness.sh --strict
curl -s http://127.0.0.1:8000/health | jq .
source /etc/hs-data-api.env
curl -s -H "X-API-Key: ${HS_API_KEY}" http://127.0.0.1:8000/ops/health | jq .
/srv/hs-data-api/venv/bin/python -m app.cli freshness-check --since-hours 48
/srv/hs-data-api/venv/bin/python -m app.cli quality-check
```

`/health` — лёгкий публичный liveness. Подробная диагностика источников, stale/cache state и filesystem path теперь находится в admin-only `/ops/health`.

Скрипт `audit.sh` повторно прогоняет единый `validate_candidate_for_publish` по кэшу и показывает источники с расхождением статуса и качества данных. `freshness-check` возвращает non-zero, если есть stale или `cached-after-failure` источники; это отдельный сигнал, потому что refresh job может завершиться systemd-success и при этом оставить старый кэш видимым для API. `quality-check` проверяет все доступные datasets через parser validation, source contracts и quality score. Операционно отключённые источники исключаются. Полный Vicious radar LKG при подтверждённом `upstream_publication_pending` проходит повторную структурную проверку и попадает в warnings, но продолжает считаться несвежим в `freshness-check`. Scores ниже `--min-quality-score` валят команду, а диапазон до `--warn-quality-score` попадает в warning list.

## Структура на сервере

| Путь | Назначение |
|------|------------|
| `/srv/hs-data-api` | Код приложения (git clone) и Docker Compose stack |
| `/var/lib/hs-data-api` | Кэш JSON, статусы, `hsreplay-auth.json` |
| `/etc/hs-data-api.env` | Секреты и настройки (не в git) |
| `systemd/hs-data-api*.service` | API и ежедневный refresh |
| `/srv/api-kolodahearthstone/panel/current` | Активный релиз закрытой веб-панели |
| `/srv/api-kolodahearthstone/panel-data` | Изображения, кеши и состояние панели |
| `/etc/api-kolodahearthstone/panel-config.php` | Приватная конфигурация панели |

Веб-панель разворачивается отдельно от Docker API, но из того же репозитория:

```bash
sudo ./scripts/deploy-panel.sh
```

Скрипт создаёт неизменяемый release и атомарно переключает symlink `current`.
Он не удаляет `panel-data` и не копирует секреты в Git.
`deploy-platform.sh` (его вызывает `deploy-server.sh`) обновляет только код,
SQL, тесты и systemd units платформы; PostgreSQL credentials, connection
metadata и backups остаются на месте.

## Зависимости

- Python 3.12+, venv, `requirements.txt`
- `patchright install chromium` — HSReplay cards, BG heroes, trending
- Docker + `docker compose` — FlareSolverr (HSGuru, часть HSReplay)
- Резидентный прокси (`HS_FETCH_PROXY_URL`) — обязателен при `HS_FETCH_REQUIRE_PROXY=true`

## Обновление кода без потери кэша

Боевая установка обновляется только через git:

```bash
sudo /srv/hs-data-api/scripts/deploy-server.sh
```

Это единственный путь деплоя; он по шагам делает всё нужное:

1. `git pull --ff-only` чистого `origin/main`;
2. платформа: `scripts/deploy-platform.sh` (код, SQL и юниты в
   `/srv/hs-data-platform`) и `platform/scripts/apply-migrations.sh` — до
   рестарта API. Миграции применяются по леджеру `platform.schema_migrations`,
   повторный прогон безопасен. Если миграция упала, API не перезапускается;
3. сборка образа, перезапуск контейнера и ожидание `200` на `/v1/health`
   (опрос каждые 2 с в пределах бюджета 150 с по времени, `HEALTH_TIMEOUT`,
   по умолчанию `HEALTH_RETRIES × HEALTH_DELAY` = 75 × 2; зависший ответ не
   растягивает бюджет — таймаут запроса и пауза обрезаются по остатку). Если
   сервис не поднялся, прежний образ возвращается автоматически;
4. `scripts/install-docker-systemd.sh` (юниты Docker-задач; намеренно
   выключенные таймеры остаются выключенными) и проверка host-side exporter.

Одновременно может идти только один деплой (`flock`). Аварийный обход шага:
`--skip-platform` или `--skip-units`. Развёрнутый коммит остаётся в
`/srv/hs-data-api/.deployed-commit` и в теге `hs-data-api:rollback-<коммит>`.

### Тайминги деплоя

Скрипт печатает длительность каждой фазы (`==> фаза сборка образа: 12.3 с`) и
итог, а в конце одной строкой пишет их в journald с тегом
`hs-data-api-deploy` — и при успехе, и при откате, и при ошибке:

```bash
journalctl -t hs-data-api-deploy -n 20 --no-pager
# commit=ab12cde old=9f8e7d6 result=ok exit=0 total=41.2s fetch=1.9s platform=0.1s build=14.8s up=6.4s health=5.1s units=12.9s
```

Поля: `result` — `ok` (деплой прошёл), `rollback` (здоровье или exporter не
прошли, API возвращён на `hs-data-api:rollback-<old>`), `fail` (ошибка без
отката: сборка, миграции, юниты); `failed_at` — фаза, на которой остановились;
`exit` — код выхода скрипта. Фазы: `fetch` (fetch/pull), `platform` (платформа
и миграции), `build` (сборка образа), `up` (перезапуск контейнера), `health`
(ожидание `200`), `units` (юниты Docker-задач и host-side exporter). Для
`--dry-run` строка не пишется.

Сколько это занимает. Тёплый деплой (слои apt/pip в кэше) пересобирает только
слои после `COPY app` — секунды. Холодная сборка нужна после смены digest
базового образа (`python:3.12-bookworm`, `node:18-bookworm-slim`), после
`docker builder prune` или удаления базового образа: apt, pip и chromium
скачиваются заново. Замер 2026-10-29 (`docker build --no-cache --pull`, сервер
под нагрузкой): сборка 2 мин 6 с — apt ~35 с (102 пакета), pip + chromium
~40 с, экспорт образа ~48 с; вместе с остальными фазами холодный деплой
укладывается примерно в 2,5–3 мин. Если `build` в журнале заметно больше,
смотрите время шагов: `docker build --progress=plain …`.

Посмотреть, что приедет — коммиты, изменения `platform/`, ожидающие миграции,
новые и изменённые юниты, — ничего не меняя:

```bash
sudo /srv/hs-data-api/scripts/deploy-server.sh --dry-run
```

Деплой останавливается, если в рабочем каталоге есть незакоммиченные правки
или `HEAD` после `pull` не равен `origin/main`. Это намеренно: править код
прямо на сервере нельзя, изменения нужно провести через репозиторий. Флага
обхода нет: сохраните правку как patch или ветку и проведите её через PR.

Образ получает label `org.opencontainers.image.revision=<полный SHA>`; скрипт
сверяет его после сборки и не перезапускает контейнер при несовпадении.
Проверить, из какого коммита собран работающий контейнер:

```bash
docker inspect hs-data-api --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}'
```

Ручной откат на прежний образ без пересборки:

```bash
cd /srv/hs-data-api
docker image tag hs-data-api:rollback-<коммит> hs-data-api:local
docker compose up -d --no-deps --no-build api
```

Единственная compose-конфигурация — `docker-compose.yml`.

`scripts/deploy-local.sh` (rsync) предназначен для отдельных тестовых
установок и отказывается работать с `/srv/hs-data-api`: копирование исключает
`.git`, из-за чего каталог перестаёт помнить свою версию — git показывает один
коммит, а на диске лежит другой код.

Перед деплоем merge PR и выбор release commit выполняются отдельно. Не
деплойте непроверенную feature-ветку.

Юниты и миграции ставит `deploy-server.sh`. Если после обновления кода нужно
освежить env-файл хоста:

```bash
cd /srv/hs-data-api
sudo ./scripts/merge-env-example.sh /etc/hs-data-api.env
./scripts/audit.sh
```

Docker jobs that run every five minutes or more often (`run-convergence`,
`plan-convergence`, `reconcile-schedule-ledger`, `refresh-hsguru-streamers`)
execute in the running `hs-data-api` container with `docker exec`, bounded by
`timeout` inside it; the other jobs start their own container with
`docker compose run`. A container per minute created and removed veth
interfaces in three networks, and headless Chrome on the host dropped page
loads with `net::ERR_NETWORK_CHANGED` (#163). Stopping such a unit terminates
the job inside the container (`pkill` by its command line); a deploy recreates
the container and ends running jobs with it.

Production refresh schedule:

- `hs-data-api-refresh.timer`: full parser run at `07:00 Europe/Warsaw`.
- `hs-data-api-refresh-api.timer`: API-tier parser run at `18:00 Europe/Warsaw`; skips browser-protected sources to reduce proxy traffic.
- `kolodahs-card-renders.timer` (installed by hand, not by `deploy-server.sh`): hourly download of localized card renders, at most 6000 requests per run; runbook in `docs/card-renders.md`.
- `hs-data-api-freshness-check.timer`: audit at `07:45` and `18:45 Europe/Warsaw`.
- `hs-data-api-docker-firecrawl-hsreplay-map.timer`: weekly HSReplay crawl-map/index refresh at `02:35 Europe/Warsaw` on Mondays.
- `hs-data-api-docker-refresh-bg-timewarped.timer`: HSReplay Battlegrounds
  timewarped cards every six hours (`02:55`, `08:55`, `14:55`, `20:55 Europe/Warsaw`);
  one premium JSON read per slice (8 slices), the free endpoint only when a
  slice has no premium snapshot younger than 72 h. First run after deploy:
  `docker compose -f /srv/hs-data-api/docker-compose.yml run --rm api python -m app.cli refresh-bg-timewarped`;
  stop with `systemctl disable --now hs-data-api-docker-refresh-bg-timewarped.timer`.
- `hs-data-api-docker-refresh-bg-hero-stats.timer`: HSReplay Battlegrounds solo
  hero statistics every six hours (`03:25`, `09:25`, `15:25`, `21:25 Europe/Warsaw`);
  one premium JSON read per slice (8 slices), a failed or suspicious slice keeps
  its last good snapshot. First run after deploy:
  `docker compose -f /srv/hs-data-api/docker-compose.yml run --rm api python -m app.cli refresh-bg-hero-stats`;
  stop with `systemctl disable --now hs-data-api-docker-refresh-bg-hero-stats.timer`.
- `hs-data-api-docker-refresh-hsreplay-assemble.timer`: HSReplay Assemble
  statistics every six hours (`00:50`, `06:50`, `12:50`, `18:50 Europe/Warsaw`);
  a format is read (one plain Scrape.do request) when its last good read is older
  than 20 h or failed, at most 6 credits a UTC day. First run after deploy:
  `docker compose -f /srv/hs-data-api/docker-compose.yml run --rm api python -m app.cli refresh-hsreplay-assemble --max-requests 2`;
  stop with `systemctl disable --now hs-data-api-docker-refresh-hsreplay-assemble.timer`.
  Details: `docs/HSREPLAY_ASSEMBLE.md`.
- `hs-data-api-docker-refresh-hsreplay-streamer-decks.timer`: HSReplay streamer
  decks every 15 minutes (`:07`, `:22`, `:37`, `:52 Europe/Warsaw`); one
  `/api/v1/streamer-decks/` JSON read per format (Standard, Wild, Tavern Brawl)
  through the local FlareSolverr only (no proxy, no Scrape.do credits), publishing `/datasets/hsreplay_streamer_decks`
  (Legend top 1000 ranked decks and every Brawl deck of the last 72 h) for the
  Deckview site feed. First run after deploy:
  `docker compose -f /srv/hs-data-api/docker-compose.yml run --rm api python -m app.cli refresh-hsreplay-streamer-decks`;
  stop with `systemctl disable --now hs-data-api-docker-refresh-hsreplay-streamer-decks.timer`.
- `hs-data-api-docker-rebuild-hsreplay-index.timer`: daily derived-index rebuild at
  `19:15 Europe/Warsaw` from current cached datasets, without spending Firecrawl
  credits or waiting for the weekly URL map.
- `hs-data-api-docker-refresh-hsguru-meta-matrix.timer`: HSGuru Standard/Wild
  matrix at `00:00` and `12:00 Europe/Warsaw`; every rank includes rolling,
  active-patch and Violet Hold periods. A newly advertised HSGuru `patch_*`
  becomes active only after the complete matrix passes its publication gate.
- `hs-data-api-docker-firecrawl-streamer.timer`: HSGuru streamer decks every
  hour at `:15`. One or two rows are accepted only as a verified low-activity
  window when every row has deck, streamer and a decodable deckstring. The
  non-persistent recovery timer checks every ten minutes, but starts the same
  shared refresh only after a failed/LKG attempt is at least five minutes old.
- `hs-data-api-docker-refresh-hsguru-archetype-analysis.timer`: daily at
  `03:20 Europe/Warsaw`. An incomplete checkpoint younger than 12 hours is
  resumed at `:45` by a non-persistent recovery timer in batches of at most 20
  targets with a strict four-provider-failure budget per recovery run.
- `hs-data-api-docker-bg-compositions-screenshot.timer`: ledger-tracked
  primary run at `04:10 Europe/Warsaw` (`--schedule-id`). The separate
  `hs-data-api-docker-retry-bg-compositions-screenshot.timer` retries at
  `10:10`, `16:10` and `22:10` without claiming a ledger occurrence. Both skip
  provider calls while the latest validated image is younger than 23 hours, so
  retries run every six hours until a fresh capture succeeds. A capture is published only after
  MIME, image decoder, dimensions, redaction and crop checks; the last valid
  image remains available after a failed or concurrent capture. Failure status
  stores only a bounded error code; provider URLs, cookies and raw errors are
  not written to telemetry.
- The HSGuru matrix carries forward an unavailable slice and an unavailable
  Standard/Wild current catalog only from the last published snapshot for the
  same patch. The refresh remains `partial`, exposes `cached_slices` and
  `cached_current_formats`, and never replaces current-patch data with a
  different patch.
- The HSGuru deck-catalog job always attempts Standard/Wild for both `legend`
  and `all`. Successful catalogs are persisted independently; the job exits
  non-zero with a structured `errors` map when any catalog remains unavailable.
- `hs-data-api-docker-refresh-hsreplay-archetypes.timer`: HSReplay Standard archetype SQLite snapshots at `03:20 Europe/Warsaw` on Mondays and Thursdays.
- `hs-data-api-docker-refresh-bg-hero-details.timer` publishes both the detailed
  hero dataset and the compatible `hsreplay_battlegrounds_heroes` index from
  the same quality-gated HSReplay JSON response. Premium HTML failure therefore
  cannot leave the public hero index stale while fresh detail data is serving.
- `scripts/install-docker-systemd.sh` (вызывается из `deploy-server.sh`):
  устанавливает все `hs-data-api-docker-*` юниты и включает новые таймеры,
  поэтому новый pipeline timer не останется только в репозитории после
  следующего деплоя. Уже установленный и выключенный вручную таймер остаётся
  выключенным.
- Parser-control показывает primary и recovery schedules отдельно: recovery не
  подменяет обычный `nextRunAt`, а публикуется как `nextRecoveryRunAt`.
- `hs-data-api-docker-export-timer-state.timer`: раз в минуту атомарно экспортирует
  фактические `enabled/active/last/next/result` таймеров и их services в общий
  `data/parser-control-systemd.json`. Контейнер принимает snapshot только пока он
  моложе трёх минут; при остановке exporter админка возвращается к номинальному
  расписанию и не выдаёт устаревшее состояние за runtime. Это единственный
  host-side Python-модуль: он использует только стандартную библиотеку, запускается
  непривилегированным пользователем `debian` под Python 3.11+ и имеет отдельный
  CI smoke на 3.11; основной API и parser jobs остаются на Python 3.12 в Docker.
- `hs-data-api-protected-recovery.service`: conditional fallback launched by failed freshness audit; refreshes only stale/cached-after-failure `browser_protected` sources.
- `hs-data-api-refresh-protected.timer`: disabled by default; the morning full run already includes protected sources. Use `systemctl start hs-data-api-refresh-protected.service` only for manual recovery.

После деплоя проверьте новые поля ops:

```bash
source /etc/hs-data-api.env 2>/dev/null || true
curl -s http://127.0.0.1:8000/health | jq .
curl -s -H "X-API-Key: ${HS_API_KEY}" http://127.0.0.1:8000/ops/health | jq '{ok, sources, states, stale_count, cached_count}'
curl -s -H "X-API-Key: ${HS_API_KEY}" http://127.0.0.1:8000/health/premium | jq .
curl -s -H "X-API-Key: ${HS_API_KEY}" http://127.0.0.1:8000/ops/summary | jq '.freshness'
/srv/hs-data-api/venv/bin/python -m app.cli freshness-check --since-hours 48
/srv/hs-data-api/venv/bin/python -m app.cli quality-check
sudo systemctl start hs-data-api-docker-export-timer-state.service
jq '{provider, generatedAt, status, timingAvailable, units: (.units | length)}' \
  /srv/hs-data-api/data/parser-control-systemd.json
```

HSReplay archetype database smoke-test:

```bash
python -m app.cli refresh-hsreplay-archetypes --limit 1
curl -s http://127.0.0.1:8000/api/db/archetypes?limit=3 | jq .
curl -s http://127.0.0.1:8000/api/db/archetypes/856/mulligan?limit=5 | jq .
```

Preflight strict для cron включают постепенно: сначала `HS_REFRESH_PREFLIGHT_STRICT=false`, после 2 успешных `refresh --all` → `true`.

Green deploy для production: публичный `/health.ok=true`, admin `/ops/health.freshness_ok=true`, `/ops/summary.freshness.cached_after_failure_count=0`, `freshness-check` возвращает `0`, `quality-check.ok=true`.

Для нового сервера или сервера с большим количеством соседних сервисов используйте один readiness gate:

```bash
sudo /srv/hs-data-api/scripts/server-readiness.sh --strict
sudo /srv/hs-data-api/scripts/server-readiness.sh --strict --refresh-all  # перед переключением traffic/DNS
```

Скрипт проверяет env, venv, source tier registry, systemd timers, FlareSolverr, proxy, strict preflight, `/health`, `/ops/summary`, freshness и quality. Это основной smoke-test после переноса.

Точечный refresh:

```bash
./venv/bin/python -m app.cli refresh --source hsreplay_cards_legend_included_popularity
```

## Ручной запуск задачи вне расписания

Любую Docker-задачу можно запустить сейчас штатным юнитом:

```bash
sudo systemctl start hs-data-api-docker-refresh-hsreplay-card-periods.service
journalctl -u hs-data-api-docker-refresh-hsreplay-card-periods.service -n 50
```

Юниты с `--schedule-id` сначала ищут в schedule ledger слот, который сейчас
должен выполняться (от времени слота до +2 ч). Вне этого окна слота нет, и
задача идёт как внеплановое обновление: в журнале будет строка
`No due schedule occurrence for <schedule>; running as an unscheduled refresh`,
данные публикуются как обычно, а в метрики выполнения расписания такой запуск
не засчитывается (пропущенный слот так и остаётся пропущенным). Ошибкой
остаются только настоящие расхождения конфигурации: несовпадение набора
источников со слотом (`SourceSetMismatchError`) или неотслеживаемое расписание.

### Остановка задачи и контейнеры старых ревизий

Контейнер Docker-задачи называется как её юнит (`docker ps` покажет
`hs-data-api-docker-refresh-hsguru-deck-catalog`). `systemctl stop` или таймаут
юнита останавливают контейнер (`docker stop --time 20`, затем `docker rm -f`),
а перед стартом удаляется оставшийся контейнер с тем же именем. Раньше
`docker compose run` переживал остановку юнита и продолжал работать на
старом коде.

Деплой не прерывает идущие задачи, но в `--dry-run` и в конце деплоя
перечисляет job-контейнеры не текущей ревизии. Такую задачу можно дождаться
или остановить: `sudo systemctl stop <имя контейнера>.service`.

## Vicious Syndicate после выхода дополнения

Если radar-страницы требуют браузерную сессию, экспортируйте cookies только с
домена `vicioussyndicate.com` в формате Playwright storage state или
Cookie-Editor и импортируйте их:

```bash
cd /srv/hs-data-api
./venv/bin/python -m app.cli vicious-import-storage /secure/path/vicious-cookies.json
./venv/bin/python -m app.cli refresh --source vicious_syndicate_radars
./venv/bin/python -m app.cli refresh --source vicious_syndicate_live_beta
./venv/bin/python -m app.cli quality-check
```

Нормальный результат — `upstream_state=ready`. Live Beta сначала использует
согласованное непустое окно `lastDay`, затем `last3Days`, `lastWeek` или
`last2Weeks`; ladder и matchup всегда относятся к одному фактическому окну.
Если все окна пусты, `upstream_temporarily_empty` оставляет последний валидный
cache и не запускает бессмысленный browser fallback. Для radar
`upstream_publication_pending` означает, что API публикует последний полный
граф с явными номерами radar/report issue и автоматически заменит его после
появления нового. Панель показывает это как ожидание upstream, а не ошибку
парсера; `freshness-check` всё равно остаётся строгим. Пустые/повреждённые графы
не публикуются.

Timer `hs-data-api-docker-refresh-vicious-syndicate.timer` проверяет Vicious
каждые два часа с jitter до 10 минут. Никогда не ослабляйте структурный
quality-gate ради зелёного refresh.

## HSGuru stale/cached-after-failure recovery

Диагностика:

```bash
source /etc/hs-data-api.env
curl -s -H "X-API-Key: ${HS_API_KEY}" "http://127.0.0.1:8000/ops/summary?since_hours=48" | jq '{freshness, cached_after_failure_sources, backend_failures}'
curl -s -H "X-API-Key: ${HS_API_KEY}" "http://127.0.0.1:8000/ops/events?action_group=browser&since_hours=48" | jq '.[-20:]'
/srv/hs-data-api/venv/bin/python -m app.cli freshness-check --since-hours 48 --alert
```

Для HSGuru используется отдельный `HS_HSGURU_FETCH_BACKENDS` (default: `flaresolverr,patchright,scrapling,curl_cffi,cloudscraper`): два proxyless backend идут раньше residential fallback. При Cloudflare/403 browser rotator burn-ит sticky proxy session; timeout и quality failures открывают circuit только для конкретного source, чтобы один плохой endpoint не выключал backend для всей HSGuru пачки.

Recovery:

```bash
cd /srv/hs-data-api
sudo systemctl start hs-data-api-freshness-check.service
./venv/bin/python -m app.cli refresh --source hsguru_meta_wild_top_legend
./venv/bin/python -m app.cli refresh --tier browser_protected
```

Если `cached_after_failure_count` остаётся >0, не включайте protected timer: сначала проверьте proxy egress (`proxy-check`, `proxy-rotation-check`) и последние `browser.backend.fail`/`proxy.session.burn` события. Для разового восстановления используйте `systemctl start hs-data-api-refresh-protected.service`.

## Phoenix для HSGuru и HSReplay

Для Docker-развёртывания сначала запустите транспорт из репозитория `crawler`
по инструкции `docs/phoenix-transport.md`. Смонтируйте каталог сокета в
`./data/phoenix-transport` на стороне API. Доступ к нему нужен процессу API
и всем экземплярам `docker compose run`. Готовность транспорта проверяет
открытие браузера без запроса к источнику. После смены контейнера данные
профиля и счётчики за текущие сутки UTC должны сохраниться.

В compose заданы `HS_PHOENIX_SOCKET` и пустые значения обеих переменных
Scrape.do. Если транспорт недоступен, проверьте сокет и состояние контейнера.
Публичные запросы к этим двум источникам идут через Phoenix без платного
повтора. Подписка HSReplay проверяется существующим клиентом API. Срезы,
которым нужна подписка, не отправляются в публичный транспорт.
При неопределённом состоянии аккаунта проверяйте `skipped_premium`.
Статус `partial` означает неполное покрытие.

Проверяйте `stop_reason`, последнюю успешную дату, дату данных источника и
журнал поставщиков. Отказ сайта `phoenix_access_denied` и последующая
локальная пауза `phoenix_paused` учитываются раздельно. Для ограниченного
запуска используйте `--max-requests` у HSReplay или `--max-pages` у HSGuru.
Число запросов включает проверку подписки, если она нужна для этого задания.
Последняя сохранённая публикация может быть устаревшей даже при HTTP 200.

Для отката версии API подготовьте прежние образ и compose-файл. Перед запуском
проверьте значения настроек оплаты, поскольку старая версия может снова начать
расходовать кредиты. Откат API не требует удаления данных или профиля Phoenix.
