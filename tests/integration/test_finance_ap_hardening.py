"""Hardening regression tests for Finance AP cumulative 3-way match, idempotency,
NUMERIC(18,2) overflow guards, and status filter validation.
"""

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from db_support import TEST_DSN, allow_audit_purge
from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import ConflictError
from finance_ai_lab.core.money import Currency
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.main import create_app
from finance_ai_lab.modules.finance_ap.repository import (
    ApprovalLogRecord,
    CreateInvoiceData,
    ErpOutboxRecord,
    InvoiceIdentity,
    InvoiceRecord,
    PurchaseOrderSummary,
)
from finance_ai_lab.modules.finance_ap.router import get_db_service
from finance_ai_lab.modules.finance_ap.schemas import (
    InvoiceCreateRequest,
    InvoiceLineItemDTO,
)
from finance_ai_lab.modules.finance_ap.service import FinanceAPService, _canonical_request_hash

N8N_KEY = "test-n8n-api-key-minimum-32-characters-long"
PORTAL_KEY = "test-portal-api-key-minimum-32-characters-long"


def _cleanup_hard_invoices(db: Database) -> None:
    with db.transaction() as conn:
        conn.execute(
            """
            DELETE FROM erp_outbox
            WHERE aggregate_id IN (
                SELECT id FROM invoices WHERE invoice_no LIKE 'INV-HARD-%'
            )
            """
        )
        allow_audit_purge(conn)
        conn.execute(
            """
            DELETE FROM approval_logs
            WHERE invoice_id IN (
                SELECT id FROM invoices WHERE invoice_no LIKE 'INV-HARD-%'
            )
            """
        )
        conn.execute("DELETE FROM invoices WHERE invoice_no LIKE 'INV-HARD-%'")


@pytest.fixture
def db_client() -> Iterator[TestClient]:
    probe = Database(TEST_DSN)
    try:
        probe.open()
    except Exception as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")
    _cleanup_hard_invoices(probe)
    probe.close()

    settings = Settings(
        _env_file=None,
        n8n_api_key=SecretStr(N8N_KEY),
        portal_api_key=SecretStr(PORTAL_KEY),
        database_url=TEST_DSN,
    )
    app = create_app(settings=settings)
    with TestClient(app) as tc:
        try:
            yield tc
        finally:
            db = Database(TEST_DSN)
            db.open()
            _cleanup_hard_invoices(db)
            db.close()


def _headers(actor_id: str, role: str, idem_key: str | None = None) -> dict[str, str]:
    headers = {
        "X-API-Key": PORTAL_KEY,
        "X-Actor-Id": actor_id,
        "X-Actor-Role": role,
    }
    if idem_key:
        headers["Idempotency-Key"] = idem_key
    return headers


class _FakeInvoiceRepo:
    """In-memory InvoiceRepository double for deterministic fast-path & overflow tests."""

    def __init__(self, existing_by_key: dict[str, InvoiceRecord] | None = None) -> None:
        self._by_key: dict[str, InvoiceRecord] = dict(existing_by_key or {})
        self.po_lookup_calls: int = 0
        self.create_calls: int = 0

    def get_po_with_grn_summary(self, po_number: str) -> PurchaseOrderSummary | None:
        self.po_lookup_calls += 1
        return None

    def get_by_id(self, invoice_id: int) -> InvoiceRecord | None:
        return None

    def get_by_idempotency_key(self, idempotency_key: str) -> InvoiceRecord | None:
        return self._by_key.get(idempotency_key)

    def list_invoices(
        self, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[InvoiceRecord]:
        return []

    def create_invoice_with_audit(
        self,
        data: CreateInvoiceData,
        actor_role: str,
        request_id: str | None = None,
    ) -> tuple[InvoiceRecord, bool]:
        self.create_calls += 1
        raise AssertionError("create_invoice_with_audit should not be called in this test")

    def create_invoice_matched_atomic(
        self,
        po_number: str | None,
        identity: InvoiceIdentity,
        decide: Callable[[PurchaseOrderSummary | None, list[int]], CreateInvoiceData],
        actor_role: str,
        request_id: str | None = None,
    ) -> tuple[InvoiceRecord, bool]:
        po = self.get_po_with_grn_summary(po_number) if po_number is not None else None
        return self.create_invoice_with_audit(decide(po, []), actor_role, request_id)

    def approve_invoice_atomic(
        self,
        invoice_id: int,
        expected_version: int,
        actor_id: str,
        actor_role: str,
        request_id: str | None = None,
        note: str | None = None,
    ) -> InvoiceRecord:
        raise NotImplementedError

    def reject_invoice_atomic(
        self,
        invoice_id: int,
        expected_version: int,
        actor_id: str,
        actor_role: str,
        reason: str,
        request_id: str | None = None,
    ) -> InvoiceRecord:
        raise NotImplementedError

    def list_approval_logs(self, invoice_id: int) -> list[ApprovalLogRecord]:
        return []

    def list_outbox(self, limit: int = 50) -> list[ErpOutboxRecord]:
        return []


def _make_fake_client(fake_repo: _FakeInvoiceRepo) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env="test",
        n8n_api_key=SecretStr(N8N_KEY),
        portal_api_key=SecretStr(PORTAL_KEY),
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_db_service] = lambda: FinanceAPService(repo=fake_repo)
    return TestClient(app)


