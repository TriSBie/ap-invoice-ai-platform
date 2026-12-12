import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from db_support import TEST_DSN, allow_audit_purge
from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.main import create_app
from finance_ai_lab.modules.finance_ap import service as finance_ap_service
from finance_ai_lab.modules.finance_ap.schemas import InvoiceCreateRequest

N8N_KEY = "test-n8n-api-key-minimum-32-characters-long"
PORTAL_KEY = "test-portal-api-key-minimum-32-characters-long"


@pytest.fixture
def db_client() -> Iterator[TestClient]:
    probe = Database(TEST_DSN)
    try:
        probe.open()
        probe.close()
    except Exception as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")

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
            with db.transaction() as conn:
                conn.execute(
                    """
                    DELETE FROM erp_outbox
                    WHERE aggregate_id IN (
                        SELECT id FROM invoices WHERE invoice_no LIKE 'INV-API-TEST-%'
                    )
                    """
                )
                allow_audit_purge(conn)
                conn.execute(
                    """
                    DELETE FROM approval_logs
                    WHERE invoice_id IN (
                        SELECT id FROM invoices WHERE invoice_no LIKE 'INV-API-TEST-%'
                    )
                    """
                )
                conn.execute("DELETE FROM invoices WHERE invoice_no LIKE 'INV-API-TEST-%'")
            db.close()


def _headers(api_key: str, actor_id: str, role: str, idem_key: str | None = None) -> dict[str, str]:
    h = {
        "X-API-Key": api_key,
        "X-Actor-Id": actor_id,
        "X-Actor-Role": role,
    }
    if idem_key:
        h["Idempotency-Key"] = idem_key
    return h


def _usd_po1_payload(suffix: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "invoice_no": f"INV-API-TEST-{suffix}",
        "vendor_tax_code": "0301234567",
        "po_number": "PO-PEB-2026-001",
        "currency": "USD",
        "exchange_rate": "25450",
        "discount_amount": "0.00",
        "vat_rate": "0.08",
        "declared_subtotal": "1000.00",
        "declared_vat": "80.00",
        "declared_total": "1080.00",
        "line_items": [
            {"description": "Steel Plate H-Beam", "quantity": "2", "unit_price": "350.00"},
            {"description": "Anchor Bolts Set", "quantity": "10", "unit_price": "30.00"},
        ],
    }
    payload.update(overrides)
    return payload


def test_submit_3way_matched_invoice_and_idempotency_replay(db_client: TestClient) -> None:
    suffix = uuid.uuid4().hex[:8]
    idem = f"idem-create-{suffix}"
    payload = _usd_po1_payload(suffix)

    res1 = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=idem),
        json=payload,
    )
    assert res1.status_code == 201
    inv = res1.json()
    assert inv["match_status"] == "MATCHED"
    assert inv["status"] == "AUTO_VALIDATED"
    assert inv["version"] == 1

    # Replay with exact same key & payload returns 200 + replay header
    res2 = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=idem),
        json=payload,
    )
    assert res2.status_code == 200
    assert res2.headers.get("X-Idempotency-Replayed") == "true"
    assert res2.json()["id"] == inv["id"]

    # Same key with tampered payload -> 409 IDEMPOTENCY_PAYLOAD_MISMATCH
    res3 = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=idem),
        json=_usd_po1_payload(suffix, declared_total="1090.00"),
    )
    assert res3.status_code == 409
    assert res3.json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"


def test_partial_grn_triggers_three_way_mismatch(db_client: TestClient) -> None:
    """PO-PEB-2026-002 ordered 50M VND (100 qty), but GRN only received 30M VND (60 qty)."""
    suffix = uuid.uuid4().hex[:8]
    payload = {
        "invoice_no": f"INV-API-TEST-{suffix}",
        "vendor_tax_code": "0309876543001",  # normalized to 0309876543-001
        "po_number": "PO-PEB-2026-002",
        "currency": "VND",
        "discount_amount": "0",
        "vat_rate": "0.08",
        "declared_subtotal": "50000000",
        "declared_vat": "4000000",
        "declared_total": "54000000",
        "line_items": [{"description": "Anchor Bolts", "quantity": "100", "unit_price": "500000"}],
    }
    res = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(N8N_KEY, "ignored", "CHECKER", idem_key=f"idem-grn-{suffix}"),
        json=payload,
    )
    assert res.status_code == 201
    data = res.json()
    assert data["created_by"] == "svc-n8n"
    assert data["match_status"] == "MISMATCH"
    assert data["status"] == "NEEDS_FINANCE_REVIEW"
    assert any("GRN received" in msg for msg in data["discrepancies"])


