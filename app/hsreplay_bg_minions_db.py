from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import phoenix_transport as phoenix
from .cards_index import _load_raw_cards
from .config import data_dir
from .db import get_db_connection, init_db
from .resource_locks import ResourceLockSet, ResourceLocked
from .source_state import SourceState
from .storage import write_json
from .hsreplay_bg_stats import BG_MMR, BG_TIME_RANGE, fetch_battlegrounds_minions

SOURCE = "hsreplay_battlegrounds_minions"
MIN_CURRENT_BG_MINIONS = 150
MIN_STATS_FILL_RATE = 0.80


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_dict(row: Any) -> dict[str, Any]:
    return dict(row) if row is not None else {}


def _percent(row: dict[str, Any], key: str) -> float | None:
    value = row.get(f"{key}_value")
    if value is None:
        value = row.get(key)
    if value is None or isinstance(value, bool):
        return None
    match = re.fullmatch(r"([+-]?\d+(?:[.,]\d+)?)\s*%?", str(value).strip())
    if not match:
        return None
    number = float(match[1].replace(",", "."))
    return number if 0 <= number <= 100 else None


def _ru_names_by_dbf() -> dict[int, str]:
    out: dict[int, str] = {}
    try:
        for card in _load_raw_cards("ruRU"):
            dbf_id = card.get("dbfId")
            name = card.get("name")
            if dbf_id is not None and name:
                out[int(dbf_id)] = str(name)
    except Exception:
        return {}
    return out