def _po1_invoice_payload(
    invoice_no: str,
    subtotal: str,
    vat: str,
    total: str,
    line_items: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "invoice_no": invoice_no,
        "vendor_tax_code": "0301234567",
        "po_number": "PO-PEB-2026-001",
        "currency": "USD",
        "exchange_rate": "25450",
        "discount_amount": "0.00",
        "vat_rate": "0.08",
        "declared_subtotal": subtotal,
        "declared_vat": vat,
        "declared_total": total,
        "line_items": line_items,
    }


def test_cumulative_three_way_match_and_rejected_does_not_consume_budget(
    db_client: TestClient,
) -> None:
    """PO-PEB-2026-001 has received 1000 USD / 12 qty.

    1) 600 USD / 6 qty -> MATCHED + AUTO_VALIDATED
    2) 600 USD / 6 qty (cumulative 1200 > 1000) -> MISMATCH + NEEDS_FINANCE_REVIEW
    3) Reject #2 -> REJECTED invoices must NOT consume PO budget
    4) 400 USD / 6 qty across 2 lines (cumulative 1000 <= 1000, 12 <= 12) -> MATCHED
    5) 10 USD / 1 qty -> MISMATCH on both cumulative amount (1000+10) and qty (12+1)
    """
    tag = uuid.uuid4().hex[:8]

    # 1. First partial invoice: 600 USD / 6 qty -> MATCHED + AUTO_VALIDATED
    r1 = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers("u-maker-01", "MAKER", idem_key=f"idem-hard-1-{tag}"),
        json=_po1_invoice_payload(
            invoice_no=f"INV-HARD-1-{tag}",
            subtotal="600.00",
            vat="48.00",
            total="648.00",
            line_items=[{"description": "Steel Beam Lot A", "quantity": "6", "unit_price": "100"}],
        ),
    )
    assert r1.status_code == 201
    inv1 = r1.json()
    assert inv1["match_status"] == "MATCHED"
    assert inv1["status"] == "AUTO_VALIDATED"

    # 2. Second invoice: 600 USD / 6 qty -> cumulative 1200 > 1000 -> MISMATCH
    r2 = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers("u-maker-01", "MAKER", idem_key=f"idem-hard-2-{tag}"),
        json=_po1_invoice_payload(
            invoice_no=f"INV-HARD-2-{tag}",
            subtotal="600.00",
            vat="48.00",
            total="648.00",
            line_items=[{"description": "Steel Beam Lot B", "quantity": "6", "unit_price": "100"}],
        ),
    )
    assert r2.status_code == 201
    inv2 = r2.json()
    assert inv2["match_status"] == "MISMATCH"
    assert inv2["status"] == "NEEDS_FINANCE_REVIEW"
    assert any(
        "previously_billed=600.00" in msg and "1200.00" in msg for msg in inv2["discrepancies"]
    )

    # 3. Reject #2 so it does not consume PO-PEB-2026-001 budget
    r_rej = db_client.post(
        f"/api/v1/finance-ap/invoices/{inv2['id']}/reject",
        headers=_headers("u-checker-02", "CHECKER"),
        json={"expected_version": 1, "reason": "Overbilled PO cumulative amount"},
    )
    assert r_rej.status_code == 200
    assert r_rej.json()["status"] == "REJECTED"

    # 4. Third invoice: 400 USD / 6 qty (2 line items) -> cumulative 1000 USD / 12 qty -> MATCHED
    r3 = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers("u-maker-01", "MAKER", idem_key=f"idem-hard-3-{tag}"),
        json=_po1_invoice_payload(
            invoice_no=f"INV-HARD-3-{tag}",
            subtotal="400.00",
            vat="32.00",
            total="432.00",
            line_items=[
                {"description": "Steel Beam Lot C1", "quantity": "4", "unit_price": "50.00"},
                {"description": "Steel Beam Lot C2", "quantity": "2", "unit_price": "100.00"},
            ],
        ),
    )
    assert r3.status_code == 201
    inv3 = r3.json()
    assert inv3["match_status"] == "MATCHED"
    assert inv3["status"] == "AUTO_VALIDATED"

    # 5. Fourth invoice: 10 USD / 1 qty -> verifies no Cartesian inflation (1000.00, not 1400.00)
    #    and catches cumulative qty overflow (12 + 1 = 13 > 12).
    r4 = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers("u-maker-01", "MAKER", idem_key=f"idem-hard-4-{tag}"),
        json=_po1_invoice_payload(
            invoice_no=f"INV-HARD-4-{tag}",
            subtotal="10.00",
            vat="0.80",
            total="10.80",
            line_items=[{"description": "Extra Bolt", "quantity": "1", "unit_price": "10.00"}],
        ),
    )
    assert r4.status_code == 201
    inv4 = r4.json()
    assert inv4["match_status"] == "MISMATCH"
    assert inv4["status"] == "NEEDS_FINANCE_REVIEW"
    assert any(
        "previously_billed=1000.00" in msg and "1010.00" in msg for msg in inv4["discrepancies"]
    )
    assert any("previously_billed_qty=12" in msg and "13" in msg for msg in inv4["discrepancies"])


