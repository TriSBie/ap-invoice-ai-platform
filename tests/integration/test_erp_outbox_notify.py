"""Migration 012: erp_outbox PENDING rows pg_notify only after commit.

`pg_notify` is transactional, so a notification must not reach the worker
listener while the writing transaction is still open, and must never arrive
when that transaction rolls back. Rows created here are disposable and tagged
by a unique invoice number, cleaned up by the fixture.
"""

import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from db_support import TEST_DSN, allow_audit_purge
from finance_ai_lab.modules.erp_integration import worker


def _cleanup(writer: psycopg.Connection[Any], invoice_no: str) -> None:
    writer.rollback()
    with writer.transaction():
        writer.execute(
            """
            DELETE FROM erp_outbox
            WHERE aggregate_id IN (SELECT id FROM invoices WHERE invoice_no = %s)
            """,
            (invoice_no,),
        )
        allow_audit_purge(writer)
        writer.execute(
            """
            DELETE FROM approval_logs
            WHERE invoice_id IN (SELECT id FROM invoices WHERE invoice_no = %s)
            """,
            (invoice_no,),
        )
        writer.execute("DELETE FROM invoices WHERE invoice_no = %s", (invoice_no,))


@pytest.fixture
def notify_setup() -> Iterator[tuple[psycopg.Connection[Any], psycopg.Connection[Any], str]]:
    try:
        listener = psycopg.connect(TEST_DSN, autocommit=True, connect_timeout=3)
        writer = psycopg.connect(TEST_DSN, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")
    listener.execute("LISTEN erp_outbox_pending")
    invoice_no = f"INV-ERP-NOTIFY-{uuid.uuid4().hex[:8]}"
    try:
        yield listener, writer, invoice_no
    finally:
        try:
            _cleanup(writer, invoice_no)
        finally:
            writer.close()
            listener.close()


def _create_invoice(writer: psycopg.Connection[Any], invoice_no: str) -> int:
    row = writer.execute(
        """
        INSERT INTO invoices (
            invoice_no, vendor_tax_code, currency, exchange_rate, discount_amount,
            vat_rate, declared_subtotal, declared_vat, declared_total,
            computed_subtotal, computed_vat, computed_total, base_total_vnd,
            line_items, discrepancies, match_status, status,
            idempotency_key, request_hash, created_by
        ) VALUES (
            %s, '0301234567', 'VND', 1, 0, 0.08, 100000, 8000, 108000,
            100000, 8000, 108000, 108000, %s, %s, 'MATCHED', 'APPROVED', %s, 'notify-test',
            'u-maker-notify'
        )
        RETURNING id
        """,
        (
            invoice_no,
            Jsonb([{"description": "Notify trigger test line", "quantity": "1"}]),
            Jsonb([]),
            f"idem-{invoice_no}",
        ),
    ).fetchone()
    assert row is not None
    invoice_id = int(row[0])
    writer.commit()
    return invoice_id


def _insert_outbox(
    writer: psycopg.Connection[Any],
    *,
    invoice_id: int,
    idempotency_key: str,
    status: str = "PENDING",
) -> int:
    row = writer.execute(
        """
        INSERT INTO erp_outbox (aggregate_id, event_type, idempotency_key, payload, status)
        VALUES (%s, 'INVOICE_APPROVED_FOR_ERP', %s, %s, %s)
        RETURNING id
        """,
        (invoice_id, idempotency_key, Jsonb({"invoice_id": invoice_id}), status),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _assert_no_notification(listener: psycopg.Connection[Any], *, timeout: float) -> None:
    assert list(listener.notifies(timeout=timeout)) == []


def _next_notification(listener: psycopg.Connection[Any]) -> psycopg.Notify:
    for notify in listener.notifies(timeout=5, stop_after=1):
        return notify
    raise AssertionError("timed out waiting for erp_outbox_pending notification")


def test_erp_outbox_pending_trigger_notifies_after_commit(
    notify_setup: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    listener, writer, invoice_no = notify_setup
    invoice_id = _create_invoice(writer, invoice_no)
    outbox_id = _insert_outbox(
        writer,
        invoice_id=invoice_id,
        idempotency_key=f"erp-notify-commit-{invoice_no}",
    )

    # Transaction still open: pg_notify must not be delivered before commit.
    _assert_no_notification(listener, timeout=0.3)

    writer.commit()
    notify = _next_notification(listener)
    assert notify.channel == "erp_outbox_pending"
    assert notify.payload == str(outbox_id)

    # Moving the row away from PENDING notifies nothing; moving it back does.
    writer.execute("UPDATE erp_outbox SET status = 'PROCESSING' WHERE id = %s", (outbox_id,))
    writer.commit()
    _assert_no_notification(listener, timeout=0.3)

    writer.execute("UPDATE erp_outbox SET status = 'PENDING' WHERE id = %s", (outbox_id,))
    writer.commit()
    notify_after_update = _next_notification(listener)
    assert notify_after_update.channel == "erp_outbox_pending"
    assert notify_after_update.payload == str(outbox_id)


def test_erp_outbox_pending_trigger_sends_no_notification_on_rollback(
    notify_setup: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    listener, writer, invoice_no = notify_setup
    invoice_id = _create_invoice(writer, invoice_no)
    existing_id = _insert_outbox(
        writer,
        invoice_id=invoice_id,
        idempotency_key=f"erp-notify-existing-{invoice_no}",
        status="PROCESSING",
    )
    writer.commit()
    _assert_no_notification(listener, timeout=0.3)  # clean slate: nothing pending

    rolled_back_key = f"erp-notify-rollback-{invoice_no}"
    _insert_outbox(
        writer,
        invoice_id=invoice_id,
        idempotency_key=rolled_back_key,
    )
    writer.execute("UPDATE erp_outbox SET status = 'PENDING' WHERE id = %s", (existing_id,))
    writer.rollback()

    _assert_no_notification(listener, timeout=1.0)

    # The rollback really happened: neither PENDING write persisted.
    rolled_back = writer.execute(
        "SELECT COUNT(*) FROM erp_outbox WHERE idempotency_key = %s", (rolled_back_key,)
    ).fetchone()
    assert rolled_back is not None and int(rolled_back[0]) == 0
    existing = writer.execute(
        "SELECT status FROM erp_outbox WHERE id = %s", (existing_id,)
    ).fetchone()
    assert existing is not None and existing[0] == "PROCESSING"


def test_worker_listener_wakes_immediately_on_commit_and_detects_disconnect(
    notify_setup: tuple[psycopg.Connection[Any], psycopg.Connection[Any], str],
) -> None:
    _unused_listener, writer, invoice_no = notify_setup
    invoice_id = _create_invoice(writer, invoice_no)

    worker_listener = worker._connect_listener(TEST_DSN)
    stop_event = threading.Event()
    try:

        def _commit_pending_row() -> None:
            time.sleep(0.15)
            with psycopg.connect(TEST_DSN) as bg_writer:
                _insert_outbox(
                    bg_writer,
                    invoice_id=invoice_id,
                    idempotency_key=f"erp-worker-wake-{invoice_no}",
                )
                bg_writer.commit()

        bg = threading.Thread(target=_commit_pending_row)
        bg.start()
        started = time.perf_counter()
        woke = worker._wait_for_notification(
            worker_listener,
            timeout_seconds=10.0,
            stop_event=stop_event,
        )
        elapsed = time.perf_counter() - started
        bg.join()

        assert woke is True
        assert elapsed < 3.0

        backend_pid = worker_listener.info.backend_pid

        def _terminate_listener_backend() -> None:
            time.sleep(0.15)
            with psycopg.connect(TEST_DSN, autocommit=True) as admin_conn:
                admin_conn.execute("SELECT pg_terminate_backend(%s)", (backend_pid,))

        killer = threading.Thread(target=_terminate_listener_backend)
        killer.start()
        with pytest.raises(psycopg.OperationalError):
            worker._wait_for_notification(
                worker_listener,
                timeout_seconds=5.0,
                stop_event=stop_event,
            )
        killer.join()
    finally:
        worker._close_listener(worker_listener)
