"""The hero detail batch must stop on a refusal, even during optional lookups."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_bg_hero_details as details
from app import phoenix_transport as phoenix
from app.storage import load_status


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    index = AsyncMock(return_value={"heroes": [{"dbfId": n + 1} for n in range(35)]})
    labels = AsyncMock(return_value={})
    fetch = AsyncMock(return_value=None)
    save = Mock()
    monkeypatch.setattr(details, "fetch_hero_index", index)
    monkeypatch.setattr(details, "_composition_names", labels)
    monkeypatch.setattr(details, "fetch_hero_detail", fetch)
    monkeypatch.setattr(details, "save_dataset", save)
    return index, labels, fetch, save


@pytest.mark.parametrize("reason,code", [
    ("challenge_confirmed", 403), ("access_denied", 403), ("rate_limited", 429),
    ("browser_access_pause", None),
])
def test_stop_during_composition_names(local, reason, code):
    index, labels, fetch, save = local
    labels.side_effect = (
        phoenix.PhoenixError(reason, code) if code is not None
        else phoenix.PhoenixError("paused", pause_reason="phoenix_" + reason)
    )
    result = asyncio.run(details.refresh_bg_hero_details())
    assert index.await_count == 2
    labels.assert_awaited_once()
    fetch.assert_not_awaited()
    save.assert_not_called()
    for entry in result, load_status(details.SOURCE_ID):
        assert entry["fetched_at"] is None
        assert entry["last_refresh_http_status"] == code
        assert entry["stop_reason"] == "phoenix_" + reason


def test_optional_label_parsing_failure_does_not_stop_required_details(local):
    _, labels, fetch, save = local
    labels.side_effect = ValueError("fixture")
    asyncio.run(details.refresh_bg_hero_details())
    assert fetch.await_count == 35
    save.assert_not_called()


@pytest.mark.parametrize("limit", [0, -3, False, 0.1, 501])
def test_invalid_limit_never_fans_out_to_a_full_refresh(local, limit):
    with pytest.raises(ValueError):
        asyncio.run(details.refresh_bg_hero_details(limit=limit))
    for client in local[:3]:
        client.assert_not_awaited()
    local[3].assert_not_called()
    assert not load_status(details.SOURCE_ID)


@pytest.mark.parametrize("value", ["-1", "0", "501"])
def test_cli_rejects_bad_diagnostic_limits(value):
    from app.cli import parse_args

    with pytest.raises(SystemExit) as exc:
        parse_args(["refresh-bg-hero-details", "--limit", value])
    assert exc.value.code == 2


@pytest.mark.parametrize("value", [1, 500])
def test_cli_keeps_in_range_limits(value):
    from app.cli import parse_args

    args = parse_args(["refresh-bg-hero-details", "--limit", str(value)])
    assert args.limit == value
