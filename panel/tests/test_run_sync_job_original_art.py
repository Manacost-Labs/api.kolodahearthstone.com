import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / "scripts" / "run_sync_job.sh"
ART = "sync_original_card_art.py"
BOUND = "bounded original-art command"
BATTLEGROUNDS_CHAIN = [
    "sync_battlegrounds_images.py",
    "audit_battlegrounds_framed.py --scope all",
    "audit_battlegrounds_variants.py",
    "GET /meta",
    "GET /cards?per_page=1",
]

FAKE_COMMAND = """#!/bin/bash
set -eu
case "${0##*/}" in
  curl)
    [[ "$1" == -fsS && "$2" == https://api.kolodahearthstone.com/api/v1/* ]]
    printf 'GET %s\\n' "${2#https://api.kolodahearthstone.com/api/v1}" >> "$TRACE"
    exit 0
    ;;
  date)
    case "$*" in
      '+%s') echo 1796515200 ;;
      '-u +%Y-%m-%dT%H:%M:%SZ') echo 2026-12-06T00:00:00Z ;;
      '-u +%Y%m%dT%H%M%SZ') echo 20261206T000000Z ;;
      *) exit 69 ;;
    esac
    exit 0
    ;;
  python)
    if [[ "$1" == - ]]; then
      exec "$STATUS_PYTHON" "$@"
    fi
    ;;
  timeout)
    [[ "$1" == "--kill-after=5s" && "$2" == 120s ]]
    shift 2
    printf 'bounded original-art command\\n' >> "$TRACE"
    exec "$@"
    ;;
esac

script="${1##*/}"
shift
if [[ "$script" == sync_original_card_art.py ]]; then
  # Independent opens must find both locks held when the runner starts art.
  for lock in "$LOCK_DIR/global.lock" "$LOCK_DIR/$TEST_JOB.lock"; do
    rc=0
    flock -n -E 75 "$lock" -c ':' || rc=$?
    [[ "$rc" == 75 ]] || { echo "lock not held: $lock"; exit 69; }
  done
fi
printf '%s\\n' "$script${*:+ $*}" >> "$TRACE"
if [[ "$script" == "$FAIL_SCRIPT" ]]; then
  echo "fixture failure from $script" >&2
  exit "$FAIL_CODE"
fi
"""


