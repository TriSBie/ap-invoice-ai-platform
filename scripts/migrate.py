"""Idempotent PostgreSQL migration runner for finance-ai-lab.

Usage:
    python scripts/migrate.py
    python scripts/migrate.py --dsn postgresql://user:pass@localhost:5439/finance_ai_lab
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg

LEGACY_INIT_VERSION = "001_init_finance"
LEGACY_SEED_VERSION = "002_seed_po_grn"
LEGACY_SEED_PO_NUMBER = "PO-PEB-2026-001"


def _read_env_file_value(env_path: Path, key: str) -> str | None:
    """Minimal .env parser so migrations work without extra dependencies or full Settings."""
    if not env_path.is_file():
        return None
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() != key:
            continue
        value = v.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        return value.strip() or None
    return None


def resolve_dsn(cli_dsn: str | None, project_root: Path) -> str:
    """Resolve PostgreSQL DSN in priority order: --dsn -> DATABASE_URL -> .env."""
    if cli_dsn and cli_dsn.strip():
        return cli_dsn.strip()
    env_dsn = os.environ.get("DATABASE_URL", "").strip()
    if env_dsn:
        return env_dsn
    dotenv_dsn = _read_env_file_value(project_root / ".env", "DATABASE_URL")
    if dotenv_dsn:
        return dotenv_dsn
    raise ValueError(
        "PostgreSQL DSN not configured. Pass --dsn, set DATABASE_URL, or add DATABASE_URL to .env."
    )


def ensure_schema_migrations(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version VARCHAR(64) PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )


def backfill_legacy_migrations(conn: psycopg.Connection[tuple[object, ...]]) -> list[str]:
    """Detect pre-runner schema/seed state and record legacy versions idempotently."""
    backfilled: list[str] = []

    table_row = conn.execute("SELECT to_regclass('purchase_orders') IS NOT NULL").fetchone()
    has_purchase_orders = bool(table_row and table_row[0])
    if not has_purchase_orders:
        return backfilled

    init_cur = conn.execute(
        "INSERT INTO schema_migrations (version) VALUES (%s) ON CONFLICT (version) DO NOTHING",
        (LEGACY_INIT_VERSION,),
    )
    if init_cur.rowcount > 0:
        backfilled.append(LEGACY_INIT_VERSION)

    seed_row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM purchase_orders WHERE po_number = %s)",
        (LEGACY_SEED_PO_NUMBER,),
    ).fetchone()
    if seed_row and seed_row[0]:
        seed_cur = conn.execute(
            "INSERT INTO schema_migrations (version) VALUES (%s) ON CONFLICT (version) DO NOTHING",
            (LEGACY_SEED_VERSION,),
        )
        if seed_cur.rowcount > 0:
            backfilled.append(LEGACY_SEED_VERSION)

    return backfilled


def _apply_migrations_inner(dsn: str, migrations_dir: Path) -> tuple[list[str], list[str]]:
    """Apply all pending *.sql migrations sorted by filename.

    Returns (backfilled_versions, newly_applied_versions).
    """
    if not migrations_dir.is_dir():
        raise FileNotFoundError(f"Migrations directory does not exist: {migrations_dir}")

    sql_files = sorted(migrations_dir.glob("*.sql"), key=lambda path: path.name)

    with psycopg.connect(dsn) as conn:
        with conn.transaction():
            ensure_schema_migrations(conn)
            backfilled = backfill_legacy_migrations(conn)

        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        applied_versions: set[str] = {str(row[0]) for row in rows}
        # The SELECT opened an implicit transaction; without this commit every per-file
        # `conn.transaction()` below would only be a SAVEPOINT inside it, and one failing
        # file would roll back the files applied before it in the same run.
        conn.commit()
        newly_applied: list[str] = []

        for sql_file in sql_files:
            version = sql_file.stem
            if version in applied_versions:
                continue

            sql_bytes = sql_file.read_text(encoding="utf-8-sig").encode("utf-8")
            with conn.transaction():
                if sql_bytes.strip():
                    conn.execute(sql_bytes)
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s) "
                    "ON CONFLICT (version) DO NOTHING",
                    (version,),
                )

            applied_versions.add(version)
            newly_applied.append(version)

    return backfilled, newly_applied


# Two-int advisory lock key identifying the migration runner as a whole.
_MIGRATION_LOCK_NAMESPACE = 727_001
_MIGRATION_LOCK_ID = 1


def apply_migrations(dsn: str, migrations_dir: Path) -> tuple[list[str], list[str]]:
    """Apply pending migrations serialized across concurrent runners.

    A session-level advisory lock on a dedicated autocommit connection is
    held for the whole run, so two deploy pipelines (or a Job replay racing a
    manual run) can never execute the same DDL concurrently. The loser waits,
    then sees the winner's versions in schema_migrations and skips them. The
    lock is released explicitly and also by the session ending.
    """
    with psycopg.connect(dsn, autocommit=True) as lock_conn:
        lock_conn.execute(
            "SELECT pg_advisory_lock(%s, %s)",
            (_MIGRATION_LOCK_NAMESPACE, _MIGRATION_LOCK_ID),
        )
        try:
            return _apply_migrations_inner(dsn, migrations_dir)
        finally:
            lock_conn.execute(
                "SELECT pg_advisory_unlock(%s, %s)",
                (_MIGRATION_LOCK_NAMESPACE, _MIGRATION_LOCK_ID),
            )


def build_parser(default_migrations_dir: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Apply idempotent SQL migrations to PostgreSQL and track in schema_migrations."
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="PostgreSQL connection string (overrides DATABASE_URL and .env).",
    )
    parser.add_argument(
        "--migrations-dir",
        type=Path,
        default=default_migrations_dir,
        help=f"Directory containing ordered *.sql files (default: {default_migrations_dir}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    project_root = Path(__file__).resolve().parent.parent
    parser = build_parser(project_root / "migrations")
    args = parser.parse_args(argv)

    try:
        dsn = resolve_dsn(args.dsn, project_root)
        backfilled, newly_applied = apply_migrations(dsn, args.migrations_dir)
    except (ValueError, FileNotFoundError, psycopg.Error) as exc:
        print(f"[migrate] ERROR: {exc}", file=sys.stderr)
        return 1

    for version in backfilled:
        print(f"[migrate] BACKFILLED legacy migration: {version}")
    for version in newly_applied:
        print(f"[migrate] APPLIED migration: {version}")
    if not backfilled and not newly_applied:
        print("[migrate] Up to date (no pending migrations).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
