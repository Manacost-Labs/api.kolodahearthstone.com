"""Decode the last completed HSReplay job the same way in both read stores."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


def read_run(row: Mapping[str, Any]) -> dict[str, Any]:
    """Accept legacy absent detail and either JSON text or native PostgreSQL JSON."""
    result = dict(row)
    data = result.pop("detail_json", None)
    if data is None:
        result.setdefault("detail", {})
        return result
    try:
        if isinstance(data, (str, bytes, bytearray)):
            data = json.loads(data)
        if not isinstance(data, dict) or any(
            key in data and not isinstance(data[key], dict)
            for key in ("premium", "public_observations")
        ):
            raise ValueError("invalid run metadata")
        # NaN, overflow and unpaired surrogates must not break HTTP serialization.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        data = {
            "invalid_run_detail": True,
            "premium": {
                "state": "unknown", "checked_at": None, "failure_reason_code": "contract",
                "detail": "Invalid HSReplay run metadata",
            },
        }
    result["detail"] = data
    return result
