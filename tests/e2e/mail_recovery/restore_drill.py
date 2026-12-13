"""K1 backup/restore drill (disposable): pg_dump the dev lab DB, restore it
into a fresh ephemeral PostgreSQL, and prove the restored state matches.

Safety properties:
- The source dump is taken with pg_dump inside the dev postgres container
  (read-only snapshot; no writes to the dev database).
- The restore target is a brand-new ephemeral container with its own volume
  and an ephemeral password; nothing connects the dev API/worker to it.
- After comparison the restore container is removed. The dump file is kept
  under runs/restore-<id>/ (gitignored) for inspection.
- No secret values are printed; the report records counts and hashes only.

Run from the repo root:
    .\\.venv\\Scripts\\python.exe tests/e2e/mail_recovery/restore_drill.py
"""

import json
import secrets
import shlex
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RUNS_DIR = Path(__file__).resolve().parent / "runs"
DEV_PG_CONTAINER = "finance-ai-lab-pg"
DEV_DB = "finance_ai_lab"
RESTORE_DB = "finance_ai_lab_restore_test"
PG_IMAGE = "postgres:16-alpine"

COMPARE_SQL = """
SELECT 'migrations', count(*), max(version) FROM schema_migrations
UNION ALL SELECT 'invoices', count(*), '' FROM invoices
UNION ALL SELECT 'inv_' || currency, count(*), COALESCE(sum(declared_total),0)::text
  FROM invoices GROUP BY currency
UNION ALL SELECT 'approval_logs', count(*), '' FROM approval_logs
UNION ALL SELECT 'outbox_' || status, count(*), '' FROM erp_outbox GROUP BY status
UNION ALL SELECT 'extractions', count(*), '' FROM ai_extractions
UNION ALL SELECT 'approved_no_outbox', count(*), ''
  FROM invoices i WHERE i.status='APPROVED'
    AND NOT EXISTS (SELECT 1 FROM erp_outbox o
                    WHERE o.aggregate_type='INVOICE' AND o.aggregate_id=i.id)
UNION ALL SELECT 'sent_not_posted', count(*), ''
  FROM erp_outbox o JOIN invoices i ON i.id=o.aggregate_id
  WHERE o.status='SENT' AND i.status<>'POSTED_TO_ERP' ORDER BY 1;
"""


def run_cmd(args: list[str], timeout: int = 300, input_text: str | None = None) -> str:
    proc = subprocess.run(  # noqa: S603 - argv built only by this harness
        args, capture_output=True, text=True, timeout=timeout, input=input_text, check=False
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed rc={proc.returncode}: {args[0]} {args[1] if len(args) > 1 else ''} "
            f"... {(proc.stdout + proc.stderr)[-1500:]}"
        )
    return (proc.stdout or "") + (proc.stderr or "")


def psql(container: str, user: str, db: str, sql: str) -> str:
    return run_cmd(
        [
            "docker",
            "exec",
            "-i",
            container,
            "sh",
            "-c",
            f'psql -U {user} -d {db} -At -F "|" -v ON_ERROR_STOP=1',
        ],
        timeout=120,
        input_text=sql,
    ).strip()


def capture_dump(
    container: str, user: str, db: str, target: Path, *, test_write: bool = False
) -> str:
    """Hold the exporter transaction open until pg_dump imports its snapshot."""
    if test_write and not db.endswith("_test"):
        raise ValueError("concurrent-write probe requires a disposable *_test database")
    name = f"/tmp/drill-{secrets.token_hex(16)}.dump"  # noqa: S108 - random container-local path
    args = shlex.join(["-U", user, "-d", db])
    # A second connection commits after export but before dump, only in the regression.
    probe_sql = "INSERT INTO schema_migrations(version) VALUES ('probe')"
    writer = f"\\! psql {args} -c {shlex.quote(probe_sql)} >/dev/null" if test_write else ""
    commands = f"""BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT pg_export_snapshot() AS snap \\gset
\\setenv DRILL_SNAP :snap
{COMPARE_SQL}
{writer}
\\! pg_dump {args} --snapshot="$DRILL_SNAP" -Fc -f {name}.partial && mv {name}.partial {name}
COMMIT;
"""
    try:
        # Keep LF intact: Windows text-mode stdin appends CR to psql's shell lines.
        proc = subprocess.run(  # noqa: S603 - fixed docker exec, generated snapshot script
            [  # noqa: S607 - docker CLI on harness PATH
                "docker",
                "exec",
                "-i",
                container,
                "psql",
                "-XqAt",
                "-F",
                "|",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                user,
                "-d",
                db,
            ],
            input=commands.encode(),
            capture_output=True,
            timeout=300,
            check=True,
        )
        snapshot = proc.stdout.decode().strip()
        # Only a completed dump was renamed; cp fails closed on shell-command failure.
        try:
            run_cmd(["docker", "cp", f"{container}:{name}", str(target)])
        except RuntimeError as exc:
            raise RuntimeError(f"dump incomplete: {snapshot[-1000:]}") from exc
        return snapshot
    finally:
        run_cmd(["docker", "exec", container, "rm", "-f", name, name + ".partial"])


