from __future__ import annotations

import os
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import storage_usage
from app.sources import SOURCES

SID = SOURCES[0].id
SID2 = SOURCES[1].id


def write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    storage_usage.reset_cache()
    yield tmp_path / "data"
    storage_usage.reset_cache()


def by_source(report):
    return {r["source_id"]: r for r in report["by_source"]}


def test_exact_bytes_by_source_and_shared(data):
    write(data / "datasets" / f"{SID}.json", 100)
    write(data / "datasets" / f"{SID}.json.bak-x", 5)
    write(data / "statuses" / f"{SID}.json", 10)
    write(data / "baselines" / f"{SID}.stable.json", 20)
    write(data / "catalog-metadata" / "datasets" / f"{SID}.json", 3)
    write(data / "catalog-metadata" / "baselines" / f"{SID}.stable.json", 4)
    write(data / "publications" / SID / "versions" / "v1.json", 7)
    write(data / "publications" / SID / "published.json", 1)
    write(data / "datasets" / f"{SID2}.json", 50)
    write(data / "datasets" / "stray.json", 9)
    write(data / "hs_parses.db", 1000)
    write(data / "hs_parses.db-wal", 200)
    write(data / "hs_parses.db-shm", 30)
    write(data / "backups" / "a" / "b.bak", 400)
    write(data / "weird.txt", 2)

    report = storage_usage.storage_usage()
    rows = by_source(report)
    assert len(rows) == len(SOURCES)
    assert rows[SID] == {"source_id": SID, "bytes": 150, "files": 8}
    assert rows[SID2]["bytes"] == 50
    shared = {r["key"]: r for r in report["shared"]}
    assert shared["hs_parses"]["bytes"] == 1230 and shared["hs_parses"]["files"] == 3
    assert shared["backups"]["bytes"] == 400
    assert shared[storage_usage.UNATTRIBUTED_KEY]["bytes"] == 9
    assert shared["other_weird_txt"]["bytes"] == 2
    assert report["total_bytes"] == 150 + 50 + 1230 + 400 + 9 + 2
    assert report["total_bytes"] == sum(r["bytes"] for r in report["by_source"]) + sum(
        r["bytes"] for r in report["shared"]
    )
    assert report["total_files"] == 8 + 1 + 3 + 1 + 1 + 1
    assert report["partial"] is False
    assert report["measured_at"].endswith("Z")


def test_empty_data_dir_lists_all_sources(data):
    report = storage_usage.storage_usage()
    assert report["total_bytes"] == 0 and report["shared"] == []
    assert all(r["bytes"] == 0 and r["files"] == 0 for r in report["by_source"])


def test_symlinks_are_not_followed_or_statted(data, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    write(outside / "big.bin", 5000)
    write(data / "real.bin", 10)
    os.symlink(outside / "big.bin", data / "file-link")
    os.symlink(outside, data / "dir-link")
    os.symlink(outside, data / "backups")
    os.symlink(outside / "big.bin", data / "datasets-link.json")
    (data / "datasets").mkdir()
    os.symlink(outside / "big.bin", data / "datasets" / f"{SID}.json")

    real_lstat, real_stat = os.lstat, os.stat
    seen = []

    def spy(fn):
        def inner(path, *a, **kw):
            seen.append(str(path))
            return fn(path, *a, **kw)

        return inner

    monkeypatch.setattr(os, "lstat", spy(real_lstat))
    monkeypatch.setattr(os, "stat", spy(real_stat))
    report = storage_usage.storage_usage()
    assert report["total_bytes"] == 10 and report["total_files"] == 1
    assert not any("outside" in p for p in seen)


def test_ttl_cache_and_recompute(data, monkeypatch):
    write(data / "a.bin", 1)
    now = [1000.0]
    monkeypatch.setattr(storage_usage, "_clock", lambda: now[0])
    calls = []
    real = storage_usage._compute
    monkeypatch.setattr(storage_usage, "_compute", lambda r: calls.append(1) or real(r))
    first = storage_usage.storage_usage()
    write(data / "b.bin", 5)
    now[0] += storage_usage.CACHE_TTL_SECONDS - 1
    assert storage_usage.storage_usage() is first and len(calls) == 1
    now[0] += 2
    assert storage_usage.storage_usage()["total_bytes"] == 6 and len(calls) == 2


def test_concurrent_requests_single_walk(data, monkeypatch):
    write(data / "a.bin", 1)
    calls = []
    real = storage_usage._compute

    def slow(root):
        calls.append(1)
        time.sleep(0.2)
        return real(root)

    monkeypatch.setattr(storage_usage, "_compute", slow)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(storage_usage.storage_usage()))
        for _ in range(5)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1 and len(results) == 5
    assert all(r is results[0] for r in results)


def test_budget_marks_partial(data, monkeypatch):
    for i in range(20):
        write(data / "cache" / f"{i}.bin", 1)
    monkeypatch.setattr(storage_usage, "MAX_ENTRIES", 5)
    report = storage_usage.storage_usage()
    assert report["partial"] is True


def test_endpoint_requires_admin_and_is_no_store(data, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "api_key", lambda: "secret")
    client = TestClient(main.app)
    assert client.get("/ops/storage-usage").status_code == 401
    assert client.get("/ops/provider-usage").status_code == 401
    write(data / "datasets" / f"{SID}.json", 12)
    response = client.get("/ops/storage-usage", headers={"X-API-Key": "secret"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert set(body) == {
        "measured_at", "total_bytes", "total_files", "partial", "by_source", "shared"
    }
    assert body["total_bytes"] == 12