def test_cancelled_po_flags_mismatch(db_client: TestClient) -> None:
    suffix = uuid.uuid4().hex[:8]
    payload = {
        "invoice_no": f"INV-API-TEST-{suffix}",
        "vendor_tax_code": "0105556667",
        "po_number": "PO-PEB-2026-003",
        "currency": "VND",
        "discount_amount": "0",
        "vat_rate": "0.08",
        "declared_subtotal": "10000000",
        "declared_vat": "800000",
        "declared_total": "10800000",
        "line_items": [{"description": "Coating", "quantity": "10", "unit_price": "1000000"}],
    }
    res = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"idem-cancel-{suffix}"),
        json=payload,
    )
    assert res.status_code == 201
    data = res.json()
    assert data["match_status"] == "MISMATCH"
    assert any("CANCELLED" in msg for msg in data["discrepancies"])


def test_approval_lifecycle_sod_optimistic_lock_immutability_and_outbox(
    db_client: TestClient,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    create_res = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-fin-maker", "MAKER", idem_key=f"idem-life-{suffix}"),
        json=_usd_po1_payload(suffix),
    )
    assert create_res.status_code == 201
    inv_id = create_res.json()["id"]

    # 1. N8N key cannot approve -> 403 FORBIDDEN_ROLE
    r_n8n = db_client.post(
        f"/api/v1/finance-ap/invoices/{inv_id}/approve",
        headers=_headers(N8N_KEY, "u-checker-02", "CHECKER"),
        json={"expected_version": 1},
    )
    assert r_n8n.status_code == 403
    assert r_n8n.json()["error"]["code"] == "FORBIDDEN_ROLE"

    # 2. Same creator acting as CHECKER -> 403 SOD_VIOLATION (loaded from DB created_by!)
    r_sod = db_client.post(
        f"/api/v1/finance-ap/invoices/{inv_id}/approve",
        headers=_headers(PORTAL_KEY, "U-FIN-MAKER", "CHECKER"),
        json={"expected_version": 1},
    )
    assert r_sod.status_code == 403
    assert r_sod.json()["error"]["code"] == "SOD_VIOLATION"

    # 3. Stale version -> 409 INVOICE_VERSION_CONFLICT
    r_stale = db_client.post(
        f"/api/v1/finance-ap/invoices/{inv_id}/approve",
        headers=_headers(PORTAL_KEY, "u-fin-checker", "CHECKER"),
        json={"expected_version": 99},
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "INVOICE_VERSION_CONFLICT"

    # 4. Valid CHECKER approval -> 200 APPROVED, version=2, audit log + ERP outbox created
    r_ok = db_client.post(
        f"/api/v1/finance-ap/invoices/{inv_id}/approve",
        headers=_headers(PORTAL_KEY, "u-fin-checker", "CHECKER"),
        json={"expected_version": 1, "note": "Verified against GRN-2026-001"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "APPROVED"
    assert r_ok.json()["version"] == 2

    # 5. Approved invoice is immutable -> cannot reject (409 INVALID_INVOICE_STATE)
    r_rej = db_client.post(
        f"/api/v1/finance-ap/invoices/{inv_id}/reject",
        headers=_headers(PORTAL_KEY, "u-fin-checker", "CHECKER"),
        json={"expected_version": 2, "reason": "Trying to mutate approved invoice"},
    )
    assert r_rej.status_code == 409
    assert r_rej.json()["error"]["code"] == "INVALID_INVOICE_STATE"

    # 6. Detail endpoint returns audit trail & ERP outbox contains pending posting event
    detail = db_client.get(
        f"/api/v1/finance-ap/invoices/{inv_id}",
        headers=_headers(PORTAL_KEY, "u-fin-checker", "CHECKER"),
    )
    assert detail.status_code == 200
    assert [a["action"] for a in detail.json()["approval_logs"]] == ["APPROVED", "SUBMITTED"]

    outbox = db_client.get(
        "/api/v1/finance-ap/erp-outbox",
        headers=_headers(PORTAL_KEY, "u-fin-checker", "CHECKER"),
    )
    assert outbox.status_code == 200
    matching = [o for o in outbox.json() if o["aggregate_id"] == inv_id]
    assert len(matching) == 1
    assert matching[0]["status"] == "PENDING"


def test_base_total_vnd_overflow_returns_422_before_db(db_client: TestClient) -> None:
    """Huge USD * huge exchange_rate exceeding NUMERIC(18,2) must return 422 cleanly, not 500."""
    suffix = uuid.uuid4().hex[:8]
    payload = _usd_po1_payload(
        suffix,
        po_number=None,
        exchange_rate="999999999999.000000",
        declared_subtotal="1000000.00",
        declared_vat="80000.00",
        declared_total="1080000.00",
        line_items=[{"description": "Mega", "quantity": "1000", "unit_price": "1000.00"}],
    )
    res = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"idem-ovf-{suffix}"),
        json=payload,
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "AMOUNT_EXCEEDS_LEDGER_LIMIT"


def _vn_einvoice_payload(invoice_no: str, series: str) -> dict[str, Any]:
    """Non-PO VND e-invoice (ND 123/2020): identity = MST + mau so + ky hieu + so HD."""
    return {
        "invoice_no": invoice_no,
        "vendor_tax_code": "0305550123",
        "invoice_template_code": "1",
        "invoice_series": series,
        "currency": "VND",
        "vat_rate": "0.08",
        "declared_subtotal": "1000000",
        "declared_vat": "80000",
        "declared_total": "1080000",
        "line_items": [{"description": "Service fee", "quantity": "1", "unit_price": "1000000"}],
    }


def test_same_invoice_no_in_different_series_are_distinct_invoices(
    db_client: TestClient,
) -> None:
    """Regression: invoice numbers restart per series, so C25TAA #N and C26TAA #N both exist."""
    invoice_no = f"INV-API-TEST-VN-{uuid.uuid4().hex[:8]}"
    created_ids = []
    for series in ("C25TAA", "C26TAA"):
        res = db_client.post(
            "/api/v1/finance-ap/invoices",
            headers=_headers(
                PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"idem-{invoice_no}-{series}"
            ),
            json=_vn_einvoice_payload(invoice_no, series),
        )
        assert res.status_code == 201, res.text
        body = res.json()
        assert body["invoice_template_code"] == "1"
        assert body["invoice_series"] == series
        created_ids.append(body["id"])
    assert created_ids[0] != created_ids[1]

    # Same seller + template + series + number is the same document: still a duplicate.
    dup = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"idem-{invoice_no}-dup"),
        json=_vn_einvoice_payload(invoice_no, "c26taa"),
    )
    assert dup.status_code == 409, dup.text
    assert dup.json()["error"]["code"] == "DUPLICATE_INVOICE"
    assert "C26TAA" in dup.json()["error"]["message"]

    detail = db_client.get(
        f"/api/v1/finance-ap/invoices/{created_ids[1]}",
        headers=_headers(PORTAL_KEY, "u-fin-checker", "CHECKER"),
    )
    assert detail.status_code == 200
    snapshot = detail.json()["approval_logs"][0]["snapshot_json"]
    assert snapshot["invoice_template_code"] == "1"
    assert snapshot["invoice_series"] == "C26TAA"


