"""Bind a multi-query read to one PostgreSQL snapshot for the duration of a resolver."""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from functools import wraps

_scope = ContextVar("repository_snapshot", default=None)


def snapshot_read(method):
    @wraps(method)
    async def read(*args, **kwargs):
        if _scope.get() is not None:
            return await method(*args, **kwargs)
        async with AsyncExitStack() as stack:
            token = _scope.set((stack, {}))
            try:
                return await method(*args, **kwargs)
            finally:
                _scope.reset(token)

    return read


@asynccontextmanager
async def read_connection(pool):
    scope = _scope.get()
    if scope is None:
        async with pool.connection() as conn:
            yield conn
        return
    stack, connections = scope
    if pool not in connections:
        conn = await stack.enter_async_context(pool.connection())
        await stack.enter_async_context(conn.transaction())
        await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connections[pool] = conn
    yield connections[pool]
