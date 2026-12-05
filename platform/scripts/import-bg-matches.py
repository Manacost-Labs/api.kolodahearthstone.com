#!/usr/bin/env python3
"""Mirror new or completed Firestone match records from the parser archive to PostgreSQL."""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from typing import Callable

PLATFORM = Path(__file__).resolve().parents[1]
SQLITE_PATH = Path(
    os.environ.get("HS_DATA_BG_MATCH_SQLITE", "/srv/hs-data-api/data/firestone-bg-matches.sqlite3")
)
BATCH_SIZE = 16
_FIELDS = (
    "review_id, hero_card_id, build, played_at_ms, duration_seconds, turns, rating, "
    "catalogue, post_match, replay_archive, replay_sha256, replay_xml_bytes, revision, updated_at, "
    "played_day, patch, patch_source, final_board, dominant_tribe"
)
_SQL_HEAD = f"""BEGIN;
CREATE TEMP TABLE bg_matches_import (LIKE raw.battlegrounds_matches INCLUDING DEFAULTS) ON COMMIT DROP;
COPY bg_matches_import ({_FIELDS}) FROM STDIN WITH (FORMAT CSV);
"""
_SQL_TAIL = f"""
INSERT INTO raw.battlegrounds_matches AS target ({_FIELDS})
SELECT {_FIELDS} FROM bg_matches_import
ON CONFLICT (review_id) DO UPDATE SET
    post_match = COALESCE(target.post_match, excluded.post_match),
    replay_archive = COALESCE(target.replay_archive, excluded.replay_archive),
    replay_sha256 = COALESCE(target.replay_sha256, excluded.replay_sha256),
    replay_xml_bytes = COALESCE(target.replay_xml_bytes, excluded.replay_xml_bytes),
    revision = excluded.revision,
    updated_at = GREATEST(target.updated_at, excluded.updated_at),
    played_day = COALESCE(excluded.played_day, target.played_day),
    patch = COALESCE(excluded.patch, target.patch),
    patch_source = COALESCE(excluded.patch_source, target.patch_source),
    final_board = COALESCE(excluded.final_board, target.final_board),
    dominant_tribe = CASE WHEN excluded.final_board IS NOT NULL
                         THEN excluded.dominant_tribe ELSE target.dominant_tribe END
WHERE target.revision < excluded.revision;
COMMIT;
"""


def _copy_rows(rows: list[sqlite3.Row]) -> str:
    csv_body = io.StringIO()
    writer = csv.writer(csv_body, lineterminator="\n")
    for row in rows:
        record = list(row)
        archive = record[9]
        if archive is not None:
            record[9] = "\\x" + archive.hex()
        writer.writerow(record)
    return _SQL_HEAD + csv_body.getvalue() + "\\.\n" + _SQL_TAIL


def _send_to_postgres(script: str) -> None:
    compose_dir = PLATFORM / "postgres"
    tag = os.environ.get("HS_DATA_SYNC_APPLICATION_NAME") or "hsdp-battlegrounds-match-import"
    subprocess.run(
        [
            "/usr/bin/sudo", "-n", "docker", "compose", "--project-directory", str(compose_dir),
            "-f", str(compose_dir / "docker-compose.yml"), "exec", "-T",
            "-e", f"PGAPPNAME={tag}", "postgres", "sh", "-eu", "-c",
            'psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d hs_data',
        ],
        input=script, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True,
    )


def sync_matches(path: Path, send: Callable[[str], None]) -> int:
    if not path.is_file():
        return 0
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=15)
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'bg_match_facts'"
        ).fetchone()
        if table is None:
            return 0
        imported = 0
        while rows := conn.execute(
            """SELECT m.review_id, m.hero_card_id, m.build, m.played_at_ms, m.duration_seconds, m.turns,
            m.rating, m.catalogue, m.post_match, m.replay_zip, m.replay_sha256, m.replay_xml_bytes, m.revision,
            strftime('%Y-%m-%dT%H:%M:%SZ', m.updated_at, 'unixepoch'),
            f.played_day, f.patch, f.patch_source, f.final_board, f.dominant_tribe
            FROM bg_matches m LEFT JOIN bg_match_facts f USING(review_id)
            WHERE m.synced_revision < m.revision AND json_extract(m.catalogue, '$.historyOnly') IS NOT 1
            ORDER BY m.played_at_ms DESC, m.review_id LIMIT ?""",
            (BATCH_SIZE,),
        ).fetchall():
            send(_copy_rows(rows))
            with conn:
                conn.executemany(
                    """UPDATE bg_matches SET synced_revision = MAX(synced_revision, ?)
                    WHERE review_id = ? AND revision >= ?""",
                    [(row[12], row[0], row[12]) for row in rows],
                )
            imported += len(rows)
        return imported
    finally:
        conn.close()


def main() -> int:
    try:
        count = sync_matches(SQLITE_PATH, _send_to_postgres)
    except (sqlite3.Error, subprocess.SubprocessError) as exc:
        print(json.dumps({"firestone_bg_match_import_failed": type(exc).__name__}))
        return 1
    print(json.dumps({"firestone_bg_matches_imported": count}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
