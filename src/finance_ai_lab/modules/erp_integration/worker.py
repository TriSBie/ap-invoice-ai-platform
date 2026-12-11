"""Standalone transactional ERP outbox dispatcher worker.

Usage:
    python -m finance_ai_lab.modules.erp_integration.worker --once
    python -m finance_ai_lab.modules.erp_integration.worker --interval 5 --batch-size 20
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import uuid
from pathlib import Path
from types import FrameType

from pydantic import TypeAdapter, ValidationError

from finance_ai_lab.core.config import ErpOutboxMaxAttempts, Settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.erp_integration.client import (
    ErpClient,
    HttpErpClient,
    SimulatedErpClient,
)
from finance_ai_lab.modules.erp_integration.repository import PostgresErpOutboxRepository
from finance_ai_lab.modules.erp_integration.service import ErpIntegrationService

logger = logging.getLogger("finance_ai_lab.erp_worker")

WORKER_ACTOR = ActorContext(actor_id="svc-erp-worker", role=ActorRole.ADMIN)


def _read_env_file_value(env_path: Path, key: str) -> str | None:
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


def _project_env_path() -> Path:
    # worker.py -> erp_integration -> modules -> finance_ai_lab -> src -> repository root
    return Path(__file__).resolve().parents[4] / ".env"


def resolve_database_url(cli_dsn: str | None) -> str:
    if cli_dsn and cli_dsn.strip():
        return cli_dsn.strip()
    env_dsn = os.environ.get("DATABASE_URL", "").strip()
    if env_dsn:
        return env_dsn
    dotenv_dsn = _read_env_file_value(_project_env_path(), "DATABASE_URL")
    if dotenv_dsn:
        return dotenv_dsn
    raise ValueError(
        "DATABASE_URL is not configured. Pass --dsn, set DATABASE_URL, or configure .env."
    )


def resolve_max_attempts(cli_max_attempts: int | None) -> int:
    """--max-attempts wins; else ERP_OUTBOX_MAX_ATTEMPTS (env, then .env); else Settings default.

    Same precedence as DATABASE_URL, and the same setting the API dispatch endpoint uses.
    """
    if cli_max_attempts is not None:
        return cli_max_attempts
    raw = os.environ.get("ERP_OUTBOX_MAX_ATTEMPTS", "").strip() or _read_env_file_value(
        _project_env_path(), "ERP_OUTBOX_MAX_ATTEMPTS"
    )
    if not raw:
        default: int = Settings.model_fields["erp_outbox_max_attempts"].default
        return default
    try:
        return TypeAdapter(ErpOutboxMaxAttempts).validate_python(raw)
    except ValidationError as exc:
        raise ValueError(f"Invalid ERP_OUTBOX_MAX_ATTEMPTS={raw!r}: must be 1..50") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Poll erp_outbox with SKIP LOCKED and dispatch approved AP invoices to ERP.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single dispatch cycle and exit.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=5.0,
        help="Polling interval in seconds when running continuously (default: 5.0).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=20,
        help="Maximum outbox rows claimed per poll cycle (default: 20).",
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=None,
        help=(
            "Maximum delivery attempts before stopping automatic retries "
            "(default: ERP_OUTBOX_MAX_ATTEMPTS, else 5)."
        ),
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="PostgreSQL connection URL (overrides DATABASE_URL and .env).",
    )
    parser.add_argument(
        "--erp-endpoint",
        default=None,
        help="Optional HTTP ERP endpoint URL; defaults to SimulatedErpClient when omitted.",
    )
    return parser


def run_worker(
    *,
    dsn: str,
    once: bool = False,
    interval_seconds: float = 5.0,
    batch_size: int = 20,
    max_attempts: int = 5,
    erp_client: ErpClient | None = None,
) -> int:
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: FrameType | None) -> None:
        logger.info("Received signal %s; shutting down ERP outbox worker gracefully", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    db = Database(dsn)
    db.open()
    exit_code = 0
    try:
        service = ErpIntegrationService(
            repo=PostgresErpOutboxRepository(db),
            erp_client=erp_client or SimulatedErpClient(),
            max_attempts=max_attempts,
        )
        while not stop_event.is_set():
            cycle_request_id = f"worker-{uuid.uuid4().hex[:12]}"
            try:
                result = service.dispatch_pending_batch(
                    limit=batch_size,
                    actor=WORKER_ACTOR,
                    request_id=cycle_request_id,
                )
                logger.info(
                    "ERP outbox cycle request_id=%s claimed=%d sent=%d failed=%d",
                    cycle_request_id,
                    result.claimed,
                    result.sent,
                    result.failed,
                )
            except Exception:
                logger.exception(
                    "ERP outbox cycle failed request_id=%s; will retry on next poll",
                    cycle_request_id,
                )
                if once:
                    exit_code = 1
                    break
            if once:
                break
            stop_event.wait(timeout=max(0.1, interval_seconds))
    finally:
        db.close()

    return exit_code


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = build_parser().parse_args(argv)

    try:
        dsn = resolve_database_url(args.dsn)
        max_attempts = resolve_max_attempts(args.max_attempts)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    client: ErpClient = (
        HttpErpClient(endpoint_url=args.erp_endpoint) if args.erp_endpoint else SimulatedErpClient()
    )
    try:
        return run_worker(
            dsn=dsn,
            once=args.once,
            interval_seconds=args.interval,
            batch_size=args.batch_size,
            max_attempts=max_attempts,
            erp_client=client,
        )
    finally:
        if isinstance(client, HttpErpClient):
            client.close()


if __name__ == "__main__":
    sys.exit(main())
