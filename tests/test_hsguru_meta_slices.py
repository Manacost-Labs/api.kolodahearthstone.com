from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.testclient import TestClient

from app import hsguru_meta_slices as slices
from app.graphql_api.repository import RepositoryUnavailable
from app.hsguru_meta_slices import INDEX_SQL, ROWS_SQL, Selection, SliceIndex, parse_url
from app.routers import hsguru_meta_slices as router

FETCHED_AT = datetime.now(UTC) - timedelta(hours=1)
PATH = "/v1/hsguru/meta/slice"


def _url(
    tail: str = "", *, fmt: int = 2, period: str = "past_week", rank: str = "all"
) -> str:
    return (
        f"https://www.hsguru.com/meta?format={fmt}&period={period}"
        f"&rank={rank}&min_games=10{tail}"
    )


def _stored(
    url: str, members: int = 3, fetched_at: datetime = FETCHED_AT
) -> dict[str, Any]:
    return {"url": url, "fetched_at": fetched_at, "members": members}


INDEX = [
    _stored(_url()),
    _stored(_url("&player_has_coin=yes")),
    _stored(_url("&player_has_coin=no")),
    _stored(_url("&force_fresh=yes")),
    _stored(_url("&opponent_class%5B%5D=MAGE")),
    _stored(_url("&opponent_class%5B%5D=MAGE&region%5B%5D=EU")),
    _stored(_url("&region%5B%5D=CN")),
    _stored(_url("&region%5B%5D=unknown"), members=0),
    _stored(_url(rank="top_100")),
    _stored(_url(period="past_3_hours", rank="top_100"), members=0),
    _stored(_url(period="patch_37.2")),
    _stored(_url(period="patch_37.2.2")),
    _stored(_url(period="arcane_seal_nerf")),
    _stored(_url(fmt=-1, period="past_30_days")),
]
ROW = {
    "archetype": "Quest Mage",
    "winrate": 51.4,
    "popularity": 7.2,
    "games": 7520,
    "turns": 8.1,
    "duration_minutes": 6.4,
    "climbing_speed": 1.2,
}


def _read(
    *games: int | None, members: int | None = None, fetched_at: datetime = FETCHED_AT
) -> list[dict[str, Any]]:
    """Database rows of one slice; `members` differs when the import is broken."""
    return [
        {
            **ROW,
            "games": value,
            "fetched_at": fetched_at,
            "members": len(games) if members is None else members,
        }
        for value in games
    ]


@pytest.fixture
def fetch(monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncMock]:
    """Replace only the database call; parsing, index and response stay real."""

    async def answer(query: str, params: Any = None) -> list[dict[str, Any]]:
        return INDEX if query == INDEX_SQL else _read(7520, 120, None)

    repository = slices.MetaSliceRepository()
    mock = AsyncMock(side_effect=answer)
    monkeypatch.setattr(repository, "_fetch", mock)
    monkeypatch.setattr(router, "meta_slice_repository", repository)
    yield mock


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


def _available(body: dict[str, Any], dimension: str) -> dict[str, bool]:
    return {
        item["value"]: item["available"]
        for item in body["data"]["dimensions"][dimension]
    }


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        ("", {}),
        ("&player_has_coin=yes", {"coin": "on_coin"}),
        ("&player_has_coin=no", {"coin": "going_first"}),
        ("&force_fresh=yes", {"mode": "fresh"}),
        (
            "&player_has_coin=no&force_fresh=yes",
            {"coin": "going_first", "mode": "fresh"},
        ),
        ("&opponent_class%5B%5D=DEATHKNIGHT", {"opponent_class": "DEATHKNIGHT"}),
        ("&region%5B%5D=AP", {"region": "AP"}),
        (
            "&opponent_class%5B%5D=ROGUE&region%5B%5D=unknown",
            {"opponent_class": "ROGUE", "region": "unknown"},
        ),
    ],
)
def test_stored_url_becomes_a_selection(tail: str, expected: dict[str, str]) -> None:
    assert parse_url(_url(tail)) == Selection(rank="all", **expected)


@pytest.mark.parametrize(
    "url",
    [
        _url("&opponent_class%5B%5D=MAGE&opponent_class%5B%5D=ROGUE"),
        _url("&region%5B%5D=EU&region%5B%5D=AM"),
        _url("&player_has_coin=maybe"),
        _url(rank="platinum"),
        _url(fmt=3),
        _url().replace("min_games=10", "min_games=100"),
        _url().replace("www.hsguru.com", "example.org"),
        _url() + "\n",
    ],
)
def test_url_outside_the_known_shape_is_not_guessed(url: str) -> None:
    assert parse_url(url) is None
    assert SliceIndex([_stored(url)]).slices == {}


