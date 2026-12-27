# Operations runbook

## On-call questions

1. Is the custom admin panel responding?
   Run `scripts/verify-platform.sh`, then inspect the Nginx and PHP-FPM logs.
2. Is a data source stale or failing?
   Read `hub.integration_status` and the latest rows in `platform.sync_runs`.
3. Did the scheduled parser import finish?
   Run `systemctl status hs-data-platform-import.service` and inspect its JSON
   events in `/var/log/hs-data-platform/jobs.jsonl`.
4. Is there a usable recent backup?
   Run `systemctl status hs-data-platform-backup.service` and list the
   root-restricted `backups/` directory.

## Routine checks

```bash
/srv/hs-data-platform/scripts/verify-platform.sh
/srv/hs-data-platform/scripts/verify-data.php
/srv/hs-data-platform/tests/statistics-normalizer.test.php
/srv/hs-data-platform/tests/admin-ui-contract.sh
systemctl list-timers 'hs-data-platform-*'
sudo tail -n 50 /var/log/hs-data-platform/jobs.jsonl
sudo docker compose --project-directory /srv/hs-data-platform/postgres \
  -f /srv/hs-data-platform/postgres/docker-compose.yml ps
```

The parser JSON/statistics/media import and the atomic shadow synchronization
are scheduled every 15 minutes. Both scheduled services use one shared lock in
the root-owned `0700` directory `/run/hs-data-platform-sync`, including all three import steps. A job
waits up to 15 minutes for the lock and fails visibly if it cannot acquire it.
The original execution budgets remain 20 minutes for import and 30 minutes for
shadow; service timeouts also allow for lock waiting and termination cleanup.
Each scheduled run tags all writer connections, including pgloader, with a
unique `hsdp-sync-UUID` application name. On timeout or TERM, the supervisor
stops its host process group, terminates only that run's database sessions,
and checks that they have finished before releasing the lock. Under the lock,
the next run also cleans up scheduled sessions left by a hard kill. If database
cleanup cannot be verified, no new producer starts. Manual and unrelated
database sessions are not selected. Services use `KillMode=mixed` and allow
90 seconds for shutdown cleanup; a subsequent start recovers after SIGKILL.
The supervisor persists `host-state.json` before launching each producer. If a
host process cannot be stopped, later jobs remain blocked while that group is
present. An interrupted launch with no confirmed process identity also remains
blocked for inspection. Recovery never kills a process merely by a saved PID;
absence is required, and possible process-group id reuse fails conservatively.
For a safe manual refresh, use `sudo scripts/run-scheduled-sync import` or
`sudo scripts/run-scheduled-sync shadow`. Calling the underlying scripts
directly bypasses the shared scheduling lock. PostgreSQL is backed up daily;
validated backups are kept for 14 days. Direct MariaDB/SQLite bootstrap into
the target schemas remains manual; the scheduled shadow job instead loads
staging schemas and merges them transactionally, followed by `verify-data.php`.
Before staging, the scheduler records the highest committed catalogue version ID.
For `catalog_card_versions`, verification compares every ID and snapshot hash in
order. It accepts a gap in row counts only if all rows through the initial ID
are present, every mirrored row matches the source, and the only missing rows
are at the new end of the source. It reports the number of such rows as a
warning. Missing earlier observations, unexpected keys, changed hashes and
truncation still fail verification. Standalone verification requires parity
across the entire table.

The catalogue merge first removes rows whose primary key left the source, then
upserts, so a card that got its permanent id can take over the unique `dbf` of
its provisional `blizzard:<dbf>` row. Append-only history tables skip the
removal. One case still stops the merge: two cards that both stay in the source
exchange a unique value, for example `dbf`. The run fails with `duplicate key
value`, changes nothing, and repeats until the target rows are corrected.

The catalogue load limits pgloader to `prefetch rows = 1000`. Its default queue
of 100000 rows held whole tables in memory: peak use was about 3.7 GB of the 4 GB
Lisp heap and loads failed with `Heap exhausted during garbage collection`; with
the limit it is about 1.2 GB.

## Incremental SQLite shadow transfer

Scheduled shadow synchronization uses `bootstrap-shadow.php catalog-stage`
for MariaDB and `stage-analytics.py` for 45 public SQLite analytics tables.
`radar-shadow.py` adds three deck radar tables to that transaction. Scheduled
verification reads the lists from both writers and checks all 48 tables.
The SQLite reader opens `/srv/hs-data-api/data/hs_parses.db` in read-only mode
and holds one read transaction while hashing and copying. It creates no complete
SQLite backup, runs no SQLite VACUUM, and does not use pgloader for analytics.
The original manual `catalog`, `analytics`, `all` and `stage` bootstrap modes
remain available and retain their existing full-bootstrap behavior.
After manual bootstrap, apply outstanding migrations and run the incremental
sync to populate projected matchup rows and radar history.

