#!/usr/bin/env python3
"""Exercise the actual media import SQL with two sessions in a disposable PostgreSQL."""

import os
import re
import subprocess
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKER = os.environ.get("DOCKER", "docker").split()
IMAGE = re.search(
    r"image: (postgres:\S+)", (ROOT / "postgres/docker-compose.yml").read_text()
)[1]
SCRIPT = (ROOT / "scripts/index-media-assets.php").read_text()
START, END = re.findall(
    r"fwrite\(\$input, <<<'SQL'\n(.*?)\nSQL\n\s*\);", SCRIPT, re.DOTALL
)
DDL = (
    (ROOT / "sql/005_media_assets.sql")
    .read_text()
    .split("INSERT INTO platform.schema_migrations")[0]
)
BASE = """INSERT INTO platform.media_assets VALUES
 ('old.png','misc','image/png',50,'2025-01-02','2025-01-04'),
 ('keep.png','art','image/png',11,'2025-01-02','2025-01-04'),
 ('update.png','art','image/png',14,'2025-01-02','2025-01-04'),
 ('unchanged.png','art','image/png',21,'2025-01-02','2025-01-04');"""
SAMPLE = (
    "keep.png\tart\timage/png\t\\N\t\\N\n"
    "update.png\tart\timage/webp\t15\t2026-03-20\n"
    "unchanged.png\tart\timage/png\t21\t2025-01-02\n"
    "new.png\tart\timage/png\t7\t2026-03-20\n"
)


def batch(rows):
    return START + "\n" + rows + END + "\n"


class MediaMerge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        container = subprocess.check_output(
            [
                *DOCKER,
                "run",
                "--rm",
                "-d",
                "--network=none",
                "--cpus=1",
                "--memory=1g",
                "--user=postgres",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,size=32m,mode=1777",
                "--tmpfs",
                "/var/lib/postgresql/data:rw,size=768m,mode=0700,uid=999,gid=999",
                "--entrypoint=/bin/sh",
                IMAGE,
                "-ec",
                (
                    'initdb -D "$PGDATA" --no-sync --auth-local=trust --auth-host=reject >/dev/null\n'
                    'exec postgres -D "$PGDATA" -k /tmp -h "" -c shared_buffers=32MB -c fsync=off'
                ),
            ],
            text=True,
            timeout=90,
        ).strip()
        cls.addClassCleanup(
            subprocess.run,
            [*DOCKER, "rm", "-fv", container],
            capture_output=True,
            timeout=30,
        )
        cls.cmd = [
            *DOCKER,
            "exec",
            "-i",
            container,
            "psql",
            "-h",
            "/tmp",
            "-XqAt",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
        ]
        for _ in range(80):
            if not subprocess.run(
                cls.cmd + ["-c", "SELECT 1"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                check=False,
            ).returncode:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("The isolated test database did not start")
        cls.sql("CREATE SCHEMA platform;\n" + DDL + "COMMIT;")

    @classmethod
    def sql(cls, sql, *, fail=False):
        result = subprocess.run(
            cls.cmd,
            input="SET statement_timeout = '10s';\n" + sql,
            text=True,
            capture_output=True,
            timeout=25,
            check=False,
        )
        if bool(result.returncode) != fail:
            raise AssertionError(result.stderr or "Unexpected success")
        return (result.stderr if fail else result.stdout).strip()

    def setUp(self):
        self.sql("DELETE FROM platform.media_assets;\n" + BASE)

    def contents(self):
        return self.sql("SELECT * FROM platform.media_assets ORDER BY relative_path")

    def test_backup_reader_can_keep_its_snapshot(self):
        reader = subprocess.Popen(
            self.cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            reader.stdin.write(
                "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
                "SELECT count(*) FROM platform.media_assets;\n"
            )
            reader.stdin.flush()
            lock = (
                "SELECT count(*) FROM pg_locks WHERE relation='platform.media_assets'::regclass "
                "AND mode='AccessShareLock' AND granted AND pid<>pg_backend_pid()"
            )
            for _ in range(40):
                if self.sql(lock) == "1":
                    break
                time.sleep(0.05)
            else:
                self.fail("reader did not acquire the expected lock")
            self.sql("SET lock_timeout='500ms';\n" + batch(SAMPLE))
            self.assertEqual(self.sql(lock), "1")
            self.assertEqual(
                self.sql("SELECT sum(size_bytes) FROM platform.media_assets"), "54"
            )
        finally:
            out, err = reader.communicate(
                "SELECT sum(size_bytes) FROM platform.media_assets;\nROLLBACK;\n",
                timeout=10,
            )
        self.assertEqual(reader.returncode, 0, err)
        self.assertEqual(out.strip().splitlines(), ["4", "96"])

    def test_merge_and_identical_replay(self):
        self.sql(batch(SAMPLE + "absent.png\tart\timage/png\t\\N\t\\N\n"))
        self.assertEqual(
            self.sql(
                "SELECT relative_path, media_type, size_bytes, modified_at::date, indexed_at='2025-01-04' "
                "FROM platform.media_assets ORDER BY relative_path"
            ).splitlines(),
            [
                "keep.png|image/png|11|2025-01-02|t",
                "new.png|image/png|7|2026-03-20|f",
                "unchanged.png|image/png|21|2025-01-02|t",
                "update.png|image/webp|15|2026-03-20|f",
            ],
        )
        prior = self.contents()
        self.sql(batch(SAMPLE))
        self.assertEqual(self.contents(), prior)

    def test_partial_walk_and_invalid_rows_do_not_erase_the_index(self):
        before = self.contents()
        for bad in (
            "",
            "unresolved.png\tart\timage/png\t\\N\t\\N\n",
            SAMPLE + SAMPLE,
            SAMPLE + "invalid.png\tart\timage/png\t-1\t2026-01-20\n",
            SAMPLE + "invalid.png\tart\timage/png\t12\t\\N\n",
        ):
            with self.subTest(rows=len(bad)):
                self.sql(batch(bad), fail=True)
                self.assertEqual(self.contents(), before)

    def test_empty_bootstrap(self):
        self.sql("DELETE FROM platform.media_assets;\n" + batch(""))
        self.sql(batch(SAMPLE))
        self.assertEqual(self.sql("SELECT count(*) FROM platform.media_assets"), "3")


if __name__ == "__main__":
    unittest.main()