def test_request_values_match_the_parser() -> None:
    assert get_args(router.SliceFormat) == tuple(slices.FORMATS)
    assert get_args(router.SliceRank) == slices.RANKS
    assert get_args(router.SliceCoin) == tuple(slices.COINS)
    assert get_args(router.SliceClass) == (slices.ANY, *slices.CLASSES)
    assert get_args(router.SliceRegion) == (slices.ANY, *slices.REGIONS)
    assert get_args(router.SliceMode) == slices.MODES


def test_slice_returns_rows_of_the_exact_stored_url(
    client: TestClient, fetch: AsyncMock
) -> None:
    response = client.get(
        PATH,
        params={
            "rank": "all",
            "opponent_class": "MAGE",
            "region": "EU",
            "min_games": 500,
        },
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "etag" not in response.headers
    body = response.json()
    url = _url("&opponent_class%5B%5D=MAGE&region%5B%5D=EU")
    assert body["data"]["available"] is True
    assert body["data"]["source_url"] == url
    assert body["data"]["items"] == [ROW]
    assert body["meta"]["count"] == 1
    assert body["meta"]["stale"] is False
    assert body["meta"]["fetched_at"] == FETCHED_AT.isoformat()
    assert fetch.await_args.args == (ROWS_SQL, {"url": url})


@pytest.mark.parametrize(
    ("min_games", "games"), [(10, [7520, 120]), (121, [7520]), (10_000, [])]
)
def test_minimum_games_hides_rows_but_not_the_slice(
    client: TestClient, fetch: AsyncMock, min_games: int, games: list[int]
) -> None:
    body = client.get(PATH, params={"rank": "all", "min_games": min_games}).json()

    assert [item["games"] for item in body["data"]["items"]] == games
    assert body["data"]["available"] is True


def test_partly_imported_slice_is_not_served(
    client: TestClient, fetch: AsyncMock
) -> None:
    fetch.side_effect = AsyncMock(side_effect=[INDEX, _read(7520, 120, members=3)])

    assert client.get(PATH, params={"rank": "all"}).status_code == 503


def test_answer_describes_the_rows_and_not_the_older_index(
    client: TestClient, fetch: AsyncMock
) -> None:
    newer = FETCHED_AT + timedelta(minutes=30)
    fetch.side_effect = AsyncMock(side_effect=[INDEX, _read(7520, fetched_at=newer)])
    body = client.get(PATH, params={"rank": "all"}).json()
    assert body["meta"]["fetched_at"] == newer.isoformat()


def test_slice_emptied_after_the_index_was_read_is_unavailable(
    client: TestClient, fetch: AsyncMock
) -> None:
    fetch.side_effect = AsyncMock(side_effect=[INDEX, []])
    body = client.get(PATH, params={"rank": "all"}).json()
    assert body["data"]["available"] is False
    assert body["data"]["items"] == []


def test_dimensions_show_only_combinations_with_data(
    client: TestClient, fetch: AsyncMock
) -> None:
    body = client.get(PATH, params={"rank": "all"}).json()

    assert _available(body, "rank") == {"all": True, "top_100": True}
    # Rolling windows, then the named event, then patches from the newest.
    assert list(_available(body, "period")) == [
        "past_week",
        "arcane_seal_nerf",
        "patch_37.2.2",
        "patch_37.2",
    ]
    # An empty slice (`unknown`, `past_3_hours`) is not offered as data.
    assert _available(body, "region") == {"any": True, "EU": False, "CN": True}
    assert _available(body, "opponent_class") == {"any": True, "MAGE": True}
    assert _available(body, "mode") == {"aggregated": True, "fresh": True}

    narrowed = client.get(PATH, params={"rank": "all", "region": "EU"}).json()
    assert _available(narrowed, "opponent_class") == {"any": False, "MAGE": True}
    assert _available(narrowed, "coin") == {
        "any_player": False,
        "going_first": False,
        "on_coin": False,
    }


@pytest.mark.parametrize(
    "params",
    [
        {"rank": "all", "region": "unknown"},
        {"rank": "legend"},
        {"rank": "all", "period": "patch_1.0"},
    ],
)
def test_missing_or_empty_slice_is_unavailable_not_replaced(
    client: TestClient, fetch: AsyncMock, params: dict[str, str]
) -> None:
    response = client.get(PATH, params=params)

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["available"] is False
    assert body["data"]["items"] == []
    assert body["data"]["dimensions"]["rank"]
    assert all(call.args[0] == INDEX_SQL for call in fetch.await_args_list)


def test_formats_do_not_share_values(client: TestClient, fetch: AsyncMock) -> None:
    body = client.get(
        PATH, params={"format": "brawl", "rank": "all", "period": "past_30_days"}
    ).json()
    assert body["data"]["available"] is True
    assert _available(body, "period") == {"past_30_days": True}

    wild = client.get(PATH, params={"format": "wild"}).json()
    assert wild["data"]["available"] is False
    assert wild["data"]["dimensions"]["period"] == []


def test_old_slice_is_marked_stale(client: TestClient, fetch: AsyncMock) -> None:
    old = [_stored(_url(), fetched_at=datetime.now(UTC) - timedelta(days=3))]
    read = _read(7520, fetched_at=old[0]["fetched_at"])
    fetch.side_effect = AsyncMock(side_effect=[old, read])

    assert client.get(PATH, params={"rank": "all"}).json()["meta"]["stale"] is True


@pytest.mark.parametrize(
    "params",
    [
        {"rank": "platinum"},
        {"format": "classic"},
        {"coin": "yes"},
        {"opponent_class": "mage"},
        {"region": "RU"},
        {"mode": "live"},
        {"min_games": 9},
        {"period": "past_week' OR 1=1"},
        {"period": "../etc"},
    ],
)
def test_invalid_filter_never_reaches_the_database(
    client: TestClient, fetch: AsyncMock, params: dict[str, Any]
) -> None:
    assert client.get(PATH, params=params).status_code == 422
    fetch.assert_not_awaited()


def test_database_failure_is_a_503_without_details(
    client: TestClient, fetch: AsyncMock
) -> None:
    fetch.side_effect = RepositoryUnavailable("password=secret")

    response = client.get(PATH)

    assert response.status_code == 503
    assert "secret" not in response.text


def test_index_is_reused_until_it_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = slices.MetaSliceRepository()
    fetch = AsyncMock(return_value=INDEX)
    monkeypatch.setattr(repository, "_fetch", fetch)
    clock = MagicMock(return_value=100.0)
    monkeypatch.setattr(slices.time, "monotonic", clock)

    async def scenario() -> None:
        first, second = await asyncio.gather(repository.index(), repository.index())
        assert first is second
        assert fetch.await_count == 1
        clock.return_value = 100.0 + slices.INDEX_TTL_SECONDS
        await repository.index()
        assert fetch.await_count == 2

    asyncio.run(scenario())


def test_failed_index_read_is_shared_and_not_repeated_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = slices.MetaSliceRepository()
    clock = MagicMock(return_value=100.0)
    monkeypatch.setattr(slices.time, "monotonic", clock)

    async def fail(query: str) -> list[dict[str, Any]]:
        await asyncio.sleep(0)
        raise RepositoryUnavailable("down")

    fetch = AsyncMock(side_effect=fail)
    monkeypatch.setattr(repository, "_fetch", fetch)

    async def scenario() -> None:
        results = await asyncio.gather(
            *(repository.index() for _ in range(20)), return_exceptions=True
        )
        assert all(isinstance(item, RepositoryUnavailable) for item in results)
        with pytest.raises(RepositoryUnavailable):
            await repository.index()
        assert fetch.await_count == 1

        # The database is back: the next visitor after the pause gets the data.
        fetch.side_effect = AsyncMock(return_value=INDEX)
        clock.return_value = 100.0 + slices.INDEX_RETRY_SECONDS
        assert (await repository.index()).slices
        assert fetch.await_count == 2

    asyncio.run(scenario())


def test_visitor_who_leaves_does_not_cancel_the_shared_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = slices.MetaSliceRepository()

    async def scenario() -> None:
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(query: str) -> list[dict[str, Any]]:
            started.set()
            await release.wait()
            return INDEX

        monkeypatch.setattr(repository, "_fetch", slow)
        first = asyncio.create_task(repository.index())
        await started.wait()
        second = asyncio.create_task(repository.index())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert (await second).slices

    asyncio.run(scenario())


def test_silent_database_is_given_up_after_the_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graphql = MagicMock()

    async def never() -> None:
        await asyncio.sleep(60)

    graphql._get_pool = never
    monkeypatch.setattr(slices, "get_graphql_repository", lambda: graphql)
    monkeypatch.setattr(slices, "FETCH_TIMEOUT_SECONDS", 0.01)

    with pytest.raises(RepositoryUnavailable, match="slices unavailable") as caught:
        asyncio.run(slices.MetaSliceRepository().index())
    assert isinstance(caught.value.__cause__, TimeoutError)


def test_driver_errors_become_repository_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graphql = MagicMock()
    graphql._get_pool = AsyncMock(side_effect=OSError("db host unreachable"))
    monkeypatch.setattr(slices, "get_graphql_repository", lambda: graphql)

    with pytest.raises(RepositoryUnavailable, match="slices unavailable"):
        asyncio.run(slices.MetaSliceRepository().rows(_url(), 10))


def test_reader_grant_migration_covers_every_table_the_api_reads() -> None:
    migration = (
        Path(__file__).parents[1] / "platform/sql/028_phoenix_meta_reader.sql"
    ).read_text(encoding="utf-8")
    for table in (
        "phoenix_import.phoenix_meta_members",
        "phoenix_import.archetype_meta",
    ):
        assert table in INDEX_SQL + ROWS_SQL
        assert f"to_regclass('{table}') IS NOT NULL" in migration
    assert "TO hs_data_reader" in migration
