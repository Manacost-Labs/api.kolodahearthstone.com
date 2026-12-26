#!/usr/bin/env bash
set -euo pipefail

# The existing Go sync command loads, reconciles and publishes this import
# projection. It opens the SQLite path multiple times, even after docker exits.
SOURCE_DB="${SOURCE_DB:-/srv/hs-data-api/data/firestone-bg-matches.sqlite3}"
SNAP_DIR="${SNAP_DIR:-/var/lib/hs-api-go/snapshots}"
LOCK_FILE="${LOCK_FILE:-/var/lib/hs-api-go/bg-sync.lock}"
CONTAINER="${CONTAINER:-hs-api-go}"
FINAL_SNAP="$SNAP_DIR/firestone-bg-matches.facts.sqlite3"
deadline=$(( $(date +%s) + 165 ))

fail() { echo "bg-sync: $1" >&2; exit 1; }

lock_or_skip() {
  flock -n -E 42 "$1" || {
    local status=$?
    [[ $status == 42 ]] || exit "$status"
    echo "bg-sync: sync already running"
    exit 0
  }
}

check_sidecars() {
  local suffix
  for suffix in -wal -shm -journal; do
    [[ ! -e "$1$suffix" && ! -L "$1$suffix" ]] || fail "unexpected SQLite sidecar"
  done
}

[[ -f "$SOURCE_DB" && -s "$SOURCE_DB" ]] || fail "missing or empty source"
[[ ! -L "$LOCK_FILE" && ( ! -e "$LOCK_FILE" || -f "$LOCK_FILE" ) &&
    ! "$LOCK_FILE" -ef "$SOURCE_DB" && ! "$LOCK_FILE" -ef "$FINAL_SNAP" &&
    "$LOCK_FILE" != "$FINAL_SNAP" ]] || fail "unsafe lock file"
(umask 022; mkdir -p -- "$SNAP_DIR")
exec 9>>"$LOCK_FILE"
lock_or_skip 9
[[ ! -L "$FINAL_SNAP" && ! "$SOURCE_DB" -ef "$FINAL_SNAP" ]] || fail "unsafe destination"
check_sidecars "$FINAL_SNAP"

# A detached importer retains this inode lock on the read-only bind mount.
previous=
if [[ -e "$FINAL_SNAP" ]]; then
  [[ -f "$FINAL_SNAP" ]] || fail "invalid destination"
  exec 8<"$FINAL_SNAP"
  lock_or_skip 8
  previous=/proc/self/fd/8
fi

TMP_SNAP="$(mktemp -- "$SNAP_DIR/.bg-facts.XXXXXXXXXXXX")"
trap 'rm -f -- "$TMP_SNAP" "$TMP_SNAP.next" "$TMP_SNAP-wal" "$TMP_SNAP-shm" "$TMP_SNAP-journal"' EXIT

# Bound the source read, leaving time for import within TimeoutStartSec=180.
timeout -k 5 120 python3 - "$SOURCE_DB" "$TMP_SNAP" <<'PY'
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

