from __future__ import annotations

from collections import Counter
import subprocess
import sys
from pathlib import Path

from app.sources import SOURCES


ROOT = Path(__file__).resolve().parent.parent


def test_generated_source_catalog_is_current_and_complete() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/generate-source-catalog.py", "--check"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    catalog = (ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    assert catalog.count("| `") == len(SOURCES)
    kinds = Counter(source.kind for source in SOURCES)
    assert f"{kinds['scrape']} scrape + {kinds['pipeline']} pipeline" in catalog


def test_source_summary_carries_russian_labels_and_schedule_labels(monkeypatch) -> None:
    from datetime import UTC, datetime

    from app import source_catalog

    source = next(item for item in SOURCES if item.id == "hsguru_streamer_decks_legend_1000")
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    labels = {source.id: {"schedule_label": "Каждые 3 часа в :15", "recovery_schedule_label": None}}

    monkeypatch.setattr(source_catalog, "source_operationally_enabled", lambda _id: True)
    summary = source_catalog.source_summary(
        source, now=now, next_runs={}, projection=None, schedule_labels=labels
    )
    assert summary["title_ru"] and summary["site_url"].startswith("https://")
    assert summary["schedule_label"] == "Каждые 3 часа в :15"
    assert summary["recovery_schedule_label"] is None

    missing = source_catalog.source_summary(
        source, now=now, next_runs={}, projection=None, schedule_labels={}
    )
    assert missing["schedule_label"] == "Расписание не задано"

    monkeypatch.setattr(source_catalog, "source_operationally_enabled", lambda _id: False)
    disabled = source_catalog.source_summary(
        source, now=now, next_runs={}, projection=None, schedule_labels=labels
    )
    assert disabled["schedule_label"] == "Отключён"
    assert disabled["recovery_schedule_label"] is None
