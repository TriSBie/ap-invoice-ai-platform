import threading
import uuid
from collections.abc import Iterator
from decimal import Decimal

import psycopg
import pytest

from db_support import TEST_DSN, allow_audit_purge
from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import ConflictError, ForbiddenActionError
from finance_ai_lab.modules.finance_ap import repository as ap_repository
from finance_ai_lab.modules.finance_ap.repository import (
    CreateInvoiceData,
    PostgresInvoiceRepository,
)


@pytest.fixture
def pg_repo() -> Iterator[PostgresInvoiceRepository]:
    db = Database(TEST_DSN)
    try:
        db.open()
    except Exception as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")
    repo = PostgresInvoiceRepository(db)
    try:
        yield repo
    finally:
        # Clean up only rows created by this test run (tagged by INV-REPO-TEST-%)
        with db.transaction() as conn:
            conn.execute(
                """
                DELETE FROM erp_outbox
                WHERE aggregate_id IN (
                    SELECT id FROM invoices WHERE invoice_no LIKE 'INV-REPO-TEST-%'
                )
                """
            )
            allow_audit_purge(conn)
            conn.execute(
                """
                DELETE FROM approval_logs
                WHERE invoice_id IN (
                    SELECT id FROM invoices WHERE invoice_no LIKE 'INV-REPO-TEST-%'
                )
                """
            )
            conn.execute("DELETE FROM invoices WHERE invoice_no LIKE 'INV-REPO-TEST-%'")
        db.close()


def _sample_create_data(
    suffix: str,
    idempotency_key: str,
    request_hash: str = "hash-v1",
    po_number: str | None = "PO-PEB-2026-001",
    created_by: str = "u-maker-01",
) -> CreateInvoiceData:
    return CreateInvoiceData(
        invoice_no=f"INV-REPO-TEST-{suffix}",
        vendor_tax_code="0301234567",
        po_number=po_number,
        currency="USD",
        exchange_rate=Decimal("25450"),
        discount_amount=Decimal("0.00"),
        vat_rate=Decimal("0.08"),
        declared_subtotal=Decimal("1000.00"),
        declared_vat=Decimal("80.00"),
        declared_total=Decimal("1080.00"),
        computed_subtotal=Decimal("1000.00"),
        computed_vat=Decimal("80.00"),
        computed_total=Decimal("1080.00"),
        base_total_vnd=Decimal("27486000.00"),
        line_items=[{"description": "H-Beam", "quantity": "12", "unit_price": "83.33"}],
        discrepancies=[],
        match_status="MATCHED",
        status="AUTO_VALIDATED",
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        created_by=created_by,
    )


def test_po_with_grn_summary_loads_seeded_data(pg_repo: PostgresInvoiceRepository) -> None:
    po1 = pg_repo.get_po_with_grn_summary("PO-PEB-2026-001")
    assert po1 is not None
    assert po1.ordered_subtotal == Decimal("1000.00")
    assert po1.received_amount == Decimal("1000.00")
    assert po1.received_qty == Decimal("12.000")

    po2 = pg_repo.get_po_with_grn_summary("PO-PEB-2026-002")
    assert po2 is not None
    assert po2.ordered_subtotal == Decimal("50000000.00")
    assert po2.received_amount == Decimal("30000000.00")


def test_idempotent_create_replay_and_payload_mismatch(pg_repo: PostgresInvoiceRepository) -> None:
    suffix = uuid.uuid4().hex[:8]
    idem_key = f"idem-{suffix}"
    data = _sample_create_data(suffix=suffix, idempotency_key=idem_key, request_hash="hash-aaa")

    first, created1 = pg_repo.create_invoice_with_audit(data, actor_role="MAKER", request_id="r-1")
    assert created1 is True
    assert first.version == 1

    # Safe replay with exact same idempotency_key + request_hash returns existing row
    replay, created2 = pg_repo.create_invoice_with_audit(data, actor_role="MAKER", request_id="r-2")
    assert created2 is False
    assert replay.id == first.id

    # Same idempotency_key with DIFFERENT payload hash must fail with 409
    tampered = _sample_create_data(suffix=suffix, idempotency_key=idem_key, request_hash="hash-bbb")
    with pytest.raises(ConflictError) as exc_info:
        pg_repo.create_invoice_with_audit(tampered, actor_role="MAKER", request_id="r-3")
    assert exc_info.value.code == "IDEMPOTENCY_PAYLOAD_MISMATCH"


def test_duplicate_vendor_and_invoice_no_raises_409(pg_repo: PostgresInvoiceRepository) -> None:
    suffix = uuid.uuid4().hex[:8]
    d1 = _sample_create_data(suffix=suffix, idempotency_key=f"idem-a-{suffix}")
    d2 = _sample_create_data(suffix=suffix, idempotency_key=f"idem-b-{suffix}")

    pg_repo.create_invoice_with_audit(d1, actor_role="MAKER")
    with pytest.raises(ConflictError) as exc_info:
        pg_repo.create_invoice_with_audit(d2, actor_role="MAKER")
    assert exc_info.value.code == "DUPLICATE_INVOICE"


