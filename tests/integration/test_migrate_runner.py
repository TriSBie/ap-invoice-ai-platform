from pathlib import Path

import psycopg
import pytest

from db_support import TEST_DSN, _load_apply_migrations

PROBE_TABLE = "zz_migrate_probe"
OK_VERSION = "900_migrate_probe_ok"
BAD_VERSION = "901_migrate_probe_bad"


def _cleanup() -> None:
    with psycopg.connect(TEST_DSN, autocommit=True) as conn:
        conn.execute(f"DROP TABLE IF EXISTS {PROBE_TABLE}")
        conn.execute(
            "DELETE FROM schema_migrations WHERE version IN (%s, %s)", (OK_VERSION, BAD_VERSION)
        )


def test_failed_migration_keeps_earlier_files_of_the_same_run(tmp_path: Path) -> None:
    """Regression: the first SELECT opened an implicit transaction, so each per-file
    `conn.transaction()` was only a SAVEPOINT and one failing file rolled back every file
    applied earlier in the same run. Each file must commit on its own.
    """
    try:
        psycopg.connect(TEST_DSN, connect_timeout=3).close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")

    _cleanup()
    (tmp_path / f"{OK_VERSION}.sql").write_text(
        f"CREATE TABLE {PROBE_TABLE} (id INT);", encoding="utf-8"
    )
    (tmp_path / f"{BAD_VERSION}.sql").write_text("SELECT 1 / 0;", encoding="utf-8")
    apply_migrations = _load_apply_migrations()
    try:
        with pytest.raises(psycopg.errors.DivisionByZero):
            apply_migrations(TEST_DSN, tmp_path)

        with psycopg.connect(TEST_DSN) as conn:
            versions = {
                str(row[0])
                for row in conn.execute(
                    "SELECT version FROM schema_migrations WHERE version IN (%s, %s)",
                    (OK_VERSION, BAD_VERSION),
                ).fetchall()
            }
            table = conn.execute("SELECT to_regclass(%s)", (PROBE_TABLE,)).fetchone()
        assert versions == {OK_VERSION}
        assert table is not None and table[0] is not None
    finally:
        _cleanup()