class OriginalArtSyncJobTest(unittest.TestCase):
    def run_job(self, job, fail_script="", fail_code=37):
        with tempfile.TemporaryDirectory() as workdir:
            root = Path(workdir)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            fake = bin_dir / "fake-command"
            fake.write_text(FAKE_COMMAND, encoding="utf-8")
            fake.chmod(0o755)
            for name in ("python", "php", "curl", "date", "timeout"):
                (bin_dir / name).symlink_to(fake)
            for name in ("dirname", "mkdir", "flock"):
                (bin_dir / name).symlink_to(shutil.which(name))

            # Redirect just the hard-coded host dependencies in a temp copy.
            # Run the actual job dispatch, flock, status writer and stage logic.
            runner = RUNNER.read_text(encoding="utf-8")
            for old, new in {
                'PYTHON="/opt/wiki-hs-parser/.venv/bin/python"': f"PYTHON={shlex.quote(str(bin_dir / 'python'))}",
                'PHP="/usr/bin/php"': f"PHP={shlex.quote(str(bin_dir / 'php'))}",
                'LOG_DIR="/var/log/kolodahs-sync"': 'LOG_DIR="$KOLODAHS_PANEL_ROOT/logs"',
                'LOCK_DIR="/run/lock/kolodahs-sync"': 'LOCK_DIR="$KOLODAHS_PANEL_ROOT/locks"',
            }.items():
                self.assertEqual(runner.count(old), 1)
                runner = runner.replace(old, new)
            copy = root / "run_sync_job.sh"
            copy.write_text(runner, encoding="utf-8")
            trace = root / "trace"
            trace.touch()
            result = subprocess.run(
                ["/bin/bash", str(copy), job],
                cwd=root,
                env={
                    "PATH": str(bin_dir),
                    "KOLODAHS_PANEL_ROOT": str(root),
                    "KOLODAHS_SYNC_GLOBAL_LOCK_WAIT_SECONDS": "1",
                    "STATUS_PYTHON": sys.executable,
                    "LOCK_DIR": str(root / "locks"),
                    "TEST_JOB": job,
                    "TRACE": str(trace),
                    "FAIL_SCRIPT": fail_script,
                    "FAIL_CODE": str(fail_code),
                },
                timeout=10,
                capture_output=True,
                text=True,
                check=False,
            )
            status_path = root / "var" / "sync" / "status.json"
            self.assertTrue(status_path.is_file(), result.stderr)
            status = json.loads(status_path.read_text(encoding="utf-8"))["jobs"][job]
            log = Path(status["log_file"]).read_text(encoding="utf-8")
            self.assertEqual(result.returncode, status["exit_code"], log)
            return status, log, trace.read_text(encoding="utf-8").splitlines()

    def test_art_follows_the_complete_catalogue_under_both_locks(self):
        cases = {
            "constructed-cards": [
                "sync_constructed_cards.py --format all",
                BOUND,
                f"{ART} --scope constructed",
                "backfill_constructed_images.py --golden-only",
                "sync_constructed_related_cards.py --format all",
                "sync_constructed_related_wiki_art.py --format all",
                "GET /meta",
            ],
            "cards": [
                "scan_cards.php --source=all",
                BOUND,
                f"{ART} --scope battlegrounds",
                *BATTLEGROUNDS_CHAIN,
            ],
            "libraries": [
                "sync_library_cards.py --library all",
                BOUND,
                f"{ART} --scope libraries",
                "GET /anomalies?per_page=1",
                "GET /dark-gifts?per_page=1",
                "GET /quests?per_page=1",
                "GET /darkmoon-prizes?per_page=1",
                "GET /rewards?per_page=1",
                "GET /trinkets?per_page=1",
                "audit_library_images.py --library all --allow-pending-full-art",
            ],
            "heroes": [
                "sync_wiki_heroes.py --delay-seconds 1.2 --jitter-seconds 0.4",
                "sync_hsj_missing_heroes.py",
                BOUND,
                f"{ART} --scope heroes",
                "GET /heroes?per_page=1",
            ],
            "heroes-refresh": [
                "sync_wiki_heroes.py --refresh-index --refresh-pages --delay-seconds 1.2 --jitter-seconds 0.4",
                "sync_hsj_missing_heroes.py",
                BOUND,
                f"{ART} --scope heroes",
                "GET /heroes?per_page=1",
            ],
            "timewarped": [
                "sync_timewarped_cards.py --delay-seconds 0.8 --jitter-seconds 0.25",
                BOUND,
                f"{ART} --scope timewarped",
                "GET /timewarped-cards?per_page=1",
            ],
            "timewarped-refresh": [
                "sync_timewarped_cards.py --refresh-index --refresh-pages --delay-seconds 0.8 --jitter-seconds 0.25",
                BOUND,
                f"{ART} --scope timewarped",
                "GET /timewarped-cards?per_page=1",
            ],
        }
        for job, expected in cases.items():
            with self.subTest(job=job):
                status, log, trace = self.run_job(job)
                self.assertEqual(trace, expected, log)
                self.assertEqual(
                    (status["status"], status["exit_code"]), ("ok", 0), log
                )
                self.assertIn("original_card_art_command=", log)

    def test_art_failure_is_logged_and_does_not_skip_legacy_stages_or_smoke(self):
        status, log, trace = self.run_job("cards", fail_script=ART)
        self.assertEqual(
            trace,
            [
                "scan_cards.php --source=all",
                BOUND,
                f"{ART} --scope battlegrounds",
                *BATTLEGROUNDS_CHAIN,
            ],
            log,
        )
        self.assertEqual((status["status"], status["exit_code"]), ("ok", 0), log)
        self.assertIn(f"fixture failure from {ART}", log)
        self.assertIn("original_card_art failed (exit 37)", log)

    def test_original_art_timeout_is_best_effort(self):
        status, log, trace = self.run_job("cards", fail_script=ART, fail_code=124)
        self.assertIn("original_card_art failed (exit 124)", log)
        self.assertEqual(trace[-len(BATTLEGROUNDS_CHAIN):], BATTLEGROUNDS_CHAIN)
        self.assertEqual((status["status"], status["exit_code"]), ("ok", 0), log)

    def test_catalogue_failure_never_starts_art_or_smoke(self):
        status, log, trace = self.run_job("cards", fail_script="scan_cards.php")
        self.assertEqual(trace, ["scan_cards.php --source=all"], log)
        self.assertEqual((status["status"], status["exit_code"]), ("error", 37), log)

    def test_legacy_failure_remains_fatal_after_the_art_stage(self):
        status, log, trace = self.run_job(
            "cards", fail_script="sync_battlegrounds_images.py"
        )
        self.assertEqual(
            trace,
            [
                "scan_cards.php --source=all",
                BOUND,
                f"{ART} --scope battlegrounds",
                "sync_battlegrounds_images.py",
            ],
            log,
        )
        self.assertEqual((status["status"], status["exit_code"]), ("error", 37), log)

    def test_hero_backfill_failure_prevents_art_and_smoke(self):
        status, log, trace = self.run_job(
            "heroes", fail_script="sync_hsj_missing_heroes.py"
        )
        self.assertEqual(
            trace,
            [
                "sync_wiki_heroes.py --delay-seconds 1.2 --jitter-seconds 0.4",
                "sync_hsj_missing_heroes.py",
            ],
            log,
        )
        self.assertEqual((status["status"], status["exit_code"]), ("error", 37), log)

    def test_unrelated_job_does_not_start_art(self):
        status, log, trace = self.run_job("horizontal-art")
        self.assertEqual(
            trace,
            [
                "sync_horizontal_art.py",
                "sync_card_tiles.py",
                "GET /cards?per_page=1",
                "GET /constructed-cards?per_page=1",
                "GET /heroes?per_page=1",
            ],
            log,
        )
        self.assertEqual((status["status"], status["exit_code"]), ("ok", 0), log)