def test_xml_and_ocr_numbers_share_one_ledger_identity(db_client: TestClient) -> None:
    invoice_no = str(uuid.uuid4().int)
    payload = _vn_einvoice_payload(invoice_no, "C26TAA")
    headers = _headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"xml-{invoice_no}")
    first = db_client.post("/api/v1/finance-ap/invoices", headers=headers, json=payload)
    assert first.status_code == 201, first.text

    # The first payload represents mapped XML. Send the padded OCR representation
    # through extraction and auto-submit, with a different idempotency key.
    content = (
        f"INVOICE_NO: 000{invoice_no}\n"
        "VENDOR_TAX_CODE: 0305550123\n"
        "INVOICE_TEMPLATE_CODE: 1\n"
        "INVOICE_SERIES: C26TAA\n"
        "CURRENCY: VND\n"
        "VAT_RATE: 0.08\n"
        "SUBTOTAL: 1000000\n"
        "VAT: 80000\n"
        "TOTAL: 1080000\n"
        "ITEM: Service fee | 1 | 1000000\n"
    ).encode()
    duplicate = db_client.post(
        "/api/v1/ai-extraction/invoices?auto_submit=true",
        headers={"X-API-Key": N8N_KEY},
        files={"file": ("ocr.txt", content, "text/plain")},
    )
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["error"]["code"] == "DUPLICATE_INVOICE"

    replay = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=headers,
        json={**payload, "invoice_no": f"000{invoice_no}"},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first.json()["id"]


