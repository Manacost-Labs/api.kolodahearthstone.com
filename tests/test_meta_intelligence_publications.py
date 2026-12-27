from copy import deepcopy
from datetime import UTC, datetime, timedelta

from app.meta_intelligence.publications import catalog_publication, parts
from app.meta_intelligence.snapshots import ingest
from app.meta_intelligence.store import Store
from meta_lab_fixtures import dataset, publish


def test_matrix_slices_keep_scope_dates_and_reject_cached_slice(tmp_path):
    at = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    payload = dataset(at)
    rows = payload["data"]["structured"]["strategies"]
    # Source meta validator expects at least five rows.
    rows = [dict(deepcopy(rows[0]), archetype=f"Archetype {i}") for i in range(5)]
    base = {"format": "standard", "rank": "legend", "period": "patch_36.6.0",
            "coin": "any_player", "fetched_at": at, "rows": rows}
    payload["data"]["structured"] = {"type": "hsguru_meta_matrix", "slices": [
        base, {**base, "rank": "all", "quality": {"serving_cached_slice": True}},
    ]}
    store = Store(tmp_path / "lab.sqlite3")
    result = ingest(store, "hsguru_meta_matrix", payload, {"state": "ok", "fetched_at": at})
    assert len(result["snapshots"]) == 1
    assert "cached_evidence" in result["rejected"][0]["reason"]
    snap = store.snapshots()[0]
    assert (snap["rank"], snap["patch"], snap["fetched_at"]) == ("legend", "patch_36.6.0", at)
    ingest(store, "hsguru_meta_matrix", payload, {"state": "ok", "fetched_at": at})
    assert len(store.snapshots()) == 1


def test_analysis_projection_uses_component_dates_and_separate_archetypes():
    payload = dataset(details=True)
    structured = payload["data"]["structured"]
    structured.update(type="hsguru_archetype_analysis", schema_version=2)
    older = (datetime.now(UTC) - timedelta(hours=5)).isoformat()
    structured["archetypes"][0]["matchups_updated_at"] = older
    result = parts(payload)
    assert result[0][1]["fetched_at"] == older
    assert len({suffix for suffix, _, _ in result}) == len(result)
    assert result[0][1]["data"]["structured"]["archetypes"][0]["card_stats_updated_at"] != older


def test_zero_observations_allow_missing_impact_without_inventing_value(tmp_path):
    payload = dataset(details=True)
    card = payload["data"]["structured"]["archetypes"][0]["card_stats"][0]
    card.update(kept_count=0, kept_impact=None)
    store = Store(tmp_path / "lab.sqlite3")
    assert publish(store, payload)["snapshots"]
    assert store.snapshots()[0]["payload"]["archetypes"][0]["cards"][0]["kept_impact"] is None


def test_catalog_with_list_data_is_skipped_without_crashing(tmp_path):
    result = ingest(Store(tmp_path / "lab.sqlite3"), "hsguru_deck_catalog", {"data": []}, {})
    assert result["rejected"][0]["reason"] == "unsupported_dataset"


def test_atomic_catalog_keeps_build_dates_and_rejects_partial_publication(tmp_path):
    source = "hsguru_deck_catalog_standard_legend"
    detail = dataset(details=True)
    deck = detail["data"]["structured"]["archetypes"][0]["decks"][0]
    deck.update(archetype="Test Mage", sample_rank="legend", sample_period="most_wanted")
    catalog = {"source_id": source, "state": "ok", "sample_state": "complete",
               "fetched_at": detail["fetched_at"], "data": [deck],
               "criteria": {"format": "standard", "rank": "legend", "period": "most_wanted"}}
    payload, status = catalog_publication(catalog)
    store = Store(tmp_path / "lab.sqlite3")
    assert ingest(store, source, payload, status)["snapshots"]
    saved = store.snapshots()[0]
    assert saved["period"] == "most_wanted"
    assert saved["patch"] == "unknown"
    assert saved["payload"]["archetypes"][0]["decks"][0]["fetched_at"] == deck["updated_at"]
    catalog["sample_state"] = "partial"
    payload, status = catalog_publication(catalog)
    assert not ingest(store, source, payload, status)["snapshots"]


def test_build_selection_uses_measurement_date_not_parent_publication(tmp_path):
    from app.meta_intelligence.service import detail

    now = datetime.now(UTC)
    fresh = dataset((now-timedelta(minutes=5)).isoformat(), details=True)
    stale = deepcopy(fresh)
    stale["fetched_at"] = (now-timedelta(minutes=1)).isoformat()
    for row in stale["data"]["structured"]["archetypes"]:
        for deck in row["decks"]:
            deck["updated_at"] = (now-timedelta(days=20)).isoformat()
            deck["win_rate"] = 99
    store = Store(tmp_path / "lab.sqlite3")
    publish(store, fresh, source="hsguru_lab_fresh")
    publish(store, stale, source="hsguru_lab_old_builds_new_publication")
    name = fresh["data"]["structured"]["archetypes"][0]["archetype"]
    scope = fresh["data"]["structured"]["criteria"]
    result = detail(store, name, **{k: scope[k] for k in ("format", "rank", "period", "patch")})
    assert result["decks"][0]["winrate"] != 99
    assert result["decks"][0]["fresh"]


class _TrackedRow(dict):
    copies = 0

    def __deepcopy__(self, memo):
        type(self).copies += 1
        return deepcopy(dict(self), memo)