Migration 027 mirrors HSGuru matchup payloads and numeric run results.
The source is `hs_parses.db`. The top-level dataset contains the lightweight
slice index. Internal URLs, job diagnostics, retry details and arbitrary new
columns never enter the two matchup projections. Each changed matrix must
pass the source digest, shape and count checks. A failed attempt can coexist
with a usable older payload. Use `last_success_at` for age, `last_attempt_at`
for monitoring and `active = 1` for the current plan. A completely empty source
cannot silently erase a populated matchup mirror.

Every source row is still read to detect corrections anywhere in history,
including corrections with unchanged IDs, timestamps or row counts. Rows are
fingerprinted in fixed ranges of the first integer primary-key column, 8192
key values per range. Large HSGuru matchup matrices use one ID per range to
limit the cost of a single failure update. Composite keys retain their full
identity. String-key
tables use a whole-table fingerprint. The second read copies only changed
ranges in the same SQLite snapshot. This reduces transfer and staging writes;
it does not remove the full source comparison read. Copy conversion preserves
the destination real-number precision, NULL/empty strings and JSON numeric
precision. Explicit public-table allowlisting excludes authentication tables.

`analytics_stage` contains the changed public rows. `analytics_sync_stage`
contains the complete manifest, changed ranges and expected checkpoint
generation. Both use UNLOGGED tables because they are disposable; the merge
checks the whitelist, table shape, generation and row counts before writing
canonical data. Missing/truncated stages after a crash fail instead of being
interpreted as deletions. The existing catalogue merge and the analytics merge
still commit together. `platform.analytics_shadow_state` and
`platform.analytics_shadow_chunks` advance inside that same transaction.
A failed stage or merge does not advance the checkpoints.

The merge updates only different canonical rows. Authoritative tables reconcile
missing keys within changed or removed ranges (matched by range number, so the
check stays fast after a long outage); the ten existing history tables
retain rows no longer present in SQLite. Identical history row counts no longer
hide source corrections. Existing `verify-data.php` count/lag checks remain
in place; they can still report a target-ahead history mismatch after a source
history deletion, as before. Investigate that condition without deleting history.

The first run copies all public source rows to establish checkpoints. A missing
or inconsistent manifest, source-file replacement, schema change, target-table
replacement/truncation, or unexpected target row count forces a full table
reconciliation. Checkpoints assume canonical shadow tables have no other writers;
normal API consumers only read them. An administrative target edit that keeps
the row count and storage identity unchanged requires an explicit full refresh:

```bash
sudo env HS_DATA_ANALYTICS_FULL=1 /srv/hs-data-platform/scripts/run-scheduled-sync shadow
```

This flag applies only to that supervised run, including lock and timeout cleanup.
Do not invoke the staging helper alone against production. Avoid direct target edits;
make ordinary corrections in the SQLite source. A full PostgreSQL restore
normally restores canonical rows and their checkpoint tables together. For a
partial table restore, request a full refresh. The shared supervisor and its
connection tags/timeout cleanup are unchanged.

Logs add `analytics_stage_completed` and `analytics_delta_completed` events
with source rows read, rows staged, changed ranges and actual canonical writes
and deletes. Distinguish the initial full synchronization from steady-state
runs when comparing resource use. The MariaDB catalogue still uses pgloader;
optimizing that smaller workload is a separate task.

## Imports that avoid unchanged content writes

The raw importer compares `fetched_at`, `state` and the actual JSONB payload
for an existing `(source_id, dataset_version)`. A corrected payload is imported
even if its version is unchanged; JSON object key order alone is not a change.
For timestamped, unchanged datasets, `imported_at` remains the last content
write or version re-selection time. `parser-json.last_synced_at` and a successful
`platform.sync_runs` record still advance on every check. Sources without
`fetched_at` retain the previous `imported_at` freshness behavior. Re-selecting
an older stored version with a tied source timestamp still promotes it for
consumers that order by `fetched_at, imported_at`; other versions remain stored.

The statistics importer retains snapshot IDs and refreshes their timestamps,
source URL, patch and metadata. Normalized rows use the existing
`(snapshot_id, entity_key)` primary key: only new or changed rows are written,
and only missing entities within the imported snapshots are removed. Historical
and skipped-source snapshots are untouched. Comparison includes all projected
fields and JSONB metrics, using the destination numeric precision. Duplicate
entity keys choose the first occurrence in COPY order. The entire import remains
one transaction under the existing shared supervisor lock and connection tag.

