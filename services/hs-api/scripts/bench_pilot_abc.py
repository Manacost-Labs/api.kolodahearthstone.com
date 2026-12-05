"""End-to-end byte-for-byte parity & A/B/C latency benchmark for the BG matches/groups pilot.

Compares:
  A. Legacy FastAPI + SQLite
  B. Laravel Go (hs-api) + SQLite
  C. Laravel Go (hs-api) + ClickHouse (+ PostgreSQL active_revision)

Verifies byte-for-byte identical HTTP bodies before comparing p50/p95/p99 latencies.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import socket
import sqlite3
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

SCHEMA = """
CREATE TABLE bg_matches (
    review_id TEXT PRIMARY KEY,
    replay_key TEXT NOT NULL,
    hero_card_id TEXT NOT NULL,
    build INTEGER NOT NULL,
    played_at_ms INTEGER NOT NULL,
    duration_seconds INTEGER,
    turns INTEGER,
    rating INTEGER,
    catalogue TEXT NOT NULL,
    post_match TEXT,
    replay_zip BLOB,
    replay_sha256 TEXT,
    replay_xml_bytes INTEGER,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    synced_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE bg_match_facts (
    review_id TEXT PRIMARY KEY,
    played_day TEXT NOT NULL,
    patch TEXT,
    patch_source TEXT,
    final_board TEXT,
    dominant_tribe TEXT,
    used_build_reference INTEGER NOT NULL DEFAULT 1,
    calendar_revision TEXT NOT NULL DEFAULT 'cal-v1',
    archive_revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX bg_match_facts_day ON bg_match_facts(played_day DESC, patch);
CREATE INDEX bg_match_facts_patch ON bg_match_facts(patch, played_day DESC);
"""


def generate_synthetic_archive(db_path: Path, count: int) -> None:
    if db_path.exists():
        db_path.unlink()
    rng = random.Random(20261205)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)

    tribes = ["BEAST", "DRAGON", "DEMON", "MECH", "MURLOC", "PIRATE", "QUILBOAR", "UNDEAD"]
    rare_tribe = "NAGA"
    patches = [("36.4", 251000), ("37.0", 255130), ("37.0.3", 256590), ("37.2", 258741)]
    base_day = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)

    match_rows = []
    fact_rows = []
    for i in range(count):
        review_id = f"{i:08x}-0000-4000-8000-{i:012x}"
        day_offset = i % 158
        day_dt = base_day + timedelta(days=day_offset)
        day_str = day_dt.strftime("%Y-%m-%d")
        patch, build = patches[min(3, day_offset // 40)]

        history_only = (i % 10) == 0
        cat = '{"gameMode":"battlegrounds","historyOnly":true}' if history_only else '{"gameMode":"battlegrounds"}'
        post_match = '{"boardHistory":[{"turn":10}]}' if (i % 7) != 0 else None
        replay_sha = f"{i:064x}" if (i % 3) != 0 else None
        match_rows.append((
            review_id, f"replays/bench/{i}.zip", "BG_HERO_01", build,
            int(day_dt.timestamp() * 1000), cat, post_match, replay_sha, 1,
        ))

        # 2% missing facts rows
        if (i % 50) == 0:
            continue
        dom = rare_tribe if (i % 200) == 1 else tribes[rng.randrange(len(tribes))]
        second = tribes[rng.randrange(len(tribes))]
        counts = {dom: 3}
        if second != dom:
            counts[second] = 1
        final_board = json.dumps({"tribe_counts": counts, "dominant_tribe": dom}, separators=(",", ":"))
        fact_rows.append((review_id, day_str, patch, final_board, dom))

    with conn:
        conn.executemany(
            """INSERT INTO bg_matches
               (review_id, replay_key, hero_card_id, build, played_at_ms, catalogue, post_match, replay_sha256, revision)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            match_rows,
        )
        conn.executemany(
            """INSERT INTO bg_match_facts
               (review_id, played_day, patch, final_board, dominant_tribe)
               VALUES (?, ?, ?, ?, ?)""",
            fact_rows,
        )
    conn.close()


def http_get(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers={"Host": "api.kolodahearthstone.com", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), e.read()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_up(base_url: str, path: str = "/up") -> None:
    deadline = time.monotonic() + 15
    last_err: OSError | None = None
    while time.monotonic() < deadline:
        try:
            code, _, _ = http_get(base_url + path)
            if code == 200:
                return
        except OSError as exc:
            last_err = exc
        time.sleep(0.1)
    raise RuntimeError(f"Server at {base_url}{path} did not become ready: {last_err}")


def measure(fn, runs: int) -> dict[str, float]:
    # Warm up
    for _ in range(3):
        fn()
    samples_ms = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples_ms.append((time.perf_counter() - t0) * 1000.0)
    samples_ms.sort()
    p50 = statistics.median(samples_ms)
    p95 = samples_ms[min(len(samples_ms) - 1, int(len(samples_ms) * 0.95))]
    p99 = samples_ms[min(len(samples_ms) - 1, int(len(samples_ms) * 0.99))]
    return {"p50_ms": round(p50, 2), "p95_ms": round(p95, 2), "p99_ms": round(p99, 2)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--hs-api-bin", required=True)
    parser.add_argument("--clickhouse-addr", required=True)
    parser.add_argument("--postgres-url", required=True)
    parser.add_argument("--rows", type=int, default=50000)
    parser.add_argument("--runs", type=int, default=25)
    args = parser.parse_args()

    work = Path(args.work_dir)
    data_dir = work / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "firestone-bg-matches.sqlite3"

    t0 = time.perf_counter()
    generate_synthetic_archive(db_path, args.rows)
    gen_s = time.perf_counter() - t0

    # Sync synthetic snapshot into ClickHouse + PostgreSQL active_revision
    t_sync = time.perf_counter()
    sync_out = subprocess.check_output(
        [
            args.hs_api_bin, "bg-matches", "sync",
            "--sqlite", str(db_path),
            "--clickhouse-addr", args.clickhouse_addr,
            "--postgres-url", args.postgres_url,
            "--source-position", f"bench-{args.rows}",
        ],
        text=True,
    )
    sync_s = time.perf_counter() - t_sync
    sync_json = json.loads(sync_out)
    assert sync_json["reconcile"]["passed"] is True, sync_json

    port_sqlite = free_port()
    port_ch = free_port()
    url_sqlite = f"http://127.0.0.1:{port_sqlite}"
    url_ch = f"http://127.0.0.1:{port_ch}"

    env_srv = {**os.environ, "HS_FIRESTONE_BG_AUTHORIZED": "true"}
    go_sqlite_proc = subprocess.Popen(
        [args.hs_api_bin, "serve", "--addr", f"127.0.0.1:{port_sqlite}", "--backend", "sqlite", "--sqlite", str(db_path)],
        env=env_srv,
    )
    go_ch_proc = subprocess.Popen(
        [
            args.hs_api_bin, "serve", "--addr", f"127.0.0.1:{port_ch}", "--backend", "clickhouse",
            "--clickhouse-addr", args.clickhouse_addr, "--postgres-url", args.postgres_url,
        ],
        env=env_srv,
    )
    try:
        wait_up(url_sqlite)
        wait_up(url_ch)
        wait_up(url_ch, "/internal/ready/bg-matches")

        os.environ["HS_API_DATA_DIR"] = str(data_dir)
        os.environ["HS_FIRESTONE_BG_AUTHORIZED"] = "true"
        fastapi_client = TestClient(app)

        queries = [
            ("unfiltered", "/v1/battlegrounds/matches/groups"),
            ("single_day", "/v1/battlegrounds/matches/groups?day=2026-12-01"),
            ("patch_period", "/v1/battlegrounds/matches/groups?patch=37.2"),
            ("rare_tribe", "/v1/battlegrounds/matches/groups?tribe=naga"),
        ]

        results = {}
        for label, path in queries:
            # Verify exact byte-for-byte parity across A, B, and C BEFORE timing!
            r_a = fastapi_client.get(path)
            code_b, _, body_b = http_get(url_sqlite + path)
            code_c, _, body_c = http_get(url_ch + path)
            assert r_a.status_code == 200 and code_b == 200 and code_c == 200
            assert r_a.content == body_b, f"A vs B byte mismatch on {label}"
            assert body_b == body_c, f"B vs C byte mismatch on {label}"

            t_a = measure(lambda p=path: fastapi_client.get(p), args.runs)
            t_b = measure(lambda p=path: http_get(url_sqlite + p), args.runs)
            t_c = measure(lambda p=path: http_get(url_ch + p), args.runs)
            results[label] = {
                "response_bytes": len(body_c),
                "group_count": json.loads(body_c)["meta"]["count"],
                "byte_identical_A_B_C": True,
                "A_fastapi_sqlite": t_a,
                "B_go_sqlite": t_b,
                "C_go_clickhouse": t_c,
            }

        summary = {
            "synthetic_rows": args.rows,
            "public_rows_loaded": sync_json["reconcile"]["target_row_count"],
            "reconcile_passed": sync_json["reconcile"]["passed"],
            "snapshot_id": sync_json["snapshot_id"],
            "published_generation": sync_json["published_gen"],
            "generate_seconds": round(gen_s, 2),
            "sync_and_reconcile_seconds": round(sync_s, 2),
            "runs_per_query": args.runs,
            "benchmarks": results,
        }
        print(json.dumps(summary, indent=2))
    finally:
        go_sqlite_proc.terminate()
        go_ch_proc.terminate()
        go_sqlite_proc.wait(timeout=5)
        go_ch_proc.wait(timeout=5)


if __name__ == "__main__":
    main()
