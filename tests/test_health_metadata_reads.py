"""Health and age lookups must not repeatedly parse immutable report rows."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from app import catalog_metadata, demo, main, stale_monitor, storage
from app.parser_control import ParserControlStore
from app.post_patch_policy import STABLE_PUBLICATION_BASELINE_LABEL
from app.routers import system
from app.sources import SOURCE_BY_ID

SOURCE = SOURCE_BY_ID["hsreplay_arena_cards_advanced"]
OTHER = SOURCE_BY_ID["hsreplay_archetypes"]


def saved(at, *, provisional=False):
    return {
        "fetched_at": at,
        "state": "ok",
        "data": {"structured": {"cards": [{"id": 124}], "provisional": provisional}},
    }


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    for module in (main, demo, system, stale_monitor):
        monkeypatch.setattr(module, "SOURCES", [SOURCE])
    catalog_metadata._cache.clear()
    fresh = datetime.now(UTC).isoformat()
    storage.save_status(SOURCE.id, {"state": "ok", "fetched_at": fresh})
    target = storage.dataset_path(SOURCE.id)
    storage.write_json(target, saved(fresh))
    catalog_metadata._cache.clear()
    return target, fresh


def test_only_full_health_check_opens_the_body_once_per_cycle(isolated, monkeypatch):
    path, fresh = isolated
    direct = Path.read_text
    reads = []

    def tracked(file, *args, **kwargs):
        if file == path:
            reads.append(file)
        return direct(file, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", tracked)
    for _ in range(2):
        assert system._public_freshest_timestamp() == fresh
        assert demo.build_overview()["sources"][0]["fetched_at"] == fresh
        assert stale_monitor.find_stale_sources() == []
    assert not reads
    with patch.object(main, "_semantic_dataset_quality", return_value=None) as verify:
        main.build_health_diagnostics()
    assert reads == [path]
    assert verify.call_args.args[1] == saved(fresh)


def test_published_baseline_and_policy_changes_do_not_use_candidate_clock(
    isolated, tmp_path, monkeypatch
):
    path, fresh = isolated
    baseline = storage.baseline_path(SOURCE.id, STABLE_PUBLICATION_BASELINE_LABEL)
    old = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    storage.write_json(path, saved(fresh, provisional=True))
    storage.write_json(baseline, saved(old))
    root = ParserControlStore(tmp_path)
    root.update_policy(
        expected_revision=1,
        mode="stable",
        early_until=None,
        reason="checked",
        updated_by="tests",
    )
    catalog_metadata._cache.clear()
    read = Path.read_text

    def bounded(file, *args, **kwargs):
        assert file not in (path, baseline)
        return read(file, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", bounded)
    assert system._public_freshest_timestamp() == old
    item = demo.build_overview()["sources"][0]
    assert item["fetched_at"] == old and item["stale"] and item["has_dataset"]
    assert stale_monitor.find_stale_sources()[0]["fetched_at"] == old
    # The administrator's mutation returns its own full parser dashboard.
    # Measure only the public readers before and after that operation.
    with patch.object(Path, "read_text", read):
        root.update_policy(
            expected_revision=2,
            mode="early",
            early_until=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            reason="new patch",
            updated_by="tests",
        )
    assert system._public_freshest_timestamp() == fresh
    assert not stale_monitor.find_stale_sources()
    assert demo.build_overview()["sources"][0]["fetched_at"] == fresh


def test_status_age_does_not_hide_unavailable_publication(isolated, tmp_path):
    path, fresh = isolated
    storage.write_json(path, saved(fresh, provisional=True))
    ParserControlStore(tmp_path).update_policy(
        expected_revision=1,
        mode="stable",
        early_until=None,
        reason="checked",
        updated_by="tests",
    )
    assert system._public_freshest_timestamp() is None
    item = demo.build_overview()["sources"][0]
    assert not item["has_dataset"] and item["stale"]
    assert "unavailable" in item["stale_reason"]


@pytest.mark.parametrize(
    "damage", ["{", "[]", "false", '{"data":false,"fetched_at":false}']
)
def test_bad_publication_does_not_break_other_sources(isolated, monkeypatch, damage):
    path, _ = isolated
    for module in (demo, system, stale_monitor):
        monkeypatch.setattr(module, "SOURCES", [SOURCE, OTHER])
    now = datetime.now(UTC).isoformat()
    storage.write_json(storage.dataset_path(OTHER.id), saved(now))
    storage.save_status(OTHER.id, {"state": "ok", "fetched_at": now})
    path.write_text(damage)
    assert system._public_freshest_timestamp() == now
    items = demo.build_overview()["sources"]
    assert not items[0]["has_dataset"] and items[0]["stale_reason"] == "dataset_corrupt"
    assert items[1]["has_dataset"] and not items[1]["stale"]


@pytest.mark.parametrize(
    "sidecar", ["[]", "null", "{}", '{"projection":null}', "projection"]
)
def test_corrupt_derived_index_uses_real_input(isolated, sidecar):
    path, fresh = isolated
    index = catalog_metadata._index_path(path)
    if sidecar == "projection":
        obj = json.loads(index.read_text())
        obj["projection"] = {"data": None}
        sidecar = json.dumps(obj)
    index.write_text(sidecar)
    assert system._public_freshest_timestamp() == fresh
    assert catalog_metadata.load_catalog_metadata(path)["fetched_at"] == fresh
    assert demo.build_overview()["sources"][0]["fetched_at"] == fresh


def test_observation_order_uses_time_zones_not_string_sort(isolated, monkeypatch):
    path, _ = isolated
    monkeypatch.setattr(system, "SOURCES", [SOURCE, OTHER])
    a = "2026-03-10T12:15:00+02:00"
    b = "2026-03-10T11:50:00+00:00"
    storage.write_json(path, saved(a))
    storage.write_json(storage.dataset_path(OTHER.id), saved(b))
    assert system._public_freshest_timestamp() == b
    storage.write_json(path, saved("unknown"))
    assert system._public_freshest_timestamp() == b
    storage.write_json(path, saved("2026-03-10T14:50:00+02:00"))
    assert system._public_freshest_timestamp() == "2026-03-10T14:50:00+02:00"


def test_replacement_at_same_size_and_mtime_is_seen(isolated):
    import os

    target, _ = isolated
    fixed = datetime(2026, 1, 1, tzinfo=UTC)
    stamps = [fixed.isoformat(), (fixed + timedelta(days=1)).isoformat()]
    storage.write_json(target, saved(stamps[0]))
    assert system._public_freshest_timestamp() == stamps[0]
    earlier = target.stat()
    swap = target.with_suffix(".new")
    swap.write_text(target.read_text().replace(stamps[0], stamps[1]))
    os.utime(swap, ns=(earlier.st_atime_ns, earlier.st_mtime_ns))
    swap.replace(target)
    assert system._public_freshest_timestamp() == stamps[1]
    assert stale_monitor.find_stale_sources()[0]["fetched_at"] == stamps[1]


@pytest.mark.parametrize(
    "damage", ["{", "[]", "false", '{"state":[]}', '{"state":"ok","fetched_at":42}']
)
def test_bad_status_does_not_prevent_overview_or_health(isolated, damage):
    _, fresh = isolated
    storage.status_path(SOURCE.id).write_text(damage)
    report = main.build_health_diagnostics()
    assert SOURCE.id in report["hard_failed_sources"]
    assert not report["serving_ok"]
    item = demo.build_overview()["sources"][0]
    assert item["has_dataset"] and item["fetched_at"] == fresh
    assert item["stale"] and item["stale_reason"] == "status_corrupt"
    assert item["state"] != "ok"


@pytest.mark.parametrize(
    "damage", ["{", "[]", "false", '{"data":true}', '{"data":{"structured":["bad"]}}']
)
def test_bad_document_cannot_pass_full_health(isolated, damage):
    path, _ = isolated
    path.write_text(damage)
    report = main.build_health_diagnostics()
    assert not report["serving_ok"]
    assert SOURCE.id in report["publication_failed_sources"]
    assert report["publication_failures"][0]["reason"] == "dataset_corrupt"


def test_invalid_saved_bg_slice_is_a_publication_failure(isolated, monkeypatch):
    _, fresh = isolated
    source = SOURCE_BY_ID["hsreplay_battlegrounds_hero_stats"]
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/tmp/test.sock")
    monkeypatch.setattr(main, "SOURCES", [source])
    storage.save_status(
        source.id, {"state": "ok", "fetched_at": fresh, "serving_cached_dataset": True}
    )
    storage.write_json(
        storage.dataset_path(source.id),
        {
            "state": "ok",
            "fetched_at": fresh,
            "data": {"structured": {"type": "bg_hero_stats", "slices": {"bad": {}}}},
        },
    )
    report = main.build_health_diagnostics()
    assert not report["serving_ok"]
    assert source.id in report["publication_failed_sources"]
    assert report["publication_failures"][0]["reason"] == "invalid_bg_slices"


def test_unavailable_card_index_degrades_health_without_exposing_error(isolated):
    import httpx

    with patch.object(
        main,
        "_semantic_dataset_quality",
        side_effect=httpx.ConnectError("private diagnostic detail"),
    ):
        report = main.build_health_diagnostics()
    assert not report["serving_ok"]
    assert SOURCE.id in report["semantic_failed_sources"]
    assert "private diagnostic detail" not in json.dumps(report)
    assert (
        report["semantic_failures"][0]["issues"][0]["code"] == "validation_unavailable"
    )