Successful JSON events and `platform.sync_runs` now report actual
`rows_written` (inserted or updated), `rows_unchanged`, and, for statistics,
`rows_deleted` and `rows_deduplicated`. Snapshot freshness writes are deliberately
separate from normalized-row counts. There is no schema migration or new cache
to invalidate; reverting the two importer scripts restores full-write behavior.

`tests/incremental-import.test.py --container hs-incremental-fixture-20260906`
is a destructive fixture-only integration test: it requires the exact disposable
container name and label, disabled network, tmpfs PGDATA, memory limit, and no
volumes or published ports. It rejects ordinary/production containers. It tests
real importer SQL, rollback, correction without a version change, history and
deletion boundaries, numeric precision, and complete PHP imports with private
test adapters for the database and external source boundaries.

## Statistics retention

`analytics.game_stat_rows` keeps every snapshot for 14 full UTC days and the
last snapshot of each day after that ([ADR-004](decisions/004-statistics-retention.md)).
The last step of every import, `statistics-retention.py thin`, deletes at most
5000 expired snapshots and logs `statistics_thin_completed` with
`snapshots_deleted`, `rows_deleted` and `snapshots_left`. Normally there is work
once a day, after midnight UTC; a growing `snapshots_left` means the step fails.

See what would be removed without removing it:

```sql
SELECT count(*) FROM analytics.expired_game_stat_snapshots();
```

Deleted rows free space for new rows, not for the disk. To shrink the file,
rewrite the table. Make sure the last backup is recent and archived to S3, and
do not overlap the 03:20 UTC backup. The script refuses to start without disk
space for the kept rows. Both timers stop, because a job that waits for the
shared lock longer than 15 minutes fails and raises an alert:

```bash
sudo systemctl stop hs-data-platform-import.timer hs-data-platform-shadow-sync.timer
sudo /srv/hs-data-platform/scripts/run-scheduled-sync compact
# check statistics in the API, then:
sudo /srv/hs-data-platform/scripts/statistics-retention.py drop-old
sudo systemctl start hs-data-platform-import.timer hs-data-platform-shadow-sync.timer
```

`compact` is one transaction: a failure leaves the original table in place.
API reads continue; they wait only during the final renames. The replaced table
stays as `analytics.game_stat_rows_before_compact`, readable only by its owner,
and the disk space returns when `drop-old` removes it. Until then, and before
the import timer starts again, this restores every removed row:

```sql
INSERT INTO analytics.game_stat_rows
SELECT * FROM analytics.game_stat_rows_before_compact ON CONFLICT DO NOTHING;
```

The next import would thin them again. To keep them, first switch thinning off
with `sudo systemctl edit hs-data-platform-import.service`, then start the timers:

```ini
[Service]
Environment=HS_DATA_THIN_BATCH=0
```

After `drop-old`, removed snapshots come from a backup or from `raw.datasets`.

## Catch up after a long shadow outage

A scheduled shadow run must finish its merge in 15 minutes. After an outage of
several weeks that is not enough: the merge times out, rolls back and repeats
forever. In December 2026 a backlog of 13 million rows took about 20 minutes to
merge, most of it in the indexes of `analytics.card_popularity_history`.
Run the same synchronization once with a 2 hour merge limit and a 3 hour budget:

- Start it only after the 03:20 UTC backup has finished, and early enough to end
  before the next one. A `pg_dump` that starts during the merge makes it fail
  with a deadlock and roll back.
- Do not deploy until it ends: it reads the scripts while it runs, and a
  migration on the same tables would wait for the merge and block API reads.
- Stop the services as well as the timers. A running job keeps the shared lock,
  and `catch-up` gives up after 15 minutes with exit code 75.

```bash
sudo systemctl stop hs-data-platform-import.timer hs-data-platform-shadow-sync.timer
sudo systemctl stop hs-data-platform-import.service hs-data-platform-shadow-sync.service
# a separate unit survives a dropped SSH session
sudo systemd-run --unit=hs-data-platform-catch-up --wait \
  -p KillMode=mixed -p TimeoutStopSec=90s \
  -p StandardOutput=append:/var/log/hs-data-platform/shadow-sync.log \
  -p StandardError=append:/var/log/hs-data-platform/shadow-sync.log \
  /srv/hs-data-platform/scripts/run-scheduled-sync catch-up
# check the result below, then:
sudo systemctl start hs-data-platform-import.timer hs-data-platform-shadow-sync.timer
```

