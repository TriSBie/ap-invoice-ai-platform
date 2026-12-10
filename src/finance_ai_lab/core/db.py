from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from finance_ai_lab.core.exceptions import ConflictError, ServiceUnavailableError


class Database:
    """Thin sync PostgreSQL connection pool wrapper (psycopg v3).

    Designed for FastAPI `def` endpoints (executed in AnyIO threadpool),
    keeping connection pool lifecycles explicit via FastAPI lifespan.
    """

    def __init__(
        self,
        dsn: str,
        *,
        lock_timeout_ms: int = 3000,
        statement_timeout_ms: int = 10000,
        min_size: int = 2,
        max_size: int = 20,
    ) -> None:
        self._dsn = dsn
        self._lock_timeout_ms = lock_timeout_ms
        self._statement_timeout_ms = statement_timeout_ms
        self._pool: ConnectionPool[psycopg.Connection[dict[str, Any]]] = ConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            open=False,
            kwargs={
                "row_factory": dict_row,
                "options": f"-c statement_timeout={statement_timeout_ms}",
            },
        )

    def open(self) -> None:
        self._pool.open(wait=True)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        try:
            with self._pool.connection() as conn:
                yield conn
        except psycopg.errors.LockNotAvailable as exc:
            raise ConflictError(
                code="DB_LOCK_TIMEOUT",
                message="Database row is temporarily locked by another request; please retry",
            ) from exc
        except psycopg.errors.QueryCanceled as exc:
            raise ServiceUnavailableError(
                code="DB_STATEMENT_TIMEOUT",
                message="Database query exceeded statement timeout; please retry",
            ) from exc

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        """Single atomic DB transaction with parameterized per-tx lock & statement timeouts."""
        try:
            with self._pool.connection() as conn, conn.transaction():
                # set_config(..., true) scopes timeouts strictly to this transaction (no f-string).
                conn.execute(
                    "SELECT set_config('lock_timeout', %s, true), "
                    "set_config('statement_timeout', %s, true)",
                    (f"{self._lock_timeout_ms}ms", f"{self._statement_timeout_ms}ms"),
                )
                yield conn
        except psycopg.errors.LockNotAvailable as exc:
            raise ConflictError(
                code="DB_LOCK_TIMEOUT",
                message="Database row is temporarily locked by another request; please retry",
            ) from exc
        except psycopg.errors.QueryCanceled as exc:
            raise ServiceUnavailableError(
                code="DB_STATEMENT_TIMEOUT",
                message="Database query exceeded statement timeout; please retry",
            ) from exc


def require_database(db: Database | None) -> Database:
    if db is None:
        raise ServiceUnavailableError(
            code="DATABASE_NOT_CONFIGURED",
            message="DATABASE_URL is not configured for persistence endpoints",
        )
    return db