def _start_run(*, mmr_percentile: str, time_range: str) -> int:
    init_db()
    conn = get_db_connection()
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO bg_minion_refresh_runs
                  (source, mmr_percentile, time_range, started_at, state)
                VALUES (?, ?, ?, ?, ?) RETURNING id
                """,
                (SOURCE, mmr_percentile, time_range, _now(), "running"),
            )
            return int(cur.fetchone()[0])
    finally:
        conn.close()


def _finish_run(
    run_id: int, *, state: str, minions_total: int, minions_ok: int,
    error: str | None = None, conn: sqlite3.Connection | None = None,
) -> None:
    if conn is None:
        with closing(get_db_connection()) as owned, owned:
            _finish_run(
                run_id, state=state, minions_total=minions_total,
                minions_ok=minions_ok, error=error, conn=owned,
            )
        return
    updated = conn.execute(
        """
        UPDATE bg_minion_refresh_runs
        SET completed_at = ?, state = ?, minions_total = ?, minions_ok = ?, error = ?
        WHERE id = ? AND state = 'running'
        """,
        (_now(), state, minions_total, minions_ok, error, run_id),
    )
    if updated.rowcount != 1:
        raise RuntimeError("BG minion refresh run is no longer active")


def _store_minions(
    conn: sqlite3.Connection, run_id: int, structured: dict[str, Any], fetched_at: str
) -> int:
    minions = structured.get("minions") or []
    filters = structured.get("filters") or {}
    mmr = str(filters.get("mmr_percentile") or BG_MMR)
    time_range = str(filters.get("time_range") or BG_TIME_RANGE)
    ru_names = _ru_names_by_dbf()
    ok = 0
    for minion in minions:
        dbf_id = minion.get("minion_dbf_id") or minion.get("dbfId")
        if dbf_id is None:
            continue
        dbf_id = int(dbf_id)
        name = str(minion.get("minion") or minion.get("name") or f"Minion {dbf_id}")
        tier = minion.get("tavern_tier")
        tier_int = int(tier) if tier is not None and str(tier).isdigit() else None
        conn.execute(
            """
            INSERT INTO bg_minions
              (dbf_id, card_id, name, name_ru, tavern_tier, card_type, rarity,
               first_seen_at, updated_at, raw_card_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dbf_id) DO UPDATE SET
              card_id = excluded.card_id,
              name = excluded.name,
              name_ru = excluded.name_ru,
              tavern_tier = excluded.tavern_tier,
              card_type = excluded.card_type,
              rarity = excluded.rarity,
              updated_at = excluded.updated_at,
              raw_card_json = excluded.raw_card_json
            """,
            (
                dbf_id,
                minion.get("id") or minion.get("card_id"),
                name,
                ru_names.get(dbf_id),
                tier_int,
                minion.get("type"),
                minion.get("rarity"),
                fetched_at,
                fetched_at,
                json.dumps(minion, ensure_ascii=False),
            ),
        )
        cur = conn.execute(
            """
            INSERT INTO bg_minion_snapshots
              (run_id, dbf_id, source, mmr_percentile, time_range, fetched_at,
               tavern_tier, impact, combat_winrate, popularity, games_with_minion,
               games_without_minion, avg_placement_with, avg_placement_without, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
            """,
            (
                run_id,
                dbf_id,
                SOURCE,
                mmr,
                time_range,
                fetched_at,
                tier_int,
                minion.get("impact"),
                _percent(minion, "combat_winrate"),
                _percent(minion, "popularity"),
                minion.get("games_with_minion"),
                minion.get("games_without_minion"),
                minion.get("avg_placement_with"),
                minion.get("avg_placement_without"),
                json.dumps(minion, ensure_ascii=False),
            ),
        )
        snapshot_id = int(cur.fetchone()[0])
        for round_row in minion.get("combat_rounds") or []:
            combat_round = round_row.get("combat_round")
            if combat_round is None:
                continue
            conn.execute(
                """
                INSERT INTO bg_minion_round_stats
                  (snapshot_id, combat_round, games_with_minion, games_without_minion,
                   avg_placement_with, avg_placement_without, impact, combat_winrate, wins, losses)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_id, combat_round) DO UPDATE SET
                    games_with_minion=excluded.games_with_minion, games_without_minion=excluded.games_without_minion,
                    avg_placement_with=excluded.avg_placement_with, avg_placement_without=excluded.avg_placement_without,
                    impact=excluded.impact, combat_winrate=excluded.combat_winrate,
                    wins=excluded.wins, losses=excluded.losses
                """,
                (
                    snapshot_id,
                    int(combat_round),
                    round_row.get("games_with_minion"),
                    round_row.get("games_without_minion"),
                    round_row.get("avg_placement_with"),
                    round_row.get("avg_placement_without"),
                    round_row.get("impact"),
                    _percent(round_row, "combat_winrate"),
                    round_row.get("wins"),
                    round_row.get("losses"),
                ),
            )
        ok += 1
    return ok


def _snapshot_quality_errors(structured: dict[str, Any], *, stored_count: int) -> list[str]:
    minions = [row for row in (structured.get("minions") or []) if isinstance(row, dict)]
    total = len(minions)
    filters = structured.get("filters") or {}
    ids = [row.get("minion_dbf_id", row.get("dbfId")) for row in minions]
    stats_filled = sum(
        1
        for row in minions
        if type(row.get("games_with_minion")) is int and row["games_with_minion"] >= 0
        and _percent(row, "combat_winrate") is not None
        and _percent(row, "popularity") is not None
    )
    stats_fill_rate = stats_filled / max(total, 1)
    errors: list[str] = []
    if (
        filters.get("mmr_percentile", BG_MMR) != BG_MMR
        or filters.get("time_range", BG_TIME_RANGE) != BG_TIME_RANGE
    ):
        errors.append("Unexpected BG minion filters")
    if any(type(dbf) is not int or dbf <= 0 for dbf in ids) or len(set(ids)) != total:
        errors.append("Missing or repeated BG minion ID")
    if total < MIN_CURRENT_BG_MINIONS:
        errors.append(f"BG minion snapshot too small ({total} < {MIN_CURRENT_BG_MINIONS})")
    if stored_count != total:
        errors.append(f"BG minion rows stored incompletely ({stored_count}/{total})")
    if stats_fill_rate < MIN_STATS_FILL_RATE:
        errors.append(
            f"BG minion stats fill too low ({stats_filled}/{total}; {stats_fill_rate:.1%})"
        )
    return errors


async def refresh_bg_minion_database(*, export: bool = False) -> dict[str, Any]:
    locks = ResourceLockSet([SOURCE], metadata={"operation": "refresh_bg_minion_database"})
    try:
        locks.acquire()
    except ResourceLocked as exc:
        return {"ok": False, "published": False, "source_id": SOURCE, **exc.as_outcome()}
    try:
        result = await _refresh_catalog()
        if export and result.get("published"):
            result["export_path"] = str(export_latest_bg_minions_json())
        return result
    finally:
        locks.release()


async def _refresh_catalog() -> dict[str, Any]:
    run_id = _start_run(mmr_percentile=BG_MMR, time_range=BG_TIME_RANGE)
    total = 0
    try:
        structured = await fetch_battlegrounds_minions(SOURCE)
        minions = structured.get("minions") or []
        total = len(minions)
        errors = _snapshot_quality_errors(structured, stored_count=total)
        if errors:
            state = "partial" if total else "failed"
            _finish_run(run_id, state=state, minions_total=total, minions_ok=0, error="; ".join(errors))
            return {
                "ok": False, "published": False, "state": state, "run_id": run_id,
                "minions_total": total, "minions_ok": 0, "quality_errors": errors,
                "failure_reason_code": "contract", "source": structured.get("source"),
            }
        # The rows share names and card metadata with the last published run.
        # Commit all mutations and the publication marker in one transaction.
        fetched_at = _now()
        with closing(get_db_connection()) as conn, conn:
            stored = _store_minions(conn, run_id, structured, fetched_at)
            if stored != total:
                raise RuntimeError(f"BG minion rows stored incompletely ({stored}/{total})")
            _finish_run(run_id, state="ok", minions_total=total, minions_ok=stored, conn=conn)
        return {
            "ok": True, "published": True, "state": "ok", "run_id": run_id,
            "minions_total": total, "minions_ok": stored, "quality_errors": [],
            "source": structured.get("source"), "rows_total": stored, "fetched_at": fetched_at,
        }
    except Exception as exc:
        stop = phoenix.batch_stop(exc)
        _finish_run(
            run_id, state="failed", minions_total=total, minions_ok=0,
            error=stop.reason if stop else str(exc)[:1000],
        )
        if not stop:
            raise
        return {
            "ok": False, "published": False, "state": SourceState.FETCH_ERROR, "run_id": run_id,
            "minions_total": total, "minions_ok": 0, "backend": "phoenix",
            "http_status": getattr(exc, "status_code", None) or None,
            **phoenix.stop_fields(stop.reason),
            **_published_catalog(),
        }


def latest_run() -> dict[str, Any] | None:
    init_db()
    conn = get_db_connection()
    try:
        row = conn.execute(
            """
            SELECT * FROM bg_minion_refresh_runs
            WHERE source = ?
            ORDER BY COALESCE(completed_at, started_at) DESC, id DESC
            LIMIT 1
            """,
            (SOURCE,),
        ).fetchone()
        return _row_dict(row) if row else None
    finally:
        conn.close()


def _current_snapshot_where() -> str:
    return """
        s.run_id = (
            SELECT r.id
            FROM bg_minion_refresh_runs r
            WHERE r.source = ?
              AND r.state = 'ok'
            ORDER BY COALESCE(r.completed_at, r.started_at) DESC, r.id DESC
            LIMIT 1
        )
    """


def _published_catalog() -> dict[str, Any]:
    """Describe only the complete run actually selected by list_minion_snapshots."""
    conn = get_db_connection()
    try:
        row = conn.execute(
            """
            SELECT r.minions_total, r.minions_ok, r.completed_at, r.mmr_percentile,
                   r.time_range, COUNT(*) AS n, COUNT(m.dbf_id) AS names,
                   MIN(s.fetched_at) AS first_at, MAX(s.fetched_at) AS last_at,
                   SUM(CASE WHEN s.source = r.source AND s.time_range = r.time_range
                       AND s.mmr_percentile = r.mmr_percentile THEN 1 ELSE 0 END) AS matching,
                   SUM(CASE WHEN typeof(s.games_with_minion) = 'integer'
                       AND s.games_with_minion >= 0 AND s.combat_winrate BETWEEN 0 AND 100
                       AND s.popularity BETWEEN 0 AND 100 THEN 1 ELSE 0 END) AS with_stats
            FROM bg_minion_snapshots s
            JOIN bg_minion_refresh_runs r ON r.id = s.run_id
            LEFT JOIN bg_minions m ON m.dbf_id = s.dbf_id
            WHERE """ + _current_snapshot_where() + " GROUP BY r.id",
            (SOURCE,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return {}
    count = row["n"]
    if (
        count < MIN_CURRENT_BG_MINIONS
        or not (row["minions_total"] == row["minions_ok"] == row["matching"] == row["names"] == count)
        or row["with_stats"] < count * MIN_STATS_FILL_RATE
        or row["mmr_percentile"] != BG_MMR or row["time_range"] != BG_TIME_RANGE
        or row["first_at"] != row["last_at"]
    ):
        return {}
    try:
        fetched = datetime.fromisoformat(row["first_at"])
        completed = datetime.fromisoformat(row["completed_at"])
        if not fetched <= completed <= datetime.now(timezone.utc):
            return {}
    except (TypeError, ValueError):
        return {}
    return {"serving_cached_dataset": True, "fetched_at": row["first_at"], "rows_total": count}


def list_minion_snapshots(
    *,
    q: str | None = None,
    tavern_tier: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    init_db()
    conn = get_db_connection()
    try:
        conn.execute("BEGIN")
        where = [_current_snapshot_where()]
        params: list[Any] = [SOURCE]
        if q:
            where.append("(m.name LIKE ? OR COALESCE(m.name_ru, '') LIKE ? OR m.card_id LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
        if tavern_tier is not None:
            where.append("COALESCE(s.tavern_tier, m.tavern_tier) = ?")
            params.append(tavern_tier)
        where_sql = " AND ".join(where)
        total = int(conn.execute(
            f"SELECT COUNT(*) FROM bg_minion_snapshots s JOIN bg_minions m ON m.dbf_id = s.dbf_id WHERE {where_sql}",
            params,
        ).fetchone()[0])
        rows = [
            dict(row)
            for row in conn.execute(
                f"""
                SELECT
                    s.id AS snapshot_id, s.run_id, s.fetched_at, s.dbf_id, m.card_id, m.name, m.name_ru,
                    COALESCE(s.tavern_tier, m.tavern_tier) AS tavern_tier,
                    s.impact, s.combat_winrate, s.popularity, s.games_with_minion,
                    s.games_without_minion, s.avg_placement_with, s.avg_placement_without
                FROM bg_minion_snapshots s
                JOIN bg_minions m ON m.dbf_id = s.dbf_id
                WHERE {where_sql}
                ORDER BY s.popularity DESC NULLS LAST, s.games_with_minion DESC NULLS LAST, s.id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()
        ]
        return {"total": total, "limit": limit, "offset": offset, "minions": rows}
    finally:
        conn.close()