The merge is one transaction, and the API reads the old rows until it commits.
In the log, `analytics_delta_completed` means it committed, and
`Atomic shadow synchronization completed.` means the final verification passed
too. With the first line but not the second, the data is in place and only a
count differed, usually because a parser wrote during the merge; the next
scheduled run settles it. Without the first line nothing changed.

## Shared sync lock and media offload

`/run/hs-data-platform-sync/sync.lock` serialises `run-scheduled-sync`
(import, shadow), the panel catalogue publishers, `kolodahs-card-history-media`
and the exchange step of `api-uploads-offload`. Keep every holder short:

- `index-media-assets.php` never enters `uploads/.s3-storage` and reuses the
  indexed size/mtime of offloaded links; only unseen links are stat()ed
  (at most 2000 per run).
- Two small catalogue backup tables have no primary key. Shadow synchronization
  replaces their rows using transactional delete and insert so duplicate rows
  retain their multiplicity. Requesting an exclusive table lock here can fail
  during the daily backup and roll back every analytics change in the batch.
  Check the last successful shadow sync before comparing REST and GraphQL.
- The PostgreSQL 17 media indexer merges the completed scan by `relative_path`
  inside one transaction. It retains metadata for known offloaded links and
  leaves unchanged rows untouched. `indexed_at` records when this version of
  a row entered the index. Use `measured_at` in the summary below to check
  when the whole directory was last counted.
- An empty or entirely unresolved scan cannot replace a non-empty index.
  A duplicate path or an incomplete size and mtime pair also aborts the
  transaction. Check the uploads mount and the import log before retrying.
  The scheduler serializes writers, and the merge can run while `pg_dump`
  reads the old snapshot. A conflicting lock gets a 5 s timeout.
  Run `python3 platform/tests/media-merge.test.py` from the repository root
  to reproduce the backup overlap with disposable data and no network.
- After indexing, `index-media-assets.php` runs one `GROUP BY asset_group` over
  `platform.media_assets` (5 s statement timeout) and atomically writes
  `/srv/api-kolodahearthstone/panel-data/var/media-usage.json`
  (`{measured_at, total_bytes, groups: [{asset_group, files, bytes}]}`, mode
  0644 for php-fpm). A failure is logged to stderr and never fails the sync.
  The panel reads this file for «Картинки и арты»; deleting it only turns the
  KPI into «нет замера».
- `api-uploads-offload` copies and verifies without the lock and waits up to
  600 s for it only to swap files for links. A busy lock ends the run with
  `deferred_exchange`; local files stay untouched.
- `kolodahs-card-history-media` exits 75 (`SuccessExitStatus`) when the lock
  stays busy for 900 s; the timer retries a minute later.

`platform/scripts/api-uploads-offload` is installed outside this tree:

```bash
sudo install -o root -g root -m 0755 platform/scripts/api-uploads-offload /usr/local/sbin/api-uploads-offload
```

## Custom panel

- Document root: `/srv/api-kolodahearthstone/panel/current`
- Persistent media and state: `/srv/api-kolodahearthstone/panel-data`
- Main catalogue: `index.php`
- Statistics gateway: `analytics.php` and `lib/analytics.php`
- Browser statistics client: `assets/analytics.js`
- Public API: `api/index.php`

The panel exposes real meta, the HSGuru archetype list, Arena card slices,
Standard/Wild card slices and Battlegrounds hero rating brackets. PostgreSQL
stores the same source snapshots in `analytics.game_stat_snapshots` and their
normalized rows in `analytics.game_stat_rows`; consumers should prefer the
stable `hub.game_stat_latest` view.

The `/data` and `/data/` legacy bookmarks redirect to `/`. Stale `/_nuxt/`
requests return `410 Gone` and must not be proxied to another application.

## Restore outline

1. Stop services that write to PostgreSQL, leaving the current dump available.
2. Create a separate empty restore database; do not overwrite `hs_data` first.
3. Restore the selected `hs_data.dump` with `pg_restore`.
4. Run both verification scripts against the restored state.
5. Switch consumers only after count and API checks pass.

## Rollback

The legacy MariaDB, SQLite, PHP panel and FastAPI service remain the production
read/write path during shadow migration. PostgreSQL can be stopped without
changing those source stores, although the parser shadow import will pause.

Do not put passwords, tokens, data payloads or authentication headers in logs.
Platform job logs use stable JSON event names and a per-run identifier. Log
rotation keeps eight compressed weekly files.
