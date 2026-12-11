"""Dedicated, disposable PostgreSQL database for integration tests.

Integration tests used to share the developer database, so demo data could exhaust the
seeded PO budget and make tests fail. Each pytest session now drops and recreates a database
whose name must end in `_test`, then applies `migrations/` with the project's own runner.

Override the target with `FINANCE_AI_LAB_TEST_DSN` (e.g. one database per parallel worktree).
"""

import importlib.util
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_DSN = os.environ.get(
    "FINANCE_AI_LAB_TEST_DSN",
    "postgresql://finance_app:finance_dev_password@127.0.0.1:5439/finance_ai_lab_test",
)

ApplyMigrations = Callable[[str, Path], tuple[list[str], list[str]]]


def allow_audit_purge(conn: psycopg.Connection[Any]) -> None:
    """Lets the current transaction DELETE `approval_logs` rows (migration 008 escape hatch).

    Test cleanup only: application code must never set `finance_ai_lab.allow_audit_purge`.
    Call it inside the same transaction as the DELETE; `SET LOCAL` ends with that transaction.
    """
    conn.execute("SET LOCAL finance_ai_lab.allow_audit_purge = 'on'")


def _load_apply_migrations() -> ApplyMigrations:
    spec = importlib.util.spec_from_file_location(
        "finance_ai_lab_migrate", PROJECT_ROOT / "scripts" / "migrate.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load scripts/migrate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    apply_migrations: ApplyMigrations = module.apply_migrations
    return apply_migrations


def recreate_test_database(dsn: str = TEST_DSN) -> bool:
    """Drops, recreates and migrates the test database. Returns False if Postgres is down."""
    db_name = str(conninfo_to_dict(dsn).get("dbname", ""))
    if not db_name.endswith("_test"):
        # Safety net: never drop a database that is not explicitly a test database.
        raise RuntimeError(f"Refusing to recreate database {db_name!r}: name must end in '_test'")

    admin_dsn = make_conninfo(dsn, dbname="postgres", connect_timeout=3)
    try:
        admin = psycopg.connect(admin_dsn, autocommit=True)
    except psycopg.OperationalError:
        return False
    with admin:
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name))
        )
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))

    _load_apply_migrations()(dsn, PROJECT_ROOT / "migrations")
    return True
