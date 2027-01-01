"""PostgreSQL connection for parser repositories using the DB-API qmark convention."""

from __future__ import annotations

import atexit
import os
import re
import threading
from collections.abc import Mapping

import psycopg
from psycopg.pq import TransactionStatus
from psycopg_pool import ConnectionPool


def uses_postgres() -> bool:
    backend = os.getenv("HS_PRODUCT_BACKEND", "sqlite")
    if backend not in ("sqlite", "postgres"):
        raise RuntimeError("Unknown HS_PRODUCT_BACKEND")
    return backend == "postgres"


def _rows(cursor):
    names = tuple(c.name for c in cursor.description or ())

    class Row(tuple):
        def keys(self):
            return names

        def __getitem__(self, key):
            return super().__getitem__(
                names.index(key) if isinstance(key, str) else key
            )

    return Row


def _statement(query, named=False):
    # Only application SQL templates pass through here. Values are always bound by psycopg.
    query = query.replace("temp.", "pg_temp.").replace(" LIKE ", " ILIKE ")
    query = query.replace("%", "%%")
    if named:
        return re.sub(r"(?<!:):([a-zA-Z_]\w*)", r"%(\1)s", query)
    return query.replace("?", "%s")


_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_pool_key: tuple[int, str] | None = None


def _product_pool(dsn: str) -> ConnectionPool:
    global _pool, _pool_key
    key = (os.getpid(), dsn)
    with _pool_lock:
        if _pool is not None and _pool_key == key:
            return _pool
        previous = _pool
        # Reject malformed configuration before background workers start.
        psycopg.conninfo.conninfo_to_dict(dsn)
        pool = ConnectionPool(
            dsn,
            min_size=0,
            max_size=8,
            timeout=5,
            open=False,
            kwargs={
                "autocommit": True,
                "row_factory": _rows,
                "connect_timeout": 5,
                "prepare_threshold": None,  # DISCARD ALL clears prepared statements.
                "options": "-c search_path=product,pg_catalog -c lock_timeout=15000 -c timezone=UTC",
            },
        )
        pool.open()
        if previous is not None and _pool_key and _pool_key[0] == key[0]:
            previous.close()
        _pool, _pool_key = pool, key
        return pool


def close_product_pool() -> None:
    global _pool, _pool_key
    with _pool_lock:
        if _pool is not None and _pool_key and _pool_key[0] == os.getpid():
            _pool.close()
        _pool = _pool_key = None


atexit.register(close_product_pool)


class ProductConnection:
    """Keep transaction ownership with the repositories, including explicit read snapshots."""

    def __init__(self):
        dsn = os.getenv("HS_PRODUCT_DATABASE_URL")
        if not dsn:
            raise RuntimeError("Missing HS_PRODUCT_DATABASE_URL")
        self.transactions = []
        self._raw: psycopg.Connection | None = None
        try:
            self._pool = _product_pool(dsn)
            self._raw = self._pool.getconn()
            if not self.raw.execute(
                "SELECT ready FROM product.cutover WHERE ready"
            ).fetchone():
                raise RuntimeError("PostgreSQL product migration is incomplete")
        except Exception:  # noqa: BLE001 - never include connection details in the error
            self.close()
            raise RuntimeError(
                "PostgreSQL product database unavailable or not migrated"
            ) from None

    @property
    def raw(self) -> psycopg.Connection:
        if self._raw is None:
            raise psycopg.InterfaceError("Product connection is closed")
        return self._raw

    @property
    def in_transaction(self):
        return self.raw.info.transaction_status != TransactionStatus.IDLE

    def __enter__(self):
        transaction = self.raw.transaction()
        transaction.__enter__()
        self.transactions.append(transaction)
        return self

    def __exit__(self, *exc):
        return self.transactions.pop().__exit__(*exc)

    def close(self):
        raw, self._raw = self._raw, None
        if raw is None:
            return
        try:
            if raw.info.transaction_status != TransactionStatus.IDLE:
                raw.rollback()
            # Never carry session settings, advisory locks or temp tables
            # from a parser job into another checkout.
            raw.execute("DISCARD ALL")
        except psycopg.Error:
            raw.close()
        finally:
            self._pool.putconn(raw)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def execute(self, query, params=()):
        if query == "BEGIN":
            return self.raw.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if query == "BEGIN IMMEDIATE":
            if not self.in_transaction:
                raise RuntimeError("Writer lock requires an active transaction")
            return self.raw.execute("SELECT pg_advisory_xact_lock(526270181)")
        return self.raw.execute(_statement(query, isinstance(params, Mapping)), params)

    def executemany(self, query, rows):
        cursor = self.raw.cursor()
        cursor.executemany(_statement(query), rows)
        return cursor