def test_normalized_vn_invoice_replays_with_pre_migration_hash(db_client: TestClient) -> None:
    invoice_no = str(uuid.uuid4().int)
    payload = _vn_einvoice_payload(invoice_no, "C26TAA")
    headers = _headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"old-{invoice_no}")
    first = db_client.post("/api/v1/finance-ap/invoices", headers=headers, json=payload)
    assert first.status_code == 201, first.text

    old_number = f"000{invoice_no}"
    old_request = InvoiceCreateRequest.model_validate(payload).model_copy(
        update={"invoice_no": old_number}
    )
    old_hash = finance_ap_service._canonical_request_hash(old_request)
    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            conn.execute(
                "UPDATE invoices SET legacy_invoice_no = %s, request_hash = %s WHERE id = %s",
                (old_number, old_hash, first.json()["id"]),
            )
    finally:
        db.close()

    for representation in (invoice_no, old_number):
        replay = db_client.post(
            "/api/v1/finance-ap/invoices",
            headers=headers,
            json={**payload, "invoice_no": representation},
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["id"] == first.json()["id"]

    changed = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=headers,
        json={**payload, "invoice_no": "987654321"},
    )
    assert changed.status_code == 409, changed.text
    assert changed.json()["error"]["code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"


def test_invoice_without_vn_identity_still_dedupes_on_vendor_and_number(
    db_client: TestClient,
) -> None:
    """Legacy/foreign invoices (no template/series) keep the (vendor_tax_code, invoice_no) key."""
    suffix = uuid.uuid4().hex[:8]
    payload = _usd_po1_payload(suffix, po_number=None)
    first = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"idem-legacy-1-{suffix}"),
        json=payload,
    )
    assert first.status_code == 201, first.text
    assert first.json()["invoice_series"] is None
    second = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=f"idem-legacy-2-{suffix}"),
        json=payload,
    )
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "DUPLICATE_INVOICE"


_PARTIAL_ID_VENDOR = "0305550199"


def _seed_received_vnd_po() -> str:
    """Own OPEN PO + full GRN, so a clean invoice against it would be AUTO_VALIDATED."""
    po_number = f"PO-API-TEST-{uuid.uuid4().hex[:8]}"
    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            row = conn.execute(
                """
                INSERT INTO purchase_orders (
                    po_number, vendor_tax_code, vendor_name, cost_center,
                    currency, ordered_subtotal, ordered_qty, status
                ) VALUES (%s, %s, 'Partial identity vendor', 'CC-TEST', 'VND', 10000000, 10, 'OPEN')
                RETURNING id
                """,
                (po_number, _PARTIAL_ID_VENDOR),
            ).fetchone()
            assert row is not None
            conn.execute(
                """
                INSERT INTO goods_receipts (grn_number, po_id, received_qty, received_amount)
                VALUES (%s, %s, 10, 10000000)
                """,
                (f"GRN-{po_number}", row["id"]),
            )
    finally:
        db.close()
    return po_number


def _post_po_invoice(
    db_client: TestClient, po_number: str, invoice_no: str, series: str | None, idem: str
) -> dict[str, Any]:
    payload = _vn_einvoice_payload(invoice_no, series or "C26TAA")
    payload["vendor_tax_code"] = _PARTIAL_ID_VENDOR
    payload["po_number"] = po_number
    if series is None:
        del payload["invoice_template_code"]
        del payload["invoice_series"]
    res = db_client.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=idem),
        json=payload,
    )
    assert res.status_code == 201, res.text
    body: dict[str, Any] = res.json()
    return body


