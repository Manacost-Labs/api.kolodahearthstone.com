from __future__ import annotations

import os
import pathlib
import shutil
import sys
import tempfile

import pytest

# Make `app` importable when pytest is run from any cwd (repo root layout).
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# Collection imports can initialize storage-backed modules before fixtures run.
# Give every pytest session an isolated data root up front so tests never read or
# write production parser state from /var/lib/hs-data-api.
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="hs-data-api-tests-")
os.environ["HS_API_DATA_DIR"] = _TEST_DATA_DIR
os.environ["PYTHON_ENV"] = "test"

# A git hook (pre-push runs `make check`) started from a linked worktree inherits GIT_DIR and friends.
# Tests that build their own repositories would then write to the real one: its index and `core.bare`.
for _name in [name for name in os.environ if name.startswith("GIT_")]:
    del os.environ[_name]


def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
    shutil.rmtree(_TEST_DATA_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _fresh_public_cache_revisions():  # type: ignore[no-untyped-def]
    """Tests replace dataset readers; a memoized revision must not leak between them.

    Only a loaded module can hold revisions: minimal jobs run without starlette.
    """
    _clear_public_cache_revisions()
    yield
    _clear_public_cache_revisions()


def _clear_public_cache_revisions() -> None:
    module = sys.modules.get("app.public_cache")
    if module is not None:
        module._FETCHED_AT.clear()