def test_idempotency_fast_path_skips_po_lookup() -> None:
    """Replay must return the stored invoice before querying PO/GRN (even if PO is gone)."""
    payload = InvoiceCreateRequest(
        invoice_no="INV-HARD-IDEM-001",
        vendor_tax_code="0301234567",
        po_number="PO-CLOSED-OR-MISSING",
        currency=Currency.USD,
        exchange_rate=Decimal("25450"),
        discount_amount=Decimal("0.00"),
        vat_rate=Decimal("0.08"),
        declared_subtotal=Decimal("500.00"),
        declared_vat=Decimal("40.00"),
        declared_total=Decimal("540.00"),
        line_items=[
            InvoiceLineItemDTO(
                description="Steel Plate",
                quantity=Decimal("5"),
                unit_price=Decimal("100.00"),
            )
        ],
    )
    now = datetime.now(tz=UTC)
    existing = InvoiceRecord(
        id=42,
        invoice_no=payload.invoice_no,
        vendor_tax_code=payload.vendor_tax_code,
        po_number=payload.po_number,
        currency=payload.currency.value,
        exchange_rate=payload.exchange_rate,
        discount_amount=payload.discount_amount,
        vat_rate=payload.vat_rate,
        declared_subtotal=payload.declared_subtotal,
        declared_vat=payload.declared_vat,
        declared_total=payload.declared_total,
        computed_subtotal=Decimal("500.00"),
        computed_vat=Decimal("40.00"),
        computed_total=Decimal("540.00"),
        base_total_vnd=Decimal("13743000"),
        line_items=[item.model_dump(mode="json") for item in payload.line_items],
        discrepancies=[],
        match_status="MATCHED",
        status="AUTO_VALIDATED",
        version=1,
        idempotency_key="idem-fast-path-key",
        request_hash=_canonical_request_hash(payload),
        created_by="u-maker-01",
        approved_by=None,
        approved_at=None,
        rejection_reason=None,
        created_at=now,
        updated_at=now,
    )
    fake_repo = _FakeInvoiceRepo(existing_by_key={"idem-fast-path-key": existing})
    service = FinanceAPService(repo=fake_repo)
    actor = ActorContext(actor_id="u-maker-01", role=ActorRole.MAKER)

    replayed, created = service.submit_invoice(
        payload=payload,
        actor=actor,
        idempotency_key="  idem-fast-path-key  ",
    )
    assert created is False
    assert replayed.id == 42
    assert fake_repo.po_lookup_calls == 0
    assert fake_repo.create_calls == 0

    tampered = payload.model_copy(update={"declared_total": Decimal("541.00")})
    with pytest.raises(ConflictError) as exc_info:
        service.submit_invoice(
            payload=tampered,
            actor=actor,
            idempotency_key="idem-fast-path-key",
        )
    assert exc_info.value.code == "IDEMPOTENCY_PAYLOAD_MISMATCH"
    assert fake_repo.po_lookup_calls == 0


def test_computed_subtotal_overflow_with_tiny_exchange_rate_returns_422() -> None:
    """computed_subtotal > NUMERIC(18,2) must return 422 even when base_total_vnd fits."""
    fake_repo = _FakeInvoiceRepo()
    client = _make_fake_client(fake_repo)

    # quantity * unit_price = 2e16 > MAX_NUMERIC_18_2 (9.99e15),
    # while base_total_vnd = 2.16e16 * 0.000001 = 2.16e10 (fits easily).
    payload = {
        "invoice_no": "INV-HARD-OVF-001",
        "vendor_tax_code": "0301234567",
        "po_number": None,
        "currency": "USD",
        "exchange_rate": "0.000001",
        "discount_amount": "0.00",
        "vat_rate": "0.08",
        "declared_subtotal": "100.00",
        "declared_vat": "8.00",
        "declared_total": "108.00",
        "line_items": [
            {
                "description": "Overflow line",
                "quantity": "1000000000000",
                "unit_price": "20000.00",
            }
        ],
    }
    res = client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers("u-maker-01", "MAKER", idem_key="idem-hard-ovf-001"),
        json=payload,
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "AMOUNT_EXCEEDS_LEDGER_LIMIT"
    assert fake_repo.create_calls == 0


def test_invalid_status_query_param_returns_422() -> None:
    """GET /invoices?status=BOGUS must be rejected by InvoiceLedgerStatus validation."""
    fake_repo = _FakeInvoiceRepo()
    client = _make_fake_client(fake_repo)

    res = client.get(
        "/api/v1/finance-ap/invoices?status=BOGUS",
        headers=_headers("u-maker-01", "MAKER"),
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "VALIDATION_ERROR"
