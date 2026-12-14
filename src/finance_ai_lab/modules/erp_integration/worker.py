"""Standalone transactional ERP outbox dispatcher worker.

Usage:
    python -m finance_ai_lab.modules.erp_integration.worker --once
    python -m finance_ai_lab.modules.erp_integration.worker --interval 5 --batch-size 20
"""

from __future__ import annotations

import argparse
import logging
import os
import select
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from types import FrameType
from typing import Any

import psycopg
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

NOTIFY_CHANNEL = "erp_outbox_pending"
# Sleep slices for the listener wait: short enough that SIGINT/SIGTERM (which only
# set the stop event) is honoured promptly even during a long poll interval.
_LISTENER_SELECT_SLICE_SECONDS = 1.0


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


def resolve_concurrency(cli_concurrency: int | None) -> int:
    """--concurrency wins; else ERP_DISPATCH_CONCURRENCY (env, then .env); else 1.

    Same precedence as DATABASE_URL / ERP_OUTBOX_MAX_ATTEMPTS. Invalid values
    (0, negative, non-numeric) fail instead of silently falling back to 1.
    """
    if cli_concurrency is not None:
        if cli_concurrency < 1:
            raise ValueError(f"Invalid --concurrency={cli_concurrency}: must be >= 1")
        return cli_concurrency
    raw = os.environ.get("ERP_DISPATCH_CONCURRENCY", "").strip() or _read_env_file_value(
        _project_env_path(), "ERP_DISPATCH_CONCURRENCY"
    )
    if not raw:
        return 1
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid ERP_DISPATCH_CONCURRENCY={raw!r}: must be >= 1") from exc
    if value < 1:
        raise ValueError(f"Invalid ERP_DISPATCH_CONCURRENCY={raw!r}: must be >= 1")
    return value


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
        "--concurrency",
        type=int,
        default=None,
        help=(
            "Maximum concurrent ERP dispatches per claimed batch "
            "(default: ERP_DISPATCH_CONCURRENCY, else 1)."
        ),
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


def _connect_listener(dsn: str) -> psycopg.Connection[Any]:
    """Dedicated autocommit LISTEN connection, resolved from `dsn` outside the pool.

    The pool connections are borrowed per transaction and cannot hold a LISTEN,
    so the worker keeps its own connection for the whole continuous run.
    """
    conn = psycopg.connect(resolve_database_url(dsn), autocommit=True)
    try:
        conn.execute("LISTEN erp_outbox_pending")
    except Exception:
        conn.close()
        raise
    return conn


def _try_connect_listener(dsn: str) -> psycopg.Connection[Any] | None:
    try:
        listener = _connect_listener(dsn)
    except Exception:
        logger.exception(
            "ERP outbox listener unavailable; poll fallback continues "
            "and reconnect will be retried after the poll interval"
        )
        return None
    logger.info("Listening for ERP outbox notifications channel=%s", NOTIFY_CHANNEL)
    return listener


def _close_listener(listener: psycopg.Connection[Any]) -> None:
    try:
        listener.close()
    except Exception:
        logger.debug("Failed to close ERP outbox listener", exc_info=True)


def _drain_notifications(listener: psycopg.Connection[Any]) -> bool:
    notified = False
    for notify in listener.notifies(timeout=0):
        if notify.channel == NOTIFY_CHANNEL:
            notified = True
            logger.info(
                "Received ERP outbox notification channel=%s payload=%s",
                notify.channel,
                notify.payload,
            )
    return notified


def _wait_for_notification(
    listener: psycopg.Connection[Any],
    *,
    timeout_seconds: float,
    stop_event: threading.Event,
) -> bool:
    """Wait up to `timeout_seconds` for a notification, in slices of at most 1s.

    Returns True when an `erp_outbox_pending` notification was received, False on
    timeout or when `stop_event` is set. Socket readiness is checked with select
    so a long poll interval still honours graceful shutdown promptly.
    """
    if _drain_notifications(listener):
        return True
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while not stop_event.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        ready, _, _ = select.select(
            [listener], [], [], min(_LISTENER_SELECT_SLICE_SECONDS, remaining)
        )
        if not ready:
            continue
        if _drain_notifications(listener):
            return True
    return False


