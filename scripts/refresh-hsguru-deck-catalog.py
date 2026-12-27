#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.exit_codes import ExitCode  # noqa: E402
from app.hsguru_deck_catalog_refresh import refresh_all_deck_catalogs  # noqa: E402


async def main() -> int:
    result = await refresh_all_deck_catalogs()
    print(json.dumps(result))
    if result["state"] == "ok":
        return int(ExitCode.OK)
    if result["state"] == "locked":
        # Another run owns the catalogs; this start changed nothing.
        return int(ExitCode.DEGRADED)
    if result.get("datasets"):
        return int(ExitCode.DEGRADED)
    # A verified hold with usable cached compositions is degraded. A new
    # upstream denial, incompatible cache or missing format is still an error.
    cached = result.get("cached_compositions")
    if (
        result["state"] == "partial"
        and result.get("stop_reason") in {
            "phoenix_browser_access_pause", "phoenix_browser_service_pause", "phoenix_paused",
        }
        and result.get("local_pause_seconds")
        and set(result.get("errors", {})) == {"standard_legend"}
        and isinstance(cached, dict)
        and set(cached) == {"standard_all", "wild_all"}
    ):
        return int(ExitCode.DEGRADED)
    return int(ExitCode.ERROR)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
