"""Regression: concurrent invoices billed against one PO must not all pass 3-Way Matching.

Before the fix, `submit_invoice` read the PO's cumulative billed totals on one connection and
inserted the invoice in a separate transaction, so parallel submissions (e.g. n8n queue-mode
workers) each saw `already_billed = 0` and were all stored as MATCHED / AUTO_VALIDATED even
though together they exceeded the PO and the goods receipt.
"""

import threading
import uuid
from collections.abc import Iterator

import pytest

from finance_ai_lab.core.db import Database
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.finance_ap.repository import PostgresInvoiceRepository
from finance_ai_lab.modules.finance_ap.schemas import InvoiceCreateRequest
from finance_ai_lab.modules.finance_ap.service import FinanceAPService

TEST_DSN = "postgresql://finance_app:finance_dev_password@127.0.0.1:5439/finance_ai_lab"
PARALLEL_SUBMITS = 6


@pytest.fixture
def db_with_po() -> Iterator[tuple[Database, str]]:
    """Dedicated PO (100M VND, 100 units, fully received) isolated from seeded/demo invoices."""
    db = Database(TEST_DSN, min_size=1, max_size=PARALLEL_SUBMITS + 2)
    try:
        db.open()
    except Exception as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")

    po_number = f"PO-CONC-TEST-{uuid.uuid4().hex[:8]}"
    with db.transaction() as conn:
        row = conn.execute(
            """
            INSERT INTO purchase_orders (
                po_number, vendor_tax_code, vendor_name, cost_center,
                currency, ordered_subtotal, ordered_qty
            ) VALUES (%s, '0301234567', 'Concurrency Test Vendor', 'TEST', 'VND', 100000000, 100)
            RETURNING id
            """,
            (po_number,),
        ).fetchone()
        assert row is not None
        conn.execute(
            """
            INSERT INTO goods_receipts (grn_number, po_id, received_qty, received_amount)
            VALUES (%s, %s, 100, 100000000)
            """,
            (f"GRN-{po_number}", row["id"]),
        )
    try:
        yield db, po_number
    finally:
        with db.transaction() as conn:
            conn.execute(
                """
                DELETE FROM approval_logs
                WHERE invoice_id IN (SELECT id FROM invoices WHERE po_number = %s)
                """,
                (po_number,),
            )
            conn.execute("DELETE FROM invoices WHERE po_number = %s", (po_number,))
            conn.execute(
                """
                DELETE FROM goods_receipts
                WHERE po_id IN (SELECT id FROM purchase_orders WHERE po_number = %s)
                """,
                (po_number,),
            )
            conn.execute("DELETE FROM purchase_orders WHERE po_number = %s", (po_number,))
        db.close()


def _invoice_60m(po_number: str, index: int) -> InvoiceCreateRequest:
    """60M VND taxable / 60 units: one fits the 100M PO, any second one exceeds it."""
    return InvoiceCreateRequest.model_validate(
        {
            "invoice_no": f"INV-CONC-TEST-{po_number[-8:]}-{index}",
            "vendor_tax_code": "0301234567",
            "po_number": po_number,
            "currency": "VND",
            "discount_amount": "0",
            "vat_rate": "0.08",
            "declared_subtotal": "60000000",
            "declared_vat": "4800000",
            "declared_total": "64800000",
            "line_items": [
                {"description": "Steel beam", "quantity": "60", "unit_price": "1000000"}
            ],
        }
    )


def test_concurrent_invoices_on_same_po_cannot_all_pass_three_way_match(
    db_with_po: tuple[Database, str],
) -> None:
    db, po_number = db_with_po
    service = FinanceAPService(repo=PostgresInvoiceRepository(db))
    actor = ActorContext(actor_id="svc-n8n", role=ActorRole.N8N_BOT)
    barrier = threading.Barrier(PARALLEL_SUBMITS)
    results_lock = threading.Lock()
    match_statuses: list[str] = []
    review_statuses: list[str] = []
    errors: list[BaseException] = []

    def submit(index: int) -> None:
        payload = _invoice_60m(po_number, index)
        barrier.wait()
        try:
            record, created = service.submit_invoice(
                payload=payload,
                actor=actor,
                idempotency_key=f"idem-{po_number}-{index}",
            )
        except BaseException as exc:
            with results_lock:
                errors.append(exc)
            return
        assert created is True
        with results_lock:
            match_statuses.append(record.match_status)
            review_statuses.append(record.status)

    threads = [threading.Thread(target=submit, args=(i,)) for i in range(PARALLEL_SUBMITS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert len(match_statuses) == PARALLEL_SUBMITS
    # Exactly one 60M invoice fits the 100M PO/GRN; every other one must be flagged.
    assert match_statuses.count("MATCHED") == 1
    assert match_statuses.count("MISMATCH") == PARALLEL_SUBMITS - 1
    assert review_statuses.count("AUTO_VALIDATED") == 1
    assert review_statuses.count("NEEDS_FINANCE_REVIEW") == PARALLEL_SUBMITS - 1