def run_worker(
    *,
    dsn: str,
    once: bool = False,
    interval_seconds: float = 5.0,
    batch_size: int = 20,
    max_attempts: int = 5,
    concurrency: int = 1,
    erp_client: ErpClient | None = None,
    stop_event: threading.Event | None = None,
) -> int:
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    if concurrency < 1:
        raise ValueError(f"concurrency must be >= 1, got {concurrency}")
    poll_interval = max(0.1, interval_seconds)
    active_stop_event = stop_event or threading.Event()

    def _handle_stop(signum: int, _frame: FrameType | None) -> None:
        logger.info("Received signal %s; shutting down ERP outbox worker gracefully", signum)
        active_stop_event.set()

    prev_sigint: Any = None
    prev_sigterm: Any = None
    has_sigterm = hasattr(signal, "SIGTERM")
    is_main_thread = threading.current_thread() is threading.main_thread()
    if is_main_thread:
        prev_sigint = signal.signal(signal.SIGINT, _handle_stop)
        if has_sigterm:
            prev_sigterm = signal.signal(signal.SIGTERM, _handle_stop)

    db = Database(dsn)
    db.open()
    exit_code = 0
    listener: psycopg.Connection[Any] | None = None
    try:
        service = ErpIntegrationService(
            repo=PostgresErpOutboxRepository(db),
            erp_client=erp_client or SimulatedErpClient(),
            max_attempts=max_attempts,
        )
        if not once:
            # Subscribe before the first dispatch so notifications arriving during
            # that first cycle are not missed; a failed listener only delays
            # wake-ups to the poll fallback, it never blocks dispatching.
            listener = _try_connect_listener(dsn)
        while not active_stop_event.is_set():
            cycle_request_id = f"worker-{uuid.uuid4().hex[:12]}"
            claimed = 0
            try:
                result = service.dispatch_pending_batch(
                    limit=batch_size,
                    actor=WORKER_ACTOR,
                    request_id=cycle_request_id,
                    concurrency=concurrency,
                )
                claimed = result.claimed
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
            if claimed >= batch_size:
                # A full batch can leave more ready rows behind (e.g. a multi-row
                # commit whose notifications were drained together, or backlog split
                # across replicas). Drain immediately before returning to LISTEN.
                continue
            if listener is None:
                listener = _try_connect_listener(dsn)
                if listener is None:
                    # Back off for one poll interval, then loop back to dispatch
                    # (poll fallback) and retry the listener on the next wait.
                    active_stop_event.wait(timeout=poll_interval)
                    continue
            try:
                _wait_for_notification(
                    listener,
                    timeout_seconds=poll_interval,
                    stop_event=active_stop_event,
                )
            except Exception:
                logger.exception(
                    "ERP outbox listener failed; will reconnect after the poll "
                    "interval while poll-fallback dispatching continues"
                )
                _close_listener(listener)
                listener = None
                active_stop_event.wait(timeout=poll_interval)
            # Notified or poll timeout: dispatch on the next loop iteration.
    finally:
        if listener is not None:
            _close_listener(listener)
        db.close()
        if is_main_thread:
            signal.signal(signal.SIGINT, prev_sigint)
            if has_sigterm:
                signal.signal(signal.SIGTERM, prev_sigterm)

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
        concurrency = resolve_concurrency(args.concurrency)
        if args.batch_size < 1:
            raise ValueError(f"Invalid --batch-size={args.batch_size}: must be >= 1")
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
            concurrency=concurrency,
            erp_client=client,
        )
    finally:
        if isinstance(client, HttpErpClient):
            client.close()


if __name__ == "__main__":
    sys.exit(main())
