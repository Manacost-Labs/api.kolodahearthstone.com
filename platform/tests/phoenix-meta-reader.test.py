#!/usr/bin/env python3
"""Run migration 028 and the queries of /v1/hsguru/meta/slice as the API role.

Starts a disposable PostgreSQL (no volumes, ports or network) from the image
pinned in platform/postgres/docker-compose.yml. Needs docker; no credentials.
"""

import ast
import os
import re
import subprocess
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKER = os.environ.get("DOCKER", "docker").split()
IMAGE = re.search(
    r"image: (postgres:\S+)",
    (ROOT / "platform/postgres/docker-compose.yml").read_text(),
)[1]
MIGRATION = (ROOT / "platform/sql/028_phoenix_meta_reader.sql").read_text()
# Read the constants without importing the application and its dependencies.
SQL = {
    node.targets[0].id: ast.literal_eval(node.value)
    for node in ast.parse((ROOT / "app/hsguru_meta_slices.py").read_text()).body
    if isinstance(node, ast.Assign) and node.targets[0].id in {"INDEX_SQL", "ROWS_SQL"}
}
# Same definitions as the importer creates in production.
TABLES = """
CREATE SCHEMA phoenix_import;
CREATE TABLE phoenix_import.archetype_meta (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    archetype text NOT NULL,
    format text NOT NULL,
    winrate real, popularity real, popularity_games integer,
    turns real, duration real, climbing_speed real,
    url text NOT NULL,
    observed_on date NOT NULL,
    UNIQUE (archetype, format, url, observed_on)
);
CREATE TABLE phoenix_import.phoenix_meta_members (
    url text PRIMARY KEY,
    fetched_at timestamptz NOT NULL,
    members text[] NOT NULL
);
"""


def day(url, observed_on, **games):
    rows = ", ".join(
        f"('{name}', 'x', 51.239, 7.219, {count}, 8.1, 6.4, 1.2, '{url}', '{observed_on}')"
        for name, count in games.items()
    )
    return (
        "INSERT INTO phoenix_import.archetype_meta (archetype, format, winrate, popularity,"
        " popularity_games, turns, duration, climbing_speed, url, observed_on)"
        f" VALUES {rows};\n"
    )


def members(url, *names):
    return (
        "INSERT INTO phoenix_import.phoenix_meta_members VALUES"
        f" ('{url}', '2026-12-30 20:00+00', ARRAY[{', '.join(map(repr, names))}]::text[]);\n"
    )


class PhoenixMetaReader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        container = subprocess.check_output(
            [
                *DOCKER, "run", "--rm", "-d", "--network=none",
                "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                "--tmpfs", "/var/lib/postgresql/data", IMAGE,
            ],
            text=True,
            timeout=90,
        ).strip()  # fmt: skip
        cls.addClassCleanup(
            subprocess.run,
            [*DOCKER, "rm", "-fv", container],
            capture_output=True,
            timeout=30,
        )
        cls.cmd = [
            *DOCKER, "exec", "-i", container, "psql", "-h", "127.0.0.1",
            "-XqAt", "-U", "postgres", "-v", "ON_ERROR_STOP=1",
        ]  # fmt: skip
        for _ in range(60):
            # Only the final server accepts TCP; the init-phase one does not.
            if not subprocess.run(
                [*cls.cmd, "-c", "SELECT 1"], capture_output=True, check=False
            ).returncode:
                break
            time.sleep(1)
        else:
            raise RuntimeError("The isolated test database did not start")
        cls.sql(
            "CREATE ROLE hs_data_reader NOLOGIN; CREATE SCHEMA platform;"
            "CREATE TABLE platform.schema_migrations (version text PRIMARY KEY);"
        )

    @classmethod
    def sql(cls, sql, *, fail=False):
        result = subprocess.run(
            cls.cmd, input=sql, text=True, capture_output=True, timeout=60, check=False
        )
        if bool(result.returncode) != fail:
            raise AssertionError(result.stderr or "Unexpected success")
        return result.stderr if fail else result.stdout.strip()

    def setUp(self):
        self.sql("DROP SCHEMA IF EXISTS phoenix_import CASCADE;" + TABLES + MIGRATION)

    def rows(self, url):
        query = SQL["ROWS_SQL"].replace("%(url)s", f"'{url}'")
        self.assertNotIn("%(", query)
        output = self.sql(
            "SET ROLE hs_data_reader; SET default_transaction_read_only = on;" + query
        )
        return [line.split("|") for line in output.splitlines()]

    def test_reader_gets_the_latest_day_and_only_its_members(self):
        self.sql(
            day("one", "2026-12-29", Old=900, Both=800)
            + day("one", "2026-12-30", Both=70, Dropped=60, Alone=500)
            + members("one", "Alone", "Both")
            + day("other", "2026-12-31", Both=1)
            + members("other", "Both")
        )
        rows = self.rows("one")
        # fetched_at, members, archetype, winrate, popularity, games
        self.assertEqual(
            [row[1:6] for row in rows],
            [
                ["2", "Alone", "51.24", "7.22", "500"],
                ["2", "Both", "51.24", "7.22", "70"],
            ],
        )
        self.assertTrue(rows[0][0].startswith("2026-12-30 20:00"))

    def test_partly_written_day_shows_fewer_rows_than_members(self):
        self.sql(
            day("one", "2026-12-29", A=10, B=20)
            + day("one", "2026-12-30", A=30)
            + members("one", "A", "B")
        )
        self.assertEqual([row[1:3] for row in self.rows("one")], [["2", "A"]])

    def test_unknown_and_empty_slices_have_no_rows(self):
        self.sql(day("one", "2026-12-30", A=10) + members("one"))
        self.assertEqual(self.rows("one"), [])
        self.assertEqual(self.rows("absent"), [])
        self.assertEqual(
            self.sql("SET ROLE hs_data_reader;" + SQL["INDEX_SQL"]).split("|")[::2],
            ["one", "0"],
        )

    def test_reader_cannot_write(self):
        error = self.sql(
            "SET ROLE hs_data_reader; DELETE FROM phoenix_import.archetype_meta;",
            fail=True,
        )
        self.assertIn("permission denied", error)

    def test_grants_can_be_repeated_once_the_importer_creates_its_tables(self):
        self.sql("DROP SCHEMA phoenix_import CASCADE;" + MIGRATION + TABLES)
        denied = "SET ROLE hs_data_reader;" + SQL["INDEX_SQL"]
        self.assertIn("permission denied", self.sql(denied, fail=True))
        self.sql(MIGRATION)
        self.assertEqual(self.sql(denied), "")


if __name__ == "__main__":
    unittest.main()
