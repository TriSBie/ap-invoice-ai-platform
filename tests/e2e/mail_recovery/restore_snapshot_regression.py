"""Exercise the actual snapshot/dump path against two throwaway databases only."""

import secrets
import tempfile
import time
from pathlib import Path

from restore_drill import COMPARE_SQL, PG_IMAGE, ROOT, capture_dump, psql, run_cmd


def main() -> None:
    container = run_cmd(
        [
            "docker",
            "run",
            "-d",
            "--network",
            "none",
            "--tmpfs",
            "/var/lib/postgresql/data",
            "-e",
            f"POSTGRES_PASSWORD={secrets.token_hex(24)}",
            PG_IMAGE,
        ]
    ).strip()
    try:
        for _ in range(60):
            try:
                run_cmd(["docker", "exec", container, "pg_isready", "-h", "127.0.0.1"])
                break
            except RuntimeError:
                time.sleep(1)
        source, target = "snapshot_src_test", "snapshot_dest_test"
        for db in (source, target):
            run_cmd(["docker", "exec", container, "createdb", "-U", "postgres", db])
        for migration in sorted((ROOT / "migrations").glob("*.sql")):
            psql(container, "postgres", source, migration.read_text(encoding="utf-8-sig"))
        with tempfile.TemporaryDirectory() as temp:
            dump = Path(temp) / "snapshot.dump"
            before = capture_dump(container, "postgres", source, dump, test_write=True)
            run_cmd(["docker", "cp", str(dump), f"{container}:/snapshot.dump"])
            run_cmd(
                [
                    "docker",
                    "exec",
                    container,
                    "pg_restore",
                    "--exit-on-error",
                    "-U",
                    "postgres",
                    "-d",
                    target,
                    "/snapshot.dump",
                ]
            )
        live = psql(container, "postgres", source, COMPARE_SQL)
        restored = psql(container, "postgres", target, COMPARE_SQL)
        if live == before or restored != before:
            raise RuntimeError("writer did not commit, or restored aggregates differ from snapshot")
        print("PASS: concurrent commit visible on live source, absent from restored snapshot.")
    finally:
        run_cmd(["docker", "rm", "-fv", container])


if __name__ == "__main__":
    main()
