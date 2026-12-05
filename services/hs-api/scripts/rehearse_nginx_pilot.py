"""Live Nginx 1.30.6 canary & safe-rollback rehearsal for GET /v1/battlegrounds/matches/groups.

Starts real isolated processes on ephemeral loopback ports (no root, no system Nginx touched):
  1. Legacy FastAPI (uvicorn) serving the SQLite fixture (which has the known false-304 defect)
  2. Laravel Go (hs-api serve --backend clickhouse) backed by ephemeral ClickHouse + PostgreSQL
  3. Real /usr/sbin/nginx proxying two virtual locations:
     - /canary-go/  -> Laravel Go upstream (verifies 200, ETag, 304, late ZIP 200 complete=1,
                       rollback to A 200 complete=0, HEAD 405 Allow: GET through Nginx)
     - /rollback/   -> Legacy FastAPI with Section 8 rollback guard (strips If-None-Match,
                       hides ETag, enforces Cache-Control: no-store -> proves client receives
                       200 complete=1 instead of stale 304 after late ZIP!)
"""
from __future__ import annotations

import argparse
import io
import json
import os
import socket
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from zipfile import ZipFile

from tests.test_bg_matches_groups_pilot_contract import (
    BUILD,
    ENDPOINT,
    MATCH_1,
    MATCH_2,
    MATCH_3,
    PATCH,
    PLAYED_AT_MS,
    PLAYED_DAY,
    POST_MATCH,
)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def http_req(method: str, url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, method=method, headers={"Host": "api.kolodahearthstone.com", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def wait_ready(url: str) -> None:
    deadline = time.monotonic() + 20
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            code, _, _ = http_req("GET", url)
            if code == 200:
                return
        except OSError as exc:
            last = exc
        time.sleep(0.15)
    raise RuntimeError(f"endpoint {url} not ready: {last}")


def seed_sqlite(db_path: Path, *, with_late_zip: bool) -> None:
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE bg_matches (
            review_id TEXT PRIMARY KEY, replay_key TEXT NOT NULL, hero_card_id TEXT NOT NULL,
            build INTEGER NOT NULL, played_at_ms INTEGER NOT NULL, duration_seconds INTEGER,
            turns INTEGER, rating INTEGER, catalogue TEXT NOT NULL, post_match TEXT,
            replay_zip BLOB, replay_sha256 TEXT, replay_xml_bytes INTEGER,
            next_attempt_at INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 1, synced_revision INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE bg_match_facts (
            review_id TEXT PRIMARY KEY, played_day TEXT NOT NULL, patch TEXT, patch_source TEXT,
            final_board TEXT, dominant_tribe TEXT, used_build_reference INTEGER NOT NULL DEFAULT 1,
            calendar_revision TEXT NOT NULL DEFAULT 'v1', archive_revision INTEGER NOT NULL DEFAULT 1
        );
    """)
    buf = io.BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr("replay.xml", "<HSReplay><Game/></HSReplay>")
    zbytes = buf.getvalue()
    pm = json.dumps(POST_MATCH)
    rows = [
        (MATCH_1, "r/1.zip", "BG_HERO_01", BUILD, PLAYED_AT_MS, '{"gameMode":"battlegrounds"}', pm,
         zbytes if with_late_zip else None, ("1" * 64) if with_late_zip else None, 2 if with_late_zip else 1),
        (MATCH_2, "r/2.zip", "BG_HERO_01", BUILD, PLAYED_AT_MS, '{"gameMode":"battlegrounds"}', pm,
         zbytes, "2" * 64, 1),
        (MATCH_3, "r/3.zip", "BG_HERO_01", BUILD, PLAYED_AT_MS, '{"gameMode":"battlegrounds","historyOnly":true}', pm,
         zbytes, "3" * 64, 1),
    ]
    conn.executemany(
        """INSERT INTO bg_matches (review_id, replay_key, hero_card_id, build, played_at_ms, catalogue, post_match, replay_zip, replay_sha256, revision)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    facts = [
        (MATCH_1, PLAYED_DAY, PATCH, json.dumps({"tribe_counts": {"DRAGON": 3, "BEAST": 1}}), "DRAGON"),
        (MATCH_2, PLAYED_DAY, PATCH, json.dumps({"tribe_counts": {"DRAGON": 4}}), "DRAGON"),
        (MATCH_3, PLAYED_DAY, PATCH, json.dumps({"tribe_counts": {"DRAGON": 3, "BEAST": 2}}), "DRAGON"),
    ]
    conn.executemany(
        "INSERT INTO bg_match_facts (review_id, played_day, patch, final_board, dominant_tribe) VALUES (?,?,?,?,?)",
        facts,
    )
    conn.commit()
    conn.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--hs-api-bin", required=True)
    parser.add_argument("--clickhouse-addr", required=True)
    parser.add_argument("--postgres-url", required=True)
    parser.add_argument("--python-bin", required=True)
    args = parser.parse_args()

    work = Path(args.work_dir)
    data_dir = work / "data"
    nginx_dir = work / "nginx"
    data_dir.mkdir(parents=True, exist_ok=True)
    (nginx_dir / "temp").mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "firestone-bg-matches.sqlite3"

    # Snapshot A (no late ZIP)
    seed_sqlite(db_path, with_late_zip=False)
    sync_a = json.loads(subprocess.check_output([
        args.hs_api_bin, "bg-matches", "sync",
        "--sqlite", str(db_path),
        "--clickhouse-addr", args.clickhouse_addr,
        "--postgres-url", args.postgres_url,
        "--source-position", "nginx-snap-a",
    ], text=True))
    assert sync_a["reconcile"]["passed"] is True

    port_fastapi = free_port()
    port_go = free_port()
    port_nginx = free_port()

    nginx_conf = nginx_dir / "nginx.conf"
    nginx_conf.write_text(f"""
worker_processes 1;
pid {nginx_dir}/nginx.pid;
error_log {nginx_dir}/error.log warn;
events {{ worker_connections 64; }}
http {{
    access_log off;
    client_body_temp_path {nginx_dir}/temp/body;
    proxy_temp_path {nginx_dir}/temp/proxy;
    fastcgi_temp_path {nginx_dir}/temp/fastcgi;
    uwsgi_temp_path {nginx_dir}/temp/uwsgi;
    scgi_temp_path {nginx_dir}/temp/scgi;

    upstream hs_fastapi {{ server 127.0.0.1:{port_fastapi}; }}
    upstream hs_go {{ server 127.0.0.1:{port_go}; }}

    server {{
        listen 127.0.0.1:{port_nginx};
        server_name _;

        location = /v1/battlegrounds/matches/groups {{
            proxy_set_header Host $http_host;
            proxy_pass http://hs_go;
        }}

        location = /rollback/v1/battlegrounds/matches/groups {{
            # Section 8 safe rollback guard to FastAPI
            proxy_cache_bypass 1;
            proxy_no_cache 1;
            proxy_set_header Host $http_host;
            proxy_set_header If-None-Match "";
            proxy_hide_header ETag;
            proxy_hide_header Cache-Control;
            add_header Cache-Control "no-store" always;
            add_header X-HS-Rollback-Guard "fastapi-no-store" always;
            proxy_pass http://hs_fastapi/v1/battlegrounds/matches/groups$is_args$args;
        }}
    }}
}}
""", encoding="utf-8")

    env_common = {
        **os.environ,
        "HS_API_DATA_DIR": str(data_dir),
        "HS_FIRESTONE_BG_AUTHORIZED": "true",
    }
    procs = [
        subprocess.Popen(
            [args.python_bin, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port_fastapi), "--log-level", "warning"],
            env=env_common,
        ),
        subprocess.Popen(
            [
                args.hs_api_bin, "serve",
                "--addr", f"127.0.0.1:{port_go}",
                "--backend", "clickhouse",
                "--clickhouse-addr", args.clickhouse_addr,
                "--postgres-url", args.postgres_url,
            ],
            env=env_common,
        ),
    ]
    nginx_proc = subprocess.Popen(["/usr/sbin/nginx", "-p", str(nginx_dir), "-c", str(nginx_conf), "-g", "daemon off;"])
    procs.append(nginx_proc)

    try:
        wait_ready(f"http://127.0.0.1:{port_fastapi}/health")
        wait_ready(f"http://127.0.0.1:{port_go}/internal/ready/bg-matches")
        wait_ready(f"http://127.0.0.1:{port_nginx}{ENDPOINT}")

        # 1. Canary via Nginx -> Go on Snapshot A
        c1, h1, b1 = http_req("GET", f"http://127.0.0.1:{port_nginx}{ENDPOINT}?tribe=beast")
        assert c1 == 200 and json.loads(b1)["data"][0]["complete"] == 0, (c1, b1)
        etag_a = h1["etag"]
        c1_304, _, b1_304 = http_req("GET", f"http://127.0.0.1:{port_nginx}{ENDPOINT}?tribe=beast", {"If-None-Match": etag_a})
        assert c1_304 == 304 and b1_304 == b""

        # HEAD via Nginx -> 405 Allow: GET
        c_head, h_head, b_head = http_req("HEAD", f"http://127.0.0.1:{port_nginx}{ENDPOINT}")
        assert c_head == 405 and h_head.get("allow") == "GET" and b_head == b"", (c_head, h_head)

        # Capture legacy FastAPI ETag before late ZIP
        cf1, hf1, _ = http_req("GET", f"http://127.0.0.1:{port_fastapi}{ENDPOINT}?tribe=beast")
        assert cf1 == 200
        legacy_etag = hf1["etag"]

        # 2. Publish Snapshot B (late ZIP)
        seed_sqlite(db_path, with_late_zip=True)
        sync_b = json.loads(subprocess.check_output([
            args.hs_api_bin, "bg-matches", "sync",
            "--sqlite", str(db_path),
            "--clickhouse-addr", args.clickhouse_addr,
            "--postgres-url", args.postgres_url,
            "--source-position", "nginx-snap-b",
        ], text=True))
        assert sync_b["reconcile"]["passed"] is True

        # Client sends old ETag A through Nginx -> Go returns 200 complete=1 + new ETag B
        c2, h2, b2 = http_req("GET", f"http://127.0.0.1:{port_nginx}{ENDPOINT}?tribe=beast", {"If-None-Match": etag_a})
        assert c2 == 200 and json.loads(b2)["data"][0]["complete"] == 1 and h2["etag"] != etag_a

        # 3. Safe Rollback to FastAPI through Nginx with stale legacy ETag:
        # Direct FastAPI returns false 304, whereas Nginx rollback guard strips If-None-Match
        # and returns 200 complete=1 with Cache-Control: no-store and no ETag!
        cf_bug, _, _ = http_req("GET", f"http://127.0.0.1:{port_fastapi}{ENDPOINT}?tribe=beast", {"If-None-Match": legacy_etag})
        assert cf_bug == 304, f"expected legacy FastAPI false 304, got {cf_bug}"

        cr, hr, br = http_req("GET", f"http://127.0.0.1:{port_nginx}/rollback{ENDPOINT}?tribe=beast", {"If-None-Match": legacy_etag})
        assert cr == 200, (cr, hr, br)
        assert json.loads(br)["data"][0]["complete"] == 1
        assert hr.get("cache-control") == "no-store"
        assert "etag" not in hr
        assert hr.get("x-hs-rollback-guard") == "fastapi-no-store"

        print(json.dumps({
            "nginx_rehearsal_passed": True,
            "canary_go_snapshot_a_etag": etag_a,
            "canary_go_snapshot_b_etag": h2["etag"],
            "canary_go_head_status": c_head,
            "legacy_fastapi_direct_stale_304": cf_bug,
            "nginx_safe_rollback_status": cr,
            "nginx_safe_rollback_complete": 1,
            "nginx_safe_rollback_cache_control": hr.get("cache-control"),
        }, indent=2))
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