@pytest.mark.parametrize(
    ("first_series", "second_series"),
    [(None, "C26TAA"), ("C26TAA", None)],
    ids=["no-series-then-series", "series-then-no-series"],
)
def test_partial_vn_identity_is_flagged_as_possible_duplicate(
    db_client: TestClient, first_series: str | None, second_series: str | None
) -> None:
    """Same paper invoice scanned twice, series read only once: must not auto-validate twice.

    The unique index cannot catch it ('' != 'C26TAA'), so the second one is created but
    forced into Finance review with a discrepancy naming the first invoice.
    """
    po_number = _seed_received_vnd_po()
    invoice_no = f"INV-API-TEST-PD-{uuid.uuid4().hex[:8]}"

    first = _post_po_invoice(db_client, po_number, invoice_no, first_series, f"idem-{invoice_no}-1")
    assert first["status"] == "AUTO_VALIDATED", first["discrepancies"]

    second = _post_po_invoice(
        db_client, po_number, invoice_no, second_series, f"idem-{invoice_no}-2"
    )
    assert second["match_status"] == "MATCHED"
    assert second["status"] == "NEEDS_FINANCE_REVIEW"
    assert any(
        f"Possible duplicate of invoice #{first['id']}" in d for d in second["discrepancies"]
    ), second["discrepancies"]


def test_distinct_vn_series_with_same_number_are_not_flagged(db_client: TestClient) -> None:
    po_number = _seed_received_vnd_po()
    invoice_no = f"INV-API-TEST-PD-{uuid.uuid4().hex[:8]}"
    for i, series in enumerate(("C25TAA", "C26TAA")):
        body = _post_po_invoice(db_client, po_number, invoice_no, series, f"idem-{invoice_no}-{i}")
        assert body["status"] == "AUTO_VALIDATED", body["discrepancies"]
        assert not any("Possible duplicate" in d for d in body["discrepancies"])


def test_db_endpoint_without_database_url_returns_503(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    res = client.get("/api/v1/finance-ap/invoices", headers=maker_headers)
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "DATABASE_NOT_CONFIGURED"


def _usd_po1_payload_plain_numbers(suffix: str) -> dict[str, Any]:
    """Same amounts as `_usd_po1_payload`, written without trailing zeros."""
    return _usd_po1_payload(
        suffix,
        discount_amount="0",
        declared_subtotal="1000",
        declared_vat="80",
        declared_total="1080",
        line_items=[
            {"description": "Steel Plate H-Beam", "quantity": "2", "unit_price": "350"},
            {"description": "Anchor Bolts Set", "quantity": "10", "unit_price": "30"},
        ],
    )


def test_idempotency_replay_ignores_number_formatting(db_client: TestClient) -> None:
    """Regression: "1000" and "1000.00" hashed differently, so a client retry that only
    re-serialised the same amounts got 409 IDEMPOTENCY_PAYLOAD_MISMATCH instead of a replay.
    """
    suffix = uuid.uuid4().hex[:8]
    idem = f"idem-format-{suffix}"
    headers = _headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=idem)

    first = db_client.post(
        "/api/v1/finance-ap/invoices", headers=headers, json=_usd_po1_payload_plain_numbers(suffix)
    )
    assert first.status_code == 201

    retry = db_client.post(
        "/api/v1/finance-ap/invoices", headers=headers, json=_usd_po1_payload(suffix)
    )
    assert retry.status_code == 200, retry.text
    assert retry.headers.get("X-Idempotency-Replayed") == "true"
    assert retry.json()["id"] == first.json()["id"]


def test_idempotency_replay_accepts_hash_stored_before_canonicalisation(
    db_client: TestClient,
) -> None:
    """Rows written before number canonicalisation keep their old hash; replays must still match."""
    suffix = uuid.uuid4().hex[:8]
    idem = f"idem-legacy-{suffix}"
    headers = _headers(PORTAL_KEY, "u-maker-01", "MAKER", idem_key=idem)
    # Trailing zeros ("1000.00") are where the legacy hash and the normalized hash differ.
    payload = _usd_po1_payload(suffix)

    created = db_client.post("/api/v1/finance-ap/invoices", headers=headers, json=payload)
    assert created.status_code == 201
    request = InvoiceCreateRequest.model_validate(payload)
    legacy_hash = finance_ap_service._legacy_request_hash(request)
    assert legacy_hash != finance_ap_service._canonical_request_hash(request)

    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            conn.execute(
                "UPDATE invoices SET request_hash = %s WHERE id = %s",
                (legacy_hash, created.json()["id"]),
            )
    finally:
        db.close()

    replay = db_client.post("/api/v1/finance-ap/invoices", headers=headers, json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == created.json()["id"]
