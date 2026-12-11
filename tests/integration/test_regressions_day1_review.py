"""Regression tests for the defects found in the Day 1 review (2026-12-10).

Each test reproduces the input that produced a wrong result before the fix.
"""

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from finance_ai_lab.core.config import Settings
from finance_ai_lab.main import create_app

VALIDATE_URL = "/api/v1/finance-ap/invoices/validate"
APPROVAL_URL = "/api/v1/finance-ap/invoices/approval-check"
APPROVE_BODY = {"invoice_no": "INV-1", "created_by": "x"}


def usd_invoice(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "invoice_no": "INV-2026-0001",
        "vendor_tax_code": "0301234567",
        "currency": "USD",
        "exchange_rate": "25450",
        "vat_rate": "0.08",
        "declared_subtotal": "1000.00",
        "declared_vat": "80.00",
        "declared_total": "1080.00",
        "line_items": [{"description": "Steel Plate", "quantity": "2", "unit_price": "500.00"}],
    }
    payload.update(overrides)
    return payload


# --- Defect 1: role was self-declared through X-Actor-Role with one shared key ---------


def test_n8n_key_cannot_self_declare_checker_to_approve(
    client: TestClient, n8n_headers: dict[str, str]
) -> None:
    headers = {**n8n_headers, "X-Actor-Id": "someone", "X-Actor-Role": "checker"}
    res = client.post(APPROVAL_URL, headers=headers, json=APPROVE_BODY)
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "FORBIDDEN_ROLE"


def test_n8n_key_always_acts_as_bot_identity(
    client: TestClient, n8n_headers: dict[str, str]
) -> None:
    headers = {**n8n_headers, "X-Actor-Id": "u-checker-02", "X-Actor-Role": "CHECKER"}
    res = client.post(VALIDATE_URL, headers=headers, json=usd_invoice())
    assert res.status_code == 200
    assert res.json()["actor_id"] == "svc-n8n"


def test_portal_cannot_assert_bot_role(client: TestClient, maker_headers: dict[str, str]) -> None:
    headers = {**maker_headers, "X-Actor-Role": "N8N_BOT"}
    res = client.post(VALIDATE_URL, headers=headers, json=usd_invoice())
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "INVALID_ACTOR_ROLE"


def test_blank_actor_id_is_rejected(client: TestClient, checker_headers: dict[str, str]) -> None:
    headers = {**checker_headers, "X-Actor-Id": "   "}
    res = client.post(APPROVAL_URL, headers=headers, json=APPROVE_BODY)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "MISSING_ACTOR_HEADERS"


# --- Defect 6: non-ASCII API key crashed secrets.compare_digest with a 500 ---------------


def test_non_ascii_api_key_returns_401_not_500(client: TestClient) -> None:
    headers = {b"X-API-Key": b"\xe9not-a-key", b"X-Actor-Id": b"u-1", b"X-Actor-Role": b"MAKER"}
    res = client.post(VALIDATE_URL, headers=headers, json=usd_invoice())
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "UNAUTHORIZED_API_KEY"


# --- Defect 2: USD/THB without exchange_rate silently used rate 1 ------------------------


def test_foreign_currency_without_exchange_rate_returns_422(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    payload = usd_invoice()
    del payload["exchange_rate"]
    res = client.post(VALIDATE_URL, headers=maker_headers, json=payload)
    assert res.status_code == 422
    assert any("exchange_rate" in f["msg"] for f in res.json()["error"]["fields"])


def test_foreign_currency_with_rate_one_returns_422(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    res = client.post(VALIDATE_URL, headers=maker_headers, json=usd_invoice(exchange_rate="1"))
    assert res.status_code == 422


# --- Defect 4: oversized Decimal raised InvalidOperation -> 500 without X-Request-ID ------


def test_oversized_quantity_returns_422_not_500(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    lines = [{"description": "x", "quantity": "1E+30", "unit_price": "1"}]
    res = client.post(VALIDATE_URL, headers=maker_headers, json=usd_invoice(line_items=lines))
    assert res.status_code == 422


def test_unhandled_error_keeps_request_id_header(settings: Settings) -> None:
    app: FastAPI = create_app(settings)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("simulated bug")

    res = TestClient(app, raise_server_exceptions=False).get(
        "/boom", headers={"X-Request-ID": "req-test-500"}
    )
    assert res.status_code == 500
    assert res.headers["X-Request-ID"] == "req-test-500"
    assert res.json()["request_id"] == "req-test-500"
    assert res.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "simulated bug" not in res.text


# --- Defect 5: tax code accepted '1-2-3-4-5-6' and Unicode digits ------------------------


def test_malformed_tax_codes_return_422(client: TestClient, maker_headers: dict[str, str]) -> None:
    for tax_code in ("1-2-3-4-5-6", "٠٣٠١٢٣٤٥٦٧", "030123456", "0301234567-01"):
        res = client.post(
            VALIDATE_URL, headers=maker_headers, json=usd_invoice(vendor_tax_code=tax_code)
        )
        assert res.status_code == 422, tax_code


# --- Section 6: VND has no minor unit -----------------------------------------------------


def test_vnd_declared_amount_with_fraction_returns_422(
    client: TestClient, maker_headers: dict[str, str]
) -> None:
    payload = usd_invoice(
        currency="VND",
        declared_subtotal="1000.5",
        declared_vat="80.04",
        declared_total="1080.54",
        line_items=[{"description": "x", "quantity": "1", "unit_price": "1000.5"}],
    )
    del payload["exchange_rate"]
    res = client.post(VALIDATE_URL, headers=maker_headers, json=payload)
    assert res.status_code == 422
