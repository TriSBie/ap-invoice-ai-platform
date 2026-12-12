from concurrent.futures import ThreadPoolExecutor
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


CONC_VERSION = "902_migrate_probe_conc1"


def test_concurrent_runners_apply_each_migration_once(tmp_path: Path) -> None:
    """Two apply_migrations racing on one DB must not double-apply a file.

    The session advisory lock serializes the runners: one applies the probe
    migration, the other then sees the version row and skips it. Without the
    lock both would execute CREATE TABLE concurrently and one would fail.
    """
    try:
        psycopg.connect(TEST_DSN, connect_timeout=3).close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")

    _cleanup()
    (tmp_path / f"{CONC_VERSION}.sql").write_text(
        f"CREATE TABLE {PROBE_TABLE} (id INT PRIMARY KEY); INSERT INTO {PROBE_TABLE} VALUES (1);",  # noqa: S608 - fixed probe identifiers, test fixture
        encoding="utf-8",
    )
    apply_migrations = _load_apply_migrations()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(apply_migrations, TEST_DSN, tmp_path) for _ in range(2)]
            results = [future.result(timeout=120) for future in futures]

        applied = [version for _backfilled, newly in results for version in newly]
        assert applied.count(CONC_VERSION) == 1

        with psycopg.connect(TEST_DSN) as conn:
            versions = {
                str(row[0])
                for row in conn.execute(
                    "SELECT version FROM schema_migrations WHERE version = %s",
                    (CONC_VERSION,),
                ).fetchall()
            }
            rows = conn.execute(f"SELECT count(*) FROM {PROBE_TABLE}").fetchone()  # noqa: S608 - fixed probe table constant
        assert versions == {CONC_VERSION}
        assert rows is not None and rows[0] == 1
    finally:
        with psycopg.connect(TEST_DSN, autocommit=True) as conn:
            conn.execute(f"DROP TABLE IF EXISTS {PROBE_TABLE}")
            conn.execute("DELETE FROM schema_migrations WHERE version = %s", (CONC_VERSION,))
