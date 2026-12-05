#!/usr/bin/env bash
set -euo pipefail

# Takes a WAL-consistent snapshot of firestone-bg-matches.sqlite3 via SQLite backup API,
# loads public match facts into ClickHouse, reconciles canonical SHA-256 & per-day totals,
# and atomically advances publication.active_revision in PostgreSQL.

SOURCE_DB="${SOURCE_DB:-/srv/hs-data-api/data/firestone-bg-matches.sqlite3}"
SNAP_DIR="${SNAP_DIR:-/var/lib/hs-api-go/snapshots}"
LOCK_FILE="${LOCK_FILE:-/var/lib/hs-api-go/bg-sync.lock}"
CONTAINER="${CONTAINER:-hs-api-go}"

mkdir -p "$SNAP_DIR"
chmod 0755 "$(dirname "$SNAP_DIR")" "$SNAP_DIR"
exec 9>"$LOCK_FILE"
flock -n 9 || { echo "sync already running"; exit 0; }

if [[ ! -f "$SOURCE_DB" ]]; then
  echo "source sqlite not found: $SOURCE_DB" >&2
  exit 1
fi

TMP_SNAP="${SNAP_DIR}/.firestone-bg-matches.tmp.$$.sqlite3"
FINAL_SNAP="${SNAP_DIR}/firestone-bg-matches.snapshot.sqlite3"
trap 'rm -f "$TMP_SNAP" "${TMP_SNAP}-wal" "${TMP_SNAP}-shm"' EXIT

# WAL-consistent read-only backup without blocking live FastAPI writers.
# Convert the static copy out of WAL mode so read-only container mounts never need -shm.
python3 - "$SOURCE_DB" "$TMP_SNAP" <<'PY'
import sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True, timeout=15)
dst = sqlite3.connect(dst_path)
try:
    with dst:
        src.backup(dst)
    dst.execute("PRAGMA journal_mode=DELETE")
finally:
    dst.close()
    src.close()
PY

rm -f "${TMP_SNAP}-wal" "${TMP_SNAP}-shm"
chmod 0644 "$TMP_SNAP"
mv -f "$TMP_SNAP" "$FINAL_SNAP"

SOURCE_POS="live-$(date -u +%Y%m%dT%H%M%SZ)"
docker exec "$CONTAINER" /app/hs-api bg-matches sync \
  --sqlite /snapshots/firestone-bg-matches.snapshot.sqlite3 \
  --source-position "$SOURCE_POS"