source, target = map(Path, sys.argv[1:])
original = source.stat()
candidate = target.stat()
uri = target.resolve(strict=True).as_uri()
with closing(sqlite3.connect(uri + "?mode=rw", uri=True, timeout=15)) as db:
    db.execute("ATTACH DATABASE ? AS live", (source.resolve(strict=True).as_uri() + "?mode=ro",))
    db.execute("BEGIN")
    tables = dict(db.execute("""
        SELECT name, type FROM live.sqlite_master
        WHERE name IN ('bg_matches', 'bg_match_facts')
    """))
    if db.execute("PRAGMA live.journal_mode").fetchone() != ("wal",):
        raise SystemExit("bg-sync: WAL source required")
    if tables.get("bg_matches") != "table" or tables.get("bg_match_facts", "table") != "table":
        raise SystemExit("bg-sync: unexpected source schema")

    # Keep every revision, including historyOnly rows. Both Go readers use
    # only IS NOT NULL for post_match and replay_sha256, even for empty strings.
    db.execute("""
        CREATE TABLE bg_matches (
            review_id TEXT PRIMARY KEY, build INTEGER NOT NULL, catalogue TEXT NOT NULL,
            revision INTEGER NOT NULL, post_match INTEGER, replay_sha256 INTEGER
        ) WITHOUT ROWID
    """)
    matches = db.execute("""
        INSERT INTO main.bg_matches
        SELECT review_id, build, catalogue, revision,
               CASE WHEN post_match IS NOT NULL THEN 1 END,
               CASE WHEN replay_sha256 IS NOT NULL THEN 1 END
        FROM live.bg_matches NOT INDEXED
    """).rowcount
    facts = None
    if "bg_match_facts" in tables:
        db.execute("""
            CREATE TABLE bg_match_facts (
                review_id TEXT PRIMARY KEY, played_day TEXT NOT NULL, patch TEXT,
                dominant_tribe TEXT, final_board TEXT
            ) WITHOUT ROWID
        """)
        facts = db.execute("""
            INSERT INTO main.bg_match_facts
            SELECT review_id, played_day, patch, dominant_tribe, final_board
            FROM live.bg_match_facts NOT INDEXED
        """).rowcount
    db.commit()

# Reopen only the closed projection. Never rescan the heavy source to verify it.
with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
    if (db.execute("PRAGMA journal_mode").fetchone() != ("delete",)
            or db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",)
            or db.execute("SELECT count(*) FROM bg_matches").fetchone() != (matches,)
            or (facts is not None and
                db.execute("SELECT count(*) FROM bg_match_facts").fetchone() != (facts,))):
        raise SystemExit("bg-sync: invalid projection")
if not os.path.samestat(original, source.stat()) or not os.path.samestat(candidate, target.stat()):
    raise SystemExit("bg-sync: source or candidate replaced")
PY

check_sidecars "$TMP_SNAP"
check_sidecars "$FINAL_SNAP"
[[ -s "$TMP_SNAP" && ! -L "$TMP_SNAP" ]] || fail "missing projection"
[[ ! -L "$FINAL_SNAP" && ( -n "$previous" && "$previous" -ef "$FINAL_SNAP" ||
    -z "$previous" && ! -e "$FINAL_SNAP" ) ]] || fail "destination changed"

# Leave a unique hard link as proof of this invocation until the client exits.
# Only the stable name is passed to Go. Never unlink it, including on failure.
chmod 0444 "$TMP_SNAP"
ln -T -- "$TMP_SNAP" "$TMP_SNAP.next"
mv -fT -- "$TMP_SNAP.next" "$FINAL_SNAP"

SOURCE_POS="live-$(date -u +%Y%m%dT%H%M%SZ)"
# Bound a stalled Docker client too. Give the in-container watchdog time
# to kill an unresponsive importer before disconnecting the client.
client_timeout=$(( deadline + 8 - $(date +%s) ))
(( client_timeout > 8 && client_timeout <= 173 )) || fail "import deadline expired"
# Expand the positional parameters in the container shell.
# shellcheck disable=SC2016
timeout -k 3 "$client_timeout" docker exec "$CONTAINER" /bin/sh -ec '
  test -f "$1"
  test -s "$1"
  exec 8<"$1"
  /bin/busybox flock -n 8
  inode=$(/bin/busybox stat -Lc "%d:%i" /proc/self/fd/8)
  test "$inode" = "$(/bin/busybox stat -Lc "%d:%i" "$1")"
  test "$inode" = "$(/bin/busybox stat -Lc "%d:%i" "$2")"
  remaining=$(( $3 - $(/bin/busybox date +%s) ))
  test "$remaining" -gt 0
  test "$remaining" -le 165
  exec /bin/busybox timeout -k 5 "$remaining" /app/hs-api bg-matches sync \
    --sqlite "$1" --source-position "$4"
' bg-sync "/snapshots/${FINAL_SNAP##*/}" "/snapshots/${TMP_SNAP##*/}" "$deadline" "$SOURCE_POS"