def test_approve_enforces_db_sod_optimistic_lock_and_writes_outbox(
    pg_repo: PostgresInvoiceRepository,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    created, _ = pg_repo.create_invoice_with_audit(
        _sample_create_data(
            suffix=suffix,
            idempotency_key=f"idem-ap-{suffix}",
            created_by="u-maker-01",
        ),
        actor_role="MAKER",
        request_id="req-create",
    )

    # 1. Creator trying to self-approve (case-insensitive) -> 403 SOD_VIOLATION
    with pytest.raises(ForbiddenActionError) as sod_err:
        pg_repo.approve_invoice_atomic(
            invoice_id=created.id,
            expected_version=1,
            actor_id="U-MAKER-01",
            actor_role="CHECKER",
        )
    assert sod_err.value.code == "SOD_VIOLATION"

    # 2. Wrong expected_version -> 409 INVOICE_VERSION_CONFLICT
    with pytest.raises(ConflictError) as ver_err:
        pg_repo.approve_invoice_atomic(
            invoice_id=created.id,
            expected_version=99,
            actor_id="u-checker-02",
            actor_role="CHECKER",
        )
    assert ver_err.value.code == "INVOICE_VERSION_CONFLICT"

    # 3. Valid approval by another checker -> APPROVED, version=2, audit log + ERP outbox written
    approved = pg_repo.approve_invoice_atomic(
        invoice_id=created.id,
        expected_version=1,
        actor_id="u-checker-02",
        actor_role="CHECKER",
        request_id="req-approve",
        note="3-way matched",
    )
    assert approved.status == "APPROVED"
    assert approved.version == 2
    assert approved.approved_by == "u-checker-02"

    logs = pg_repo.list_approval_logs(created.id)
    assert [log.action for log in logs] == ["APPROVED", "SUBMITTED"]

    outbox_rows = [o for o in pg_repo.list_outbox(limit=20) if o.aggregate_id == created.id]
    assert len(outbox_rows) == 1
    assert outbox_rows[0].event_type == "INVOICE_APPROVED_FOR_ERP"
    assert outbox_rows[0].status == "PENDING"


def test_approval_logs_are_append_only_except_explicit_purge(
    pg_repo: PostgresInvoiceRepository,
) -> None:
    """Regression: audit rows cannot be rewritten or deleted by ordinary SQL (migration 008)."""
    suffix = uuid.uuid4().hex[:8]
    created, _ = pg_repo.create_invoice_with_audit(
        _sample_create_data(suffix=suffix, idempotency_key=f"idem-audit-{suffix}"),
        actor_role="MAKER",
        request_id="req-audit",
    )
    select_logs = "SELECT * FROM approval_logs WHERE invoice_id = %s ORDER BY id"

    def blocked() -> pytest.RaisesExc[psycopg.errors.RestrictViolation]:
        return pytest.raises(psycopg.errors.RestrictViolation, match="append-only")

    with psycopg.connect(TEST_DSN, autocommit=True) as conn:
        before = conn.execute(select_logs, (created.id,)).fetchall()
        assert len(before) == 1

        # force_rollback: even without the trigger these statements never persist.
        with blocked(), conn.transaction(force_rollback=True):
            conn.execute(
                "UPDATE approval_logs SET note = 'tampered' WHERE invoice_id = %s", (created.id,)
            )
        with blocked(), conn.transaction(force_rollback=True):
            allow_audit_purge(conn)  # the purge flag allows deletes, never rewrites
            conn.execute(
                "UPDATE approval_logs SET note = 'tampered' WHERE invoice_id = %s", (created.id,)
            )
        with blocked(), conn.transaction(force_rollback=True):
            conn.execute("DELETE FROM approval_logs WHERE invoice_id = %s", (created.id,))
        with blocked(), conn.transaction(force_rollback=True):
            conn.execute("TRUNCATE approval_logs")

        assert conn.execute(select_logs, (created.id,)).fetchall() == before

        with conn.transaction():
            allow_audit_purge(conn)
            purged = conn.execute("DELETE FROM approval_logs WHERE invoice_id = %s", (created.id,))
            assert purged.rowcount == 1
        assert conn.execute(select_logs, (created.id,)).fetchall() == []


def test_concurrent_approvals_of_one_invoice_commit_exactly_once(
    pg_repo: PostgresInvoiceRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two checkers approve the same version at the same moment. Both pass the in-memory
    checks (forced by a barrier after the read); the guarded UPDATE must let only one commit,
    so the invoice gets one APPROVED audit row and one outbox row.
    """
    suffix = uuid.uuid4().hex[:8]
    created, _ = pg_repo.create_invoice_with_audit(
        _sample_create_data(suffix=suffix, idempotency_key=f"idem-cc-{suffix}", po_number=None),
        actor_role="MAKER",
    )
    barrier = threading.Barrier(2)
    original_load = ap_repository._load_modifiable_invoice

    def load_then_wait(*args: object, **kwargs: object) -> object:
        current = original_load(*args, **kwargs)  # type: ignore[arg-type]
        barrier.wait(timeout=10)
        return current

    monkeypatch.setattr(ap_repository, "_load_modifiable_invoice", load_then_wait)
    outcomes: list[str] = []

    def approve(checker: str) -> None:
        try:
            pg_repo.approve_invoice_atomic(
                invoice_id=created.id,
                expected_version=1,
                actor_id=checker,
                actor_role="CHECKER",
            )
            outcomes.append("approved")
        except ConflictError as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=approve, args=(f"u-checker-{n}",)) for n in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(outcomes) == ["INVOICE_VERSION_CONFLICT", "approved"]
    with psycopg.connect(TEST_DSN) as conn:
        approved_logs = conn.execute(
            "SELECT COUNT(*) FROM approval_logs WHERE invoice_id = %s AND action = 'APPROVED'",
            (created.id,),
        ).fetchone()
        outbox_rows = conn.execute(
            "SELECT COUNT(*) FROM erp_outbox WHERE aggregate_id = %s", (created.id,)
        ).fetchone()
    assert approved_logs is not None and approved_logs[0] == 1
    assert outbox_rows is not None and outbox_rows[0] == 1
