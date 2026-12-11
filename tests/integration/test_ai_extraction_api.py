"""End-to-end HTTP + PostgreSQL 16 integration tests for /api/v1/ai-extraction."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from db_support import TEST_DSN, allow_audit_purge
from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.main import create_app

N8N_KEY = "test-n8n-api-key-minimum-32-characters-long"
PORTAL_KEY = "test-portal-api-key-minimum-32-characters-long"


@pytest.fixture
def ai_db_client() -> Iterator[TestClient]:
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
                conn.execute("DELETE FROM ai_extractions WHERE filename LIKE 'test_ai_%'")
                conn.execute(
                    """
                    DELETE FROM erp_outbox
                    WHERE aggregate_id IN (
                        SELECT id FROM invoices WHERE invoice_no LIKE 'INV-AI-E2E-%'
                    )
                    """
                )
                allow_audit_purge(conn)
                conn.execute(
                    """
                    DELETE FROM approval_logs
                    WHERE invoice_id IN (
                        SELECT id FROM invoices WHERE invoice_no LIKE 'INV-AI-E2E-%'
                    )
                    """
                )
                conn.execute("DELETE FROM invoices WHERE invoice_no LIKE 'INV-AI-E2E-%'")
            db.close()


def _portal_headers(actor_id: str, role: str) -> dict[str, str]:
    return {
        "X-API-Key": PORTAL_KEY,
        "X-Actor-Id": actor_id,
        "X-Actor-Role": role,
    }


def _n8n_headers() -> dict[str, str]:
    return {"X-API-Key": N8N_KEY}


def test_upload_extract_and_sha256_dedup_replay(ai_db_client: TestClient) -> None:
    suffix = uuid.uuid4().hex[:8]
    content = (
        f"INVOICE_NO: INV-AI-E2E-{suffix}\n"
        "VENDOR_TAX_CODE: 0301234567\n"
        "PO_NUMBER: PO-PEB-2026-001\n"
        "CURRENCY: USD\n"
        "EXCHANGE_RATE: 25450\n"
        "VAT_RATE: 0.08\n"
        "SUBTOTAL: 1000.00\n"
        "VAT: 80.00\n"
        "TOTAL: 1080.00\n"
        "ITEM: Steel Plate 10mm | 2 | 250.00\n"
        "ITEM: Anchor Bolts M24 | 10 | 50.00\n"
    ).encode()

    # 1st upload -> 201 Created
    r1 = ai_db_client.post(
        "/api/v1/ai-extraction/invoices",
        headers=_portal_headers("u-maker-ai", "MAKER"),
        files={"file": (f"test_ai_{suffix}.txt", content, "text/plain")},
    )
    assert r1.status_code == 201, r1.text
    b1 = r1.json()
    assert b1["status"] == "EXTRACTED"
    assert b1["deduplicated"] is False
    assert b1["input_tokens"] > 0
    assert b1["output_tokens"] > 0
    assert b1["math_preview"]["suggested_status"] == "AUTO_VALIDATED"

    # 2nd identical upload -> 200 OK + X-Extraction-Deduplicated: true, same DB row
    r2 = ai_db_client.post(
        "/api/v1/ai-extraction/invoices",
        headers=_portal_headers("u-maker-ai", "MAKER"),
        files={"file": (f"test_ai_{suffix}_copy.txt", content, "text/plain")},
    )
    assert r2.status_code == 200, r2.text
    assert r2.headers.get("X-Extraction-Deduplicated") == "true"
    b2 = r2.json()
    assert b2["id"] == b1["id"]
    assert b2["file_sha256"] == b1["file_sha256"]
    assert b2["deduplicated"] is True

    # Fetch detail by ID
    detail = ai_db_client.get(
        f"/api/v1/ai-extraction/extractions/{b1['id']}",
        headers=_portal_headers("u-checker-ai", "CHECKER"),
    )
    assert detail.status_code == 200
    assert detail.json()["file_sha256"] == b1["file_sha256"]


def test_n8n_auto_submit_links_extraction_to_3way_matched_invoice(
    ai_db_client: TestClient,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    content = (
        f"INVOICE_NO: INV-AI-E2E-{suffix}\n"
        "VENDOR_TAX_CODE: 0301234567\n"
        "PO_NUMBER: PO-PEB-2026-001\n"
        "CURRENCY: USD\n"
        "EXCHANGE_RATE: 25450\n"
        "VAT_RATE: 0.08\n"
        "SUBTOTAL: 1000.00\n"
        "VAT: 80.00\n"
        "TOTAL: 1080.00\n"
        "ITEM: Steel Plate 10mm | 2 | 250.00\n"
        "ITEM: Anchor Bolts M24 | 10 | 50.00\n"
    ).encode()

    res = ai_db_client.post(
        "/api/v1/ai-extraction/invoices?auto_submit=true",
        headers=_n8n_headers(),
        files={"file": (f"test_ai_auto_{suffix}.txt", content, "text/plain")},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "SUBMITTED"
    assert body["linked_invoice_id"] is not None
    assert body["created_by"] == "svc-n8n"

    # Verify downstream finance_ap invoice was created & 3-way matched cleanly
    assert body["linked_invoice_status"] == "AUTO_VALIDATED"
    assert body["linked_invoice_discrepancies"] == []
    inv_res = ai_db_client.get(
        f"/api/v1/finance-ap/invoices/{body['linked_invoice_id']}",
        headers=_portal_headers("u-checker-01", "CHECKER"),
    )
    assert inv_res.status_code == 200, inv_res.text
    inv = inv_res.json()["invoice"]
    assert inv["invoice_no"] == f"INV-AI-E2E-{suffix}"
    assert inv["match_status"] == "MATCHED"
    assert inv["status"] == "AUTO_VALIDATED"
    assert inv["created_by"] == "svc-n8n"


def test_blurry_upload_falls_back_to_manual_entry_and_metrics_rbac(
    ai_db_client: TestClient,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    blurry = (
        f"# scan-{suffix}\nINVOICE_NO: INV-AI-E2E-BLUR\nVENDOR_TAX_CODE: ???\nTOTAL: UNREADABLE\n"
    ).encode()

    res = ai_db_client.post(
        "/api/v1/ai-extraction/invoices?auto_submit=true",
        headers=_n8n_headers(),
        files={"file": (f"test_ai_blur_{suffix}.txt", blurry, "text/plain")},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "MANUAL_ENTRY"
    assert body["linked_invoice_id"] is None
    assert len(body["validation_errors"]) >= 1

    # N8N_BOT cannot read FinOps metrics (RBAC: CHECKER/ADMIN only)
    forbidden = ai_db_client.get("/api/v1/ai-extraction/metrics", headers=_n8n_headers())
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN_ROLE"

    # CHECKER gets full FinOps summary
    metrics = ai_db_client.get(
        "/api/v1/ai-extraction/metrics",
        headers=_portal_headers("u-checker-01", "CHECKER"),
    )
    assert metrics.status_code == 200, metrics.text
    m = metrics.json()
    assert m["total_extractions"] >= 1
    assert m["manual_entry_count"] >= 1
    assert m["total_input_tokens"] >= 1


def test_spoofed_pdf_magic_bytes_returns_422(ai_db_client: TestClient) -> None:
    res = ai_db_client.post(
        "/api/v1/ai-extraction/invoices",
        headers=_portal_headers("u-maker-01", "MAKER"),
        files={"file": ("test_ai_spoof.pdf", b"not-a-pdf-header", "application/pdf")},
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "INVALID_FILE_SIGNATURE"


def test_auto_submit_exposes_needs_review_when_math_valid_but_no_po(
    ai_db_client: TestClient,
) -> None:
    """Regression: n8n Switch must see linked_invoice_status=NEEDS_FINANCE_REVIEW
    even when math_preview.suggested_status is AUTO_VALIDATED (e.g. Non-PO or PO mismatch).
    """
    suffix = uuid.uuid4().hex[:8]
    content = (
        f"INVOICE_NO: INV-AI-E2E-{suffix}\n"
        "VENDOR_TAX_CODE: 0301234567\n"
        "CURRENCY: VND\n"
        "VAT_RATE: 0.08\n"
        "SUBTOTAL: 1000000\n"
        "VAT: 80000\n"
        "TOTAL: 1080000\n"
        "ITEM: Consulting Fee | 1 | 1000000\n"
    ).encode()

    res = ai_db_client.post(
        "/api/v1/ai-extraction/invoices?auto_submit=true",
        headers=_n8n_headers(),
        files={"file": (f"test_ai_nopo_{suffix}.txt", content, "text/plain")},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "SUBMITTED"
    assert body["math_preview"]["suggested_status"] == "AUTO_VALIDATED"
    assert body["linked_invoice_id"] is not None
    assert body["linked_invoice_status"] == "NEEDS_FINANCE_REVIEW"
    assert any("Non-PO" in d for d in body["linked_invoice_discrepancies"])


def test_ai_extraction_fails_closed_503_when_database_not_configured() -> None:
    settings = Settings(
        _env_file=None,
        n8n_api_key=SecretStr(N8N_KEY),
        portal_api_key=SecretStr(PORTAL_KEY),
        database_url=None,
    )
    with TestClient(create_app(settings=settings)) as client:
        res = client.get("/api/v1/ai-extraction/metrics", headers=_portal_headers("u-1", "CHECKER"))
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "DATABASE_NOT_CONFIGURED"
