# Stage 0 — Baseline Inventory & Pilot Readiness

Recorded: 2026-12-05 (base commit `d6cd9fa75514192f2f572361484b38ef933dd44c`, branch `main`).
Canonical migration plan: [LARAVEL_GO_CLICKHOUSE_MIGRATION.md](../../../docs/LARAVEL_GO_CLICKHOUSE_MIGRATION.md).

## 1. System Inventory Snapshot

| Domain | Artifact / Source | Baseline Count / Size | Migration Stage |
| --- | --- | --- | --- |
| Statistics API (FastAPI) | `app/routers/*.py` (22 modules) | 147 OpenAPI paths, 149 OpenAPI ops (150 incl. hidden) | Stages 2, 3, 6 |
| Configured Data Sources | `app/sources.py` (`SOURCES`) | 216 sources | Stages 3, 5 |
| Platform SQL Migrations | `platform/sql/001..024_*.sql` | 24 PostgreSQL migrations | Stages 1, 3, 4 |
| Card Catalog (MySQL) | `panel/sql/schema.mysql.sql` | 35 tables: 27 InnoDB, 8 MyISAM (`cards`, `cards_de`, `cards_es`, `cards_fr`, `cards_pt`, `cards_ru`, `corecard`, `migration`) | Stage 4 |
| Background Schedules | `systemd/*.service`, `systemd/*.timer` | 56 services, 52 timers | Stage 5 |
| Local SQLite Stores | `data/*.sqlite3`, `data/*.db` | `hs_parses.db` (6996.8 MiB), `firestone-bg-matches.sqlite3` (1046.5 MiB), `blizzard_leaderboards.db` (440.7 MiB), `balance-radar.sqlite3` (31.8 MiB) | Stages 2–5 |

## 2. Pilot Route Family (`GET /v1/battlegrounds/matches/groups`)

- **Current owner:** FastAPI [app/routers/bg.py](../../../app/routers/bg.py) → [app/firestone_bg_match_store.py](../../../app/firestone_bg_match_store.py) (`bg_matches` LEFT JOIN `bg_match_facts`).
- **Source gate:** `firestone_bg_perfect_games` (`HS_FIRESTONE_BG_AUTHORIZED` / operational toggle); returns `404` when disabled.
- **Query contract:**
  - `day`: optional ISO `YYYY-MM-DD` (`422` on invalid date)
  - `patch`: optional string length `1..30` (`422` on empty or `>30`)
  - `tribe`: optional regex `^[A-Za-z_]{1,30}$`, normalized to uppercase (`422` otherwise)
  - `HEAD`: returns `405 Method Not Allowed`, `Allow: GET`, empty body (no DB access)
- **Response contract:**
  - `{"data":[{"played_day":...,"patch":...,"build":...,"dominant_tribe":...,"total":...,"complete":...}],"meta":{"count":N,"timezone":"Europe/Warsaw"}}`
  - Empty result always serializes `"data":[]` (never `null`).
- **Known FastAPI caching defect (Section 4):** `PublicCacheMiddleware` keys this route on the max published dataset timestamp instead of the match archive revision, allowing a stale `304` after a late ZIP completes a match. Target Go service ties `ETag` to the active snapshot/response bytes and handles publish, rollback, and disabled-source `404` without false `304`.
- **Rollback strategy:** Nginx route revert to FastAPI bypasses shared cache, strips `If-None-Match` upstream, removes `ETag`, and sets `Cache-Control: no-store` while FastAPI still has the legacy cache key.

## 3. Verification Baseline & Known Environment Blockers

- **Focused BG tests:** `pytest tests/test_firestone_bg_matches.py tests/test_firestone_bg_match_facts.py` — 22 passed.
- **Pilot contract tests:** `tests/test_bg_matches_groups_pilot_contract.py` — validates all 5 Section 4 scenarios, edge cases, `HEAD` `405`, validation `422`, and exports golden fixtures for Go byte-for-byte parity tests.
- **Go toolchain:** Go `1.27.1` (`go.laravel.com v0.2.0`, `clickhouse-go/v2 v2.52.0`, `pgx/v5`, `modernc.org/sqlite`).
- **Full `make check` blockers (from Section 9):**
  1. `.venv` lacks `hypothesis` (dev dependency in `requirements-dev.txt`).
  2. Three root-owned `0600` test files (`tests/test_parsesunix_policy.py`, `tests/test_provider_source_fallbacks.py`, `tests/test_proxy_iproyal.py`) are unreadable by the non-root runtime user.
  These must be resolved in CI / standard test environment before production cutover.