def get_minion_detail(dbf_id: int) -> dict[str, Any] | None:
    init_db()
    conn = get_db_connection()
    try:
        query = (
            """
            SELECT
                s.id AS snapshot_id, s.*, m.card_id, m.name, m.name_ru, m.card_type, m.rarity
            FROM bg_minion_snapshots s
            JOIN bg_minions m ON m.dbf_id = s.dbf_id
            WHERE s.dbf_id = ?
              AND
            """
            + _current_snapshot_where()
        )
        row = conn.execute(
            query,
            (dbf_id, SOURCE),
        ).fetchone()
        if not row:
            return None
        detail = dict(row)
        detail["rounds"] = [
            dict(round_row)
            for round_row in conn.execute(
                """
                SELECT combat_round, games_with_minion, games_without_minion,
                       avg_placement_with, avg_placement_without, impact,
                       combat_winrate, wins, losses
                FROM bg_minion_round_stats
                WHERE snapshot_id = ?
                ORDER BY combat_round ASC
                """,
                (detail["snapshot_id"],),
            ).fetchall()
        ]
        try:
            detail["raw"] = json.loads(detail.get("raw_json") or "{}")
        except json.JSONDecodeError:
            detail["raw"] = {}
        detail.pop("raw_json", None)
        return detail
    finally:
        conn.close()