def main() -> int:
    started = datetime.now(UTC)
    run_id = started.strftime("%Y%m%dT%H%M%SZ")
    run_dir = RUNS_DIR / f"restore-{run_id}"
    run_dir.mkdir(parents=True, exist_ok=True)
    container = f"mailrec-restore-{run_id.lower()}"
    password = secrets.token_urlsafe(24)
    report: dict[str, object] = {"run_id": run_id, "started_at": started.isoformat()}

    try:
        print("[1/6] snapshot counts from source DB")
        dump_host = run_dir / "backup.dump"
        source_snapshot = capture_dump(DEV_PG_CONTAINER, "finance_app", DEV_DB, dump_host)
        report["source_snapshot"] = source_snapshot

        print("[2/6] pg_dump (inside dev pg container, read-only snapshot)")
        dump_bytes = dump_host.stat().st_size
        print(f"      dump size: {dump_bytes} bytes")

        print("[3/6] start ephemeral restore postgres")
        run_cmd(
            [
                "docker",
                "run",
                "-d",
                "--name",
                container,
                "-e",
                f"POSTGRES_PASSWORD={password}",
                "-e",
                f"POSTGRES_DB={RESTORE_DB}",
                "-p",
                "127.0.0.1::5432",
                PG_IMAGE,
            ],
            timeout=180,
        )
        port_line = run_cmd(["docker", "port", container, "5432"], timeout=60).strip()
        restore_port = int(port_line.rsplit(":", 1)[-1])
        deadline = time.time() + 180
        while True:
            proc = subprocess.run(  # noqa: S603 - fixed docker exec argv
                [  # noqa: S607 - "docker" resolved via PATH on the harness host
                    "docker",
                    "exec",
                    container,
                    "sh",
                    "-c",
                    'pg_isready -U postgres -d "$POSTGRES_DB"',
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0:
                break
            if time.time() > deadline:
                raise RuntimeError("restore postgres did not become ready")
            time.sleep(2)

        print("[4/6] pg_restore into disposable DB")
        run_cmd(["docker", "cp", str(dump_host), f"{container}:/tmp/backup.dump"], timeout=120)
        restore_log = run_cmd(
            [
                "docker",
                "exec",
                container,
                "sh",
                "-c",
                f"pg_restore -U postgres -d {RESTORE_DB} --no-owner "
                f"--no-privileges /tmp/backup.dump",
            ],
            timeout=600,
        )
        report["pg_restore_output_tail"] = restore_log[-500:]

        print("[5/6] migrate check on restored DB (expect: Up to date)")
        dsn = f"postgresql://postgres:{password}@127.0.0.1:{restore_port}/{RESTORE_DB}"
        venv_py = str(ROOT / ".venv" / "Scripts" / "python.exe")
        migrate_out = run_cmd(
            [venv_py, str(ROOT / "scripts" / "migrate.py"), "--dsn", dsn],
            timeout=300,
        )
        report["migrate_output"] = migrate_out.strip()[-500:]
        if "Up to date" not in migrate_out:
            raise RuntimeError(
                f"migrate on restored DB did not report up-to-date: {migrate_out[-500:]}"
            )

        print("[6/6] compare restored snapshot vs source")
        restored_snapshot = psql(container, "postgres", RESTORE_DB, COMPARE_SQL)
        report["restored_snapshot"] = restored_snapshot
        match = source_snapshot == restored_snapshot
        report["snapshots_match"] = match
        print("source snapshot:")
        print(source_snapshot)
        print("restored snapshot:")
        print(restored_snapshot)
        print(f"SNAPSHOTS MATCH: {match}")
        exit_code = 0 if match else 1
    except Exception as exc:  # harness top-level: record, clean up, exit nonzero
        report["error"] = str(exc)
        print(f"BLOCKER: {exc}")
        exit_code = 1
    finally:
        run_cmd(["docker", "rm", "-f", container], timeout=120)
        report["finished_at"] = datetime.now(UTC).isoformat()
        rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        (run_dir / "report.json").write_text(
            rendered.replace(password, "***") if password else rendered, encoding="utf-8"
        )
        # The DSN password used above was ephemeral and died with the container;
        # scrub any accidental occurrence from persisted text.
        print(f"report: {run_dir / 'report.json'}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