def _publication_parts(analysis=False):
    at = "2026-07-14T01:00:00+00:00"
    scope = {"format": "standard", "rank": "legend", "period": "patch_36.6.0"}
    rows = [
        _TrackedRow(archetype=f"Example {i}", card_stats_updated_at=at, matchups_updated_at=at,
                    state="ok", decks=[{"games": i + 1}], labels=["neutral"])
        for i in range(10)
    ]
    if analysis:
        structured = {
            "type": "hsguru_archetype_analysis", "schema_version": 2,
            "archetypes": rows, "criteria": scope,
        }
    else:
        structured = {
            "type": "hsguru_meta_matrix",
            "slices": [
                {**scope, "rank": f"rank_{i}", "fetched_at": at, "rows": [r]}
                for i, r in enumerate(rows)
            ] + [{**scope, "coin": "first", "rows": [_TrackedRow(ignored=True)]}],
        }
    return {
        "fetched_at": at, "state": "ok", "metadata": {"verified": True},
        "data": {"structured": structured, "acquisition": {"attempt_ids": ["one", "two"]}},
    }


def test_projection_only_copies_rows_exported_in_each_part():
    for analysis in (False, True):
        data = _publication_parts(analysis)
        _TrackedRow.copies = 0
        projected = parts(data)
        assert len(projected) == 10
        assert _TrackedRow.copies == 10
        for i, (_, payload, status) in enumerate(projected):
            key = "archetypes" if analysis else "strategies"
            structured = payload["data"]["structured"]
            assert structured[key][0]["archetype"] == f"Example {i}"
            assert payload["fetched_at"] == data["fetched_at"] == status["fetched_at"]
            assert not status["cached"]


def test_projected_payloads_cannot_mutate_matrix_rows_or_sibling_metadata():
    data = _publication_parts()
    shared_row = data["data"]["structured"]["slices"][0]["rows"][0]
    data["data"]["structured"]["slices"][1]["rows"][0] = shared_row
    source = deepcopy(data)
    projected = parts(data)
    first, second = projected[0][1], projected[1][1]
    first["data"]["structured"]["strategies"][0]["decks"][0]["games"] = 999
    first["data"]["acquisition"]["attempt_ids"].append("other")
    first["metadata"]["verified"] = False
    assert second["data"]["structured"]["strategies"][0]["decks"][0]["games"] == 1
    assert second["data"]["acquisition"]["attempt_ids"] == ["one", "two"]
    assert second["metadata"] == {"verified": True}
    assert data == source


def test_projected_analysis_keeps_component_metrics_independent_of_source():
    data = _publication_parts(analysis=True)
    source = deepcopy(data)
    first = parts(data)[0][1]
    first["data"]["structured"]["archetypes"][0]["labels"].clear()
    assert data == source


def test_held_matrix_still_breaks_lab_confirmation_without_copying_other_rows(tmp_path):
    data = _publication_parts()
    store = Store(tmp_path / "lab.sqlite3")
    at = data["fetched_at"]
    status = {
        "state": "ok", "fetched_at": at, "serving_cached_dataset": True,
        "failure_reason_code": "access_blocked", "last_refresh_state": "fetch_error",
        "published": False,
    }
    _TrackedRow.copies = 0
    result = ingest(store, "hsguru_meta_matrix", data, status, now=datetime(2026, 7, 15, tzinfo=UTC))
    assert _TrackedRow.copies == 10
    assert not result["snapshots"] and len(result["rejected"]) == 10
    with store.connect() as conn:
        verdicts = conn.execute("SELECT valid, reason, fetched_at FROM observations").fetchall()
        assert len(verdicts) == 10
        assert all(not row["valid"] and "cached_evidence" in row["reason"] and row["fetched_at"] == at
                   for row in verdicts)


def test_aliases_are_normalized_once_per_archetype_and_keep_zero_values():
    from app.meta_intelligence.snapshots import normalize_archetype

    class MeasuredRow(dict):
        scans = 0

        def items(self):
            self.scans += 1
            return super().items()

    source = MeasuredRow({
        "Archetype name": "Tempo Mage", "Class": "Mage", "player_class": "different",
        "Winrate↓": "0", "TOTAL GAMES": "1,002", "Play Rate": "0% (63)",
    })
    result = normalize_archetype(source, "2026-07-14T01:00:00+00:00")
    assert result["archetype"] == "Tempo Mage" and result["class"] == "Mage"
    assert result["winrate"] == 0 and result["popularity_pct"] == 0
    assert result["games"] == 1002
    assert source.scans == 1


def test_archetype_field_precedence_and_per_row_isolation():
    from app.meta_intelligence.snapshots import normalize_archetype

    at = "2026-07-14T01:00:00+00:00"
    a = {"Archetype": "Alpha", "Archetype_Name": "Beta", "Win Rate": 72, "Winrate↓": 0}
    b = {"Deck": "Gamma", "Play rate": "12.5% (2,350)", "WIN_RATE": 55.25}
    first = normalize_archetype(a, at)
    second = normalize_archetype(b, at)
    assert first["archetype"] == "Alpha" and first["winrate"] == 0
    assert second["archetype"] == "Gamma" and second["winrate"] == 55.25
    assert second["popularity_pct"] == 12.5 and second["games"] == 2350
    assert normalize_archetype(a, at) == first
