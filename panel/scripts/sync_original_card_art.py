"""Mirror verified originals for new catalog cards after the source sync."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit

from backfill_card_art import (
    CARD_ID,
    MIN_SHORT_SIDE,
    ORIG_BASE,
    fetch_original,
    has_white_padding,
    stage_one,
)
from PIL import Image
from sync_constructed_cards import connect_db, load_php_config
from wiki_original_card_art import (
    BATCH_SIZE,
    fetch_wiki_image,
    lookup_originals,
    stage_wiki_art,
)

APP_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_ORIGIN = "https://api.kolodahearthstone.com"
MAX_SECONDS = 90
LOOKBACK_DAYS = 30
MAX_REQUESTS = 96
MISSING_RETRY_SECONDS = 6 * 3600
ERROR_RETRY_SECONDS = 3600


@dataclass(frozen=True)
class Scope:
    table: str
    url: str
    directory: str
    staging_group: str
    fields: tuple[str, ...] = ()


SCOPES = {
    "constructed": Scope(
        "constructed_cards",
        "local_wiki_full_art_url",
        "constructed-related-wiki-full-art",
        "standard",
        (
            "wiki_full_art_width",
            "wiki_full_art_height",
            "wiki_full_art_url",
            "wiki_full_art_sha1",
        ),
    ),
    "battlegrounds": Scope("battlegrounds_cards", "art_image", "art", "bg-card"),
    "timewarped": Scope(
        "battlegrounds_timewarped_cards", "art_image_url", "art", "bg-card"
    ),
    "libraries": Scope(
        "battlegrounds_library_cards",
        "local_full_art_url",
        "library-full-art",
        "bg-library",
        ("full_art_width", "full_art_height", "full_art_source_url", "full_art_sha1"),
    ),
    "heroes": Scope("battlegrounds_heroes", "hero_full_art_url", "art", "bg-hero"),
}


def membership(table):
    return (
        "EXISTS (SELECT 1 FROM constructed_format_cards f "
        f"WHERE f.card_id={table}.card_id AND f.in_format=1 AND f.format_slug IN ('standard','wild'))"
    )


def candidates(conn, scope, now):
    spec = SCOPES[scope]
    keys = "card_id, library" if scope == "libraries" else "card_id"
    fields = ", ".join((keys, spec.url, *spec.fields))
    params = []
    absent = f"({spec.url} IS NULL OR {spec.url}='')"
    if spec.fields:
        width, height, origin, _ = spec.fields
        no_art = f"({absent} AND ({origin} IS NULL OR {origin}=''))"
        where = f"({no_art} OR COALESCE({width},0)<%s OR COALESCE({height},0)<%s)"
        params.extend([MIN_SHORT_SIDE, MIN_SHORT_SIDE])
        if scope == "constructed":
            where += f" AND {membership(spec.table)}"
    else:
        possibilities = f"({absent} OR {spec.url} LIKE %s)"
        params.append(ORIG_BASE + "%")
        if scope in {"battlegrounds", "timewarped"}:
            possibilities = (
                f"({possibilities} OR {spec.url} LIKE %s OR {spec.url} LIKE %s)"
            )
            params.extend(["/uploads/art/%", PUBLIC_ORIGIN + "/uploads/art/%"])
        where = f"{possibilities} AND created_at >= %s"
        params.append(
            (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        )
        if scope in {"heroes", "timewarped"}:
            where += " AND status='ok'"
    order = "created_at DESC, card_id" + (", library" if scope == "libraries" else "")
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {fields} FROM {spec.table} WHERE {where} ORDER BY {order}", params
        )
        rows = cur.fetchall()
    # Do not keep a catalog snapshot transaction open during CDN requests.
    conn.commit()
    return rows


def local_art_is_big_enough(uploads, url, card_id):
    if not url:
        return False
    parsed = urlsplit(url)
    if (parsed.scheme or parsed.netloc) and (
        parsed.scheme != "https" or parsed.netloc != urlsplit(PUBLIC_ORIGIN).netloc
    ):
        return False
    if not parsed.path.startswith("/uploads/art/"):
        return False
    name = unquote(parsed.path.removeprefix("/uploads/art/"))
    if not name or Path(name).name != name or name in {".", ".."}:
        return False
    try:
        path = (uploads / "art" / name).resolve(strict=True)
        if not path.is_relative_to(uploads.resolve()):
            return False
        with Image.open(path) as image:
            # scan_cards.php writes a bounded JPEG derivative at this path, even
            # when it has to crop a framed render. A 512 px square is not proof
            # that the raw original has already been published.
            if name == f"{card_id}.jpg" and image.size == (512, 512):
                return False
            return (
                image.format in {"JPEG", "PNG", "WEBP"}
                and min(image.size) >= MIN_SHORT_SIDE
                and not has_white_padding(image)
            )
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def install(staged, destination, uploads, digest):
    staged.chmod(0o644)
    try:
        # Same filesystem, atomic no-clobber publication. Never replace an offload symlink.
        os.link(staged, destination)
    except FileExistsError:
        existing = destination.resolve(strict=True)
        if (
            not existing.is_relative_to(uploads.resolve())
            or not existing.is_file()
            or existing.stat().st_size != staged.stat().st_size
            or hashlib.sha256(existing.read_bytes()).hexdigest() != digest
        ):
            raise RuntimeError(
                "Published artwork path has unexpected content"
            ) from None


def publish(conn, scope, row, artwork, now):
    spec = SCOPES[scope]
    path = f"/uploads/{spec.directory}/{artwork['filename']}"
    values = {
        spec.url: PUBLIC_ORIGIN + path if scope in {"heroes", "timewarped"} else path
    }
    if spec.fields:
        width, height, origin, sha1 = spec.fields
        prefix = "wiki_full_art" if scope == "constructed" else "full_art"
        values.update(
            {
                width: artwork["width"],
                height: artwork["height"],
                origin: artwork["source_url"],
                sha1: artwork["sha1"],
                prefix + "_size": artwork["bytes"],
                prefix + "_mime": artwork.get("mime", "image/png"),
                prefix + "_fetched_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
        if scope == "constructed":
            values.update(
                wiki_full_art_title=artwork.get("title"),
                wiki_full_art_file_page_url=artwork.get("file_page_url"),
            )
        else:
            values.update(full_art_source=artwork.get("source", "hearthstonejson"))

    expected = ["card_id", spec.url, *spec.fields]
    if scope == "libraries":
        expected.append("library")
    where = " AND ".join(
        f"({col}=%s OR ({col} IS NULL AND %s IS NULL))" for col in expected
    )
    if scope == "constructed":
        where += f" AND {membership(spec.table)}"
    if scope in {"heroes", "timewarped"}:
        where += " AND status='ok'"
    bindings = [*values.values(), *(row[col] for col in expected for _ in range(2))]
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE {spec.table} SET "
            + ", ".join(f"{key}=%s" for key in values)
            + f" WHERE {where}",
            bindings,
        )
        changed = cur.rowcount
    conn.commit()
    return changed == 1


def retry_after(error, now):
    value = error.headers.get("Retry-After", "") if error.headers else ""
    if value.isascii() and value.isdigit() and len(value) <= 10:
        seconds = int(value)
    else:
        try:
            then = parsedate_to_datetime(value)
            if then.tzinfo is None:
                then = then.replace(tzinfo=timezone.utc)
            seconds = (then - now).total_seconds()
        except (ValueError, TypeError, OverflowError):
            seconds = ERROR_RETRY_SECONDS
    return now.timestamp() + min(86400, max(60, seconds))


def run(
    conn,
    scope,
    uploads,
    state,
    *,
    now,
    fetch=fetch_original,
    wiki_lookup=None,
    wiki_fetch=fetch_wiki_image,
    limit=MAX_REQUESTS,
    delay=0.34,
):
    spec = SCOPES[scope]
    stats = {
        "requested": 0,
        "published": 0,
        "missing": 0,
        "invalid": 0,
        "errors": 0,
        "deferred": 0,
        "preserved": 0,
        "conflicts": 0,
        "stopped_reason": "done",
    }
    stamp = now.timestamp()

    def wiki_available():
        return wiki_lookup is not None and state.get("wiki_blocked_until", 0) <= stamp

    def hsj_available():
        return state.get("blocked_until", 0) <= stamp

    if not wiki_available() and not hsj_available():
        stats["stopped_reason"] = "rate_limited"
        return stats
    retries = {
        key: when for key, when in state.get("retries", {}).items() if when > stamp
    }
    state["retries"] = retries
    run_started = time.monotonic()
    deadline = run_started + MAX_SECONDS

    def remember_rate_limit(key, error):
        observed = now + timedelta(seconds=time.monotonic() - run_started)
        state[key] = retry_after(error, observed)

    directory = uploads / spec.directory
    rows = candidates(conn, scope, now)
    wiki_files = {}
    wiki_until = 0
    for index, row in enumerate(rows):
        card = row["card_id"]
        key = f"{scope}:{row.get('library', '')}:{card}"
        if key in retries:
            continue
        if not CARD_ID.fullmatch(card):
            stats["invalid"] += 1
            continue
        started = time.monotonic()
        if stats["requested"] >= limit or started >= deadline:
            stats["stopped_reason"] = "budget"
            break
        if scope in {"battlegrounds", "timewarped"} and local_art_is_big_enough(
            uploads, row[spec.url], card
        ):
            stats["preserved"] += 1
            continue
        directory.mkdir(parents=True, exist_ok=True)
        if directory.resolve().parent != uploads.resolve():
            raise RuntimeError("Artwork destination is not in uploads")
        with tempfile.TemporaryDirectory(prefix=".art-stage-", dir=directory) as temp:
            staging = Path(temp)
            stats["requested"] += 1
            try:
                if wiki_available() and index >= wiki_until:
                    wiki_until = index + BATCH_SIZE
                    ids = [
                        item["card_id"]
                        for item in rows[index:wiki_until]
                        if CARD_ID.fullmatch(item["card_id"])
                    ]
                    try:
                        wiki_files = wiki_lookup(ids)
                    except HTTPError as exc:
                        if exc.code == 429:
                            remember_rate_limit("wiki_blocked_until", exc)
                        wiki_files = {}
                    except (
                        URLError,
                        TimeoutError,
                        ConnectionError,
                        ValueError,
                        HTTPException,
                    ):
                        wiki_files = {}
                info = wiki_files.get(card)
                art = None
                if info is not None and time.monotonic() < deadline:
                    try:
                        art = stage_wiki_art(
                            spec.staging_group, card, staging, info, wiki_fetch
                        )
                    except HTTPError as exc:
                        if exc.code == 429:
                            remember_rate_limit("wiki_blocked_until", exc)
                            wiki_files.clear()
                    except (
                        URLError,
                        TimeoutError,
                        ConnectionError,
                        ValueError,
                        HTTPException,
                    ):
                        pass
                if art is None or art["status"] != "ready":
                    if not hsj_available():
                        if not wiki_available():
                            stats["stopped_reason"] = "rate_limited"
                            break
                        stats["deferred"] += 1
                        continue
                    if time.monotonic() >= deadline:
                        stats["stopped_reason"] = "budget"
                        break
                    art = stage_one(spec.staging_group, card, staging, fetch)
            except HTTPError as exc:
                if exc.code == 429:
                    remember_rate_limit("blocked_until", exc)
                    if not wiki_available():
                        stats["stopped_reason"] = "rate_limited"
                        break
                    stats["deferred"] += 1
                else:
                    stats["errors"] += 1
                    retries[key] = stamp + ERROR_RETRY_SECONDS
            except (URLError, TimeoutError, ConnectionError, HTTPException):
                stats["errors"] += 1
                retries[key] = stamp + ERROR_RETRY_SECONDS
            else:
                if art["status"] == "ready":
                    name = art["filename"]
                    install(staging / name, directory / name, uploads, art["sha256"])
                    stats[
                        "published"
                        if publish(conn, scope, row, art, now)
                        else "conflicts"
                    ] += 1
                else:
                    stats[
                        "missing" if art["status"] == "upstream_404" else "invalid"
                    ] += 1
                    retries[key] = stamp + MISSING_RETRY_SECONDS
        time.sleep(max(0, delay - (time.monotonic() - started)))
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, choices=SCOPES)
    args = parser.parse_args()
    state_dir = APP_ROOT / "var" / "original-card-art"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "state.json"
    with (state_dir / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"scope": args.scope, "stopped_reason": "locked"}))
            return
        try:
            state = json.loads(state_path.read_text())
        except FileNotFoundError:
            state = {}
        try:
            with connect_db(load_php_config()) as conn:
                with conn.cursor() as cur:
                    cur.execute("SET time_zone='+00:00'")
                stats = run(
                    conn,
                    args.scope,
                    APP_ROOT / "uploads",
                    state,
                    now=datetime.now(timezone.utc),
                    wiki_lookup=lookup_originals,
                )
        finally:
            fd, name = tempfile.mkstemp(prefix=".state-", dir=state_dir)
            temp = Path(name)
            try:
                with os.fdopen(fd, "w") as stream:
                    json.dump(state, stream)
                temp.replace(state_path)
            finally:
                temp.unlink(missing_ok=True)
    print(json.dumps({"scope": args.scope, **stats}, sort_keys=True))


if __name__ == "__main__":
    main()