def get_minion_history(dbf_id: int, *, limit: int = 120) -> dict[str, Any] | None:
    init_db()
    conn = get_db_connection()
    try:
        conn.execute("BEGIN")
        minion = conn.execute("SELECT * FROM bg_minions WHERE dbf_id = ?", (dbf_id,)).fetchone()
        if not minion:
            return None
        rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT fetched_at, impact, combat_winrate, popularity, games_with_minion,
                       avg_placement_with, avg_placement_without, tavern_tier
                FROM bg_minion_snapshots AS s
                JOIN bg_minion_refresh_runs AS r ON r.id = s.run_id
                WHERE s.dbf_id = ? AND r.source = ? AND r.state = 'ok'
                ORDER BY s.fetched_at DESC, s.id DESC
                LIMIT ?
                """,
                (dbf_id, SOURCE, limit),
            ).fetchall()
        ]
        rows.reverse()
        chart_series = {
            "impact": [{"x": row["fetched_at"], "y": row["impact"]} for row in rows],
            "combat_winrate": [{"x": row["fetched_at"], "y": row["combat_winrate"]} for row in rows],
            "popularity": [{"x": row["fetched_at"], "y": row["popularity"]} for row in rows],
            "avg_placement_with": [{"x": row["fetched_at"], "y": row["avg_placement_with"]} for row in rows],
        }
        return {"minion": dict(minion), "history": rows, "chart_series": chart_series}
    finally:
        conn.close()


def export_latest_bg_minions_json(path: Path | None = None) -> Path:
    path = path or (Path(data_dir()) / "datasets" / "hsreplay_bg_minions_db_latest.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    run = latest_run()
    if not run or run["state"] != "ok":
        raise RuntimeError("Latest BG minion run was not published")
    snapshot = list_minion_snapshots(limit=max(500, run["minions_total"]))
    if (
        snapshot["total"] != run["minions_total"]
        or len(snapshot["minions"]) != snapshot["total"]
        or any(row["run_id"] != run["id"] for row in snapshot["minions"])
    ):
        raise RuntimeError("Inconsistent BG minion export")
    write_json(path, {
        "type": "bg_minions_db_latest",
        "exported_at": _now(),
        "latest_run": run,
        **snapshot,
    })
    return path


def refresh_bg_minion_database_sync() -> dict[str, Any]:
    return asyncio.run(refresh_bg_minion_database(export=True))
