"""An unchanged Legend snapshot is not a new successful fetch on retry."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from app import db, storage
from app.dataset_publication_store import (
    STANDARD_CARDS_SOURCE_ID as SOURCE,
)
from app.dataset_publication_store import (
    DatasetPublicationStore,
    validate_and_publish_standard_cards_candidate,
)
from app.sources import SOURCE_BY_ID
from tests.test_standard_cards_publication import _dataset


def reconcile(store, *, failed=True):
    return store.reconcile_current_publication(
        SOURCE,
        candidate_dataset_version=None,
        expected_dataset_version=store.pointer_dataset_version(SOURCE),
        status={
            "state": "fetch_error" if failed else "ok",
            "source_id": SOURCE,
            "backend": "phoenix",
            "fetched_at": datetime.now(UTC).isoformat(),
            "http_status": 403 if failed else 200,
        },
    )


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    store = DatasetPublicationStore(tmp_path)
    data = _dataset(fetched_at=datetime.now(UTC) - timedelta(minutes=5), count=600)
    assert validate_and_publish_standard_cards_candidate(
        SOURCE_BY_ID[SOURCE], data, store=store
    ).accepted
    assert reconcile(store, failed=False).cache_synced
    return store, storage.dataset_path(SOURCE), data


def file_info(path):
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, path.read_bytes()


def receipt_count():
    with closing(db.get_db_connection()) as conn:
        return conn.execute(
            "select count(*) from fetch_log where source_id=? and state='ok'", (SOURCE,)
        ).fetchone()[0]


def backups(path):
    return list((path.parent.parent / "backups" / "datasets").glob(SOURCE + ".*.json"))


@pytest.mark.parametrize("failed", [True, False])
def test_cached_status_does_not_replace_the_data_or_evict_old_backups(saved, failed):
    store, path, data = saved
    folder = path.parent.parent / "backups" / "datasets"
    folder.mkdir(parents=True, exist_ok=True)
    backup = folder / (SOURCE + ".prior.json")
    backup.write_text('{"older":true}')
    pointer = file_info(store.published_path(SOURCE))
    original = file_info(path)
    first = storage.load_status(SOURCE)["publication_attempt_generation"]
    assert receipt_count() == 1
    for _ in range(6):
        result = reconcile(store, failed=failed)
        assert result.cache_synced and result.status_synced
        assert result.status["fetched_at"] == data["fetched_at"]
        if failed:
            assert result.status["serving_cached_dataset"]
            assert result.status["last_refresh_http_status"] == 403
    assert storage.load_status(SOURCE)["publication_attempt_generation"] == first + 6
    assert file_info(store.published_path(SOURCE)) == pointer
    assert file_info(path) == original
    assert backups(path) == [backup]


def test_cached_publication_does_not_log_success_or_rewrite_daily_history(saved):
    store, _, _ = saved
    with closing(db.get_db_connection()) as conn, conn:
        conn.executescript("""
            create table edits(kind text);
            create trigger observe_update after update on card_popularity_history begin
                insert into edits values('update');
            end;
        """)
    assert reconcile(store).cache_synced
    assert receipt_count() == 1
    with closing(db.get_db_connection()) as conn:
        assert conn.execute("select count(*) from edits").fetchone()[0] == 0


@pytest.mark.parametrize("damage", ["missing", "same_size", "truncated", "not_json"])
def test_failed_attempt_repairs_mutable_data_without_duplicate_success(saved, damage):
    store, path, _ = saved
    original = path.read_bytes()
    if damage == "missing":
        path.unlink()
    elif damage == "same_size":
        stat = path.stat()
        path.write_bytes(original.replace(b"Card 0", b"Card Q", 1))
        assert path.stat().st_size == stat.st_size and path.read_bytes() != original
        import os

        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    elif damage == "truncated":
        path.write_bytes(b"{")
    else:
        path.write_bytes(b"\xff")
    reply = reconcile(store)
    assert reply.cache_synced and reply.status_synced
    assert path.read_bytes() == original
    assert receipt_count() == 1


@pytest.mark.parametrize(
    "damage", ["missing_fetch", "wrong_state", "card_lost", "card_changed"]
)
def test_reconciliation_can_still_rebuild_sqlite_without_touching_a_good_file(
    saved, damage
):
    store, path, _ = saved
    original = file_info(path)
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute(
            {
                "missing_fetch": "delete from fetch_log",
                "wrong_state": "update fetch_log set state='fetch_error'",
                "card_lost": "delete from card_popularity_history where card_name='Card 0'",
                "card_changed": "update card_popularity_history set popularity=0 where card_name='Card 0'",
            }[damage]
        )
    assert reconcile(store).cache_synced
    assert receipt_count() == 1
    with closing(db.get_db_connection()) as conn:
        assert (
            conn.execute(
                "select count(*) from card_popularity_history where popularity=12.5"
            ).fetchone()[0]
            == 600
        )
    assert file_info(path) == original


def test_new_report_is_published_and_a_genuine_old_version_is_kept(saved):
    store, path, old = saved
    original = file_info(path)
    candidate = _dataset(fetched_at=datetime.now(UTC) - timedelta(seconds=2), count=600)
    assert validate_and_publish_standard_cards_candidate(
        SOURCE_BY_ID[SOURCE], candidate, store=store
    ).accepted
    assert reconcile(store, failed=False).cache_synced
    assert file_info(path) != original
    assert storage.load_dataset(SOURCE)["fetched_at"] != old["fetched_at"]
    assert [f.read_bytes() for f in backups(path)] == [original[2]]
    assert receipt_count() == 2


def test_duplicate_legacy_receipts_are_neither_removed_nor_extended(saved):
    store, _, _ = saved
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute("""insert into fetch_log(source_id, fetched_at, state, content_length)
                     select source_id, fetched_at, state, content_length from fetch_log""")
    assert receipt_count() == 2
    assert reconcile(store).cache_synced
    assert receipt_count() == 2


def test_failing_repair_still_reports_cache_sync_error(saved):
    store, path, _ = saved
    path.unlink()
    original = storage.write_json

    def write(file, value):
        if file == path:
            raise OSError("no space")
        return original(file, value)

    with patch.object(storage, "write_json", side_effect=write):
        r = reconcile(store)
    assert not r.cache_synced and r.status_synced
    assert (
        r.status["publication_cache_sync_error"]
        and r.status["last_refresh_http_status"] == 403
    )


def test_other_sources_keep_existing_writes_and_attempt_history(saved):
    _, _, data = saved
    other = "hsreplay_cards_legend_3d"
    for _ in range(2):
        storage.save_dataset(other, dict(data, source_id=other))
    with closing(db.get_db_connection()) as conn:
        assert (
            conn.execute(
                "select count(*) from fetch_log where source_id=?", (other,)
            ).fetchone()[0]
            == 2
        )
    assert (
        len(list((storage.root_dir() / "backups" / "datasets").glob(other + ".*.json")))
        == 1
    )


def test_outdated_attempt_keeps_newest_publication_and_receipt(saved):
    store, path, _ = saved
    late_attempt = store.begin_publication_attempt(SOURCE)
    newer = _dataset(fetched_at=datetime.now(UTC) - timedelta(seconds=2), count=600)
    assert validate_and_publish_standard_cards_candidate(
        SOURCE_BY_ID[SOURCE], newer, store=store
    ).accepted
    assert reconcile(store, failed=False).cache_synced
    published = file_info(path)
    count = receipt_count()
    result = store.reconcile_current_publication(
        SOURCE,
        candidate_dataset_version=None,
        expected_dataset_version=None,
        status={
            "source_id": SOURCE,
            "state": "fetch_error",
            "backend": "phoenix",
            "fetched_at": datetime.now(UTC).isoformat(),
            "http_status": 403,
        },
        attempt_generation=late_attempt.generation,
        attempt_id=late_attempt.attempt_id,
        attempt_started_at=late_attempt.started_at,
    )
    assert result.superseded
    assert file_info(path) == published
    assert receipt_count() == count


def test_repeated_error_receipts_are_distinct_from_publication_success(saved):
    _, _, data = saved
    for _ in range(2):
        db.store_dataset_to_db(SOURCE, dict(data, state="fetch_error"))
    with closing(db.get_db_connection()) as conn:
        assert (
            conn.execute(
                "select count(*) from fetch_log where source_id=? and state='fetch_error'",
                (SOURCE,),
            ).fetchone()[0]
            == 2
        )
    assert receipt_count() == 1


def test_concurrent_repair_cannot_create_two_success_receipts(saved):
    from concurrent.futures import ThreadPoolExecutor

    _, _, data = saved
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute("delete from fetch_log")
    with ThreadPoolExecutor(max_workers=3) as executor:
        list(executor.map(lambda _: db.store_dataset_to_db(SOURCE, data), range(3)))
    assert receipt_count() == 1


def test_receipt_write_failure_never_reports_synced(saved):
    store, _, _ = saved
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute("DELETE FROM fetch_log")
        conn.execute("CREATE TRIGGER reject BEFORE INSERT ON fetch_log BEGIN SELECT RAISE(ABORT,'write failure'); END")
    assert not reconcile(store).cache_synced
    assert receipt_count() == 0
    with closing(db.get_db_connection()) as conn:
        conn.execute("DROP TRIGGER reject")
    assert reconcile(store).cache_synced
    assert receipt_count() == 1
