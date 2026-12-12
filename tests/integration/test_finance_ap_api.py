from typing import Any

from fastapi.testclient import TestClient

from db_support import TEST_DSN
from finance_ai_lab.core.config import Settings
from finance_ai_lab.main import create_app


def build_invoice_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "invoice_no": "INV-2026-0001",
        "vendor_tax_code": "0301234567",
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


def test_health_attaches_request_id(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert res.headers.get("X-Request-ID")


def test_ready_reports_db_ok(settings: Settings) -> None:
    db_settings = settings.model_copy(update={"database_url": TEST_DSN})
    with TestClient(create_app(db_settings)) as db_client:
        res = db_client.get("/ready")
    assert res.status_code == 200
    assert res.json() == {"status": "ready", "db": "ok"}


def test_ready_returns_503_when_db_disabled(settings: Settings) -> None:
    disabled = settings.model_copy(update={"database_url": None})
    with TestClient(create_app(disabled)) as disabled_client:
        res = disabled_client.get("/ready")
    assert res.status_code == 503
    assert res.json() == {"status": "not_ready", "db": "disabled"}


def test_missing_api_key_returns_401(client: TestClient) -> None:
    res = client.post("/api/v1/finance-ap/invoices/validate", json=build_invoice_payload())
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "UNAUTHORIZED_API_KEY"


def test_extra_field_returns_422(client: TestClient, maker_headers: dict[str, str]) -> None:
    res = client.post(
        "/api/v1/finance-ap/invoices/validate",
        headers=maker_headers,
        json=build_invoice_payload(rogue_field="blocked"),
    )
    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert any(f["loc"].endswith("rogue_field") for f in error["fields"])


def test_discount_greater_than_subtotal_returns_422(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    res = client.post(
        "/api/v1/finance-ap/invoices/validate",
        headers=maker_headers,
        json=build_invoice_payload(discount_amount="1500.00"),
    )
    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert any("discount_amount cannot exceed" in f["msg"] for f in error["fields"])


def test_math_mismatch_flags_finance_review(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    res = client.post(
        "/api/v1/finance-ap/invoices/validate",
        headers=maker_headers,
        json=build_invoice_payload(declared_total="1099.00"),
    )
    assert res.status_code == 200
    data = res.json()
    assert data["is_valid_math"] is False
    assert data["suggested_status"] == "NEEDS_FINANCE_REVIEW"


def test_maker_cannot_call_approval_endpoint(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    res = client.post(
        "/api/v1/finance-ap/invoices/approval-check",
        headers=maker_headers,
        json={"invoice_no": "INV-1", "created_by": "someone-else"},
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "FORBIDDEN_ROLE"


def test_checker_cannot_self_approve_sod(
    client: TestClient, checker_headers: dict[str, str]
) -> None:
    res = client.post(
        "/api/v1/finance-ap/invoices/approval-check",
        headers=checker_headers,
        json={"invoice_no": "INV-1", "created_by": "u-checker-02"},
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "SOD_VIOLATION"


def test_checker_approves_other_makers_invoice(
    client: TestClient, checker_headers: dict[str, str]
) -> None:
    res = client.post(
        "/api/v1/finance-ap/invoices/approval-check",
        headers=checker_headers,
        json={"invoice_no": "INV-1", "created_by": "u-maker-01"},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "APPROVED"
    assert res.json()["approved_by"] == "u-checker-02"
