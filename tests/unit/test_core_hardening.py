"""Unit tests for core security and ledger hardening controls."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import MutableMapping
from decimal import Decimal
from typing import Annotated, Any

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.exceptions import register_exception_handlers
from finance_ai_lab.core.middleware import RequestContextMiddleware
from finance_ai_lab.core.money import MAX_NUMERIC_18_2, fits_ledger_numeric_18_2
from finance_ai_lab.core.security import (
    N8N_ACTOR_ID,
    ActorContext,
    ActorRole,
    ApiClient,
    get_actor,
)

PORTAL_KEY = "portal-hardening-key-0123456789abcdef"
N8N_KEY = "n8n-hardening-key-0123456789abcdefgh"


def _build_tiny_app() -> FastAPI:
    app = FastAPI()
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        n8n_api_key=N8N_KEY,
        portal_api_key=PORTAL_KEY,
    )
    from finance_ai_lab.core.config import get_settings

    app.dependency_overrides[get_settings] = lambda: test_settings
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    @app.get("/ping")
    def ping(request: Request) -> dict[str, str]:
        return {"request_id": str(request.state.request_id)}

    @app.get("/whoami")
    def whoami(actor: Annotated[ActorContext, Depends(get_actor)]) -> dict[str, str]:
        return {"actor_id": actor.actor_id, "role": actor.role.value}

    return app


def _call_asgi_with_raw_request_id(app: FastAPI, raw_value: bytes) -> dict[str, str]:
    """Invoke the ASGI app directly so CRLF header bytes bypass httpx client validation."""
    response_headers: dict[str, str] = {}

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            for key, val in message["headers"]:
                response_headers[key.decode("latin-1").lower()] = val.decode("latin-1")

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/ping",
        "raw_path": b"/ping",
        "query_string": b"",
        "headers": [(b"x-request-id", raw_value)],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    asyncio.run(app(scope, receive, send))
    return response_headers


# --- 1. fits_ledger_numeric_18_2 ---------------------------------------------------------


def test_fits_ledger_numeric_18_2_accepts_bounds_and_multiple_values() -> None:
    assert fits_ledger_numeric_18_2(Decimal("0")) is True
    assert fits_ledger_numeric_18_2(Decimal("0.00"), Decimal("12345.67"), MAX_NUMERIC_18_2) is True


@pytest.mark.parametrize(
    "bad_value",
    [
        Decimal("-0.01"),
        MAX_NUMERIC_18_2 + Decimal("0.01"),
        Decimal("1E+20"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ],
)
def test_fits_ledger_numeric_18_2_rejects_out_of_range_or_non_finite(bad_value: Decimal) -> None:
    assert fits_ledger_numeric_18_2(bad_value) is False
    assert fits_ledger_numeric_18_2(Decimal("100.00"), bad_value) is False


# --- 2. X-Request-ID sanitization --------------------------------------------------------


def test_request_id_accepts_safe_values_up_to_64_chars() -> None:
    client = TestClient(_build_tiny_app())
    valid_64 = "aA0._-" * 10 + "1234"
    assert len(valid_64) == 64

    res = client.get("/ping", headers={"X-Request-ID": valid_64})
    assert res.status_code == 200
    assert res.headers["X-Request-ID"] == valid_64
    assert res.json()["request_id"] == valid_64


@pytest.mark.parametrize(
    "bad_request_id",
    [
        "",
        "a" * 65,
        "req with spaces",
        "req;injected=1",
        "../etc/passwd",
        "req/slash",
    ],
)
def test_request_id_replaces_oversize_or_invalid_headers_with_uuid4(bad_request_id: str) -> None:
    client = TestClient(_build_tiny_app())
    res = client.get("/ping", headers={"X-Request-ID": bad_request_id})
    assert res.status_code == 200

    assigned = res.headers["X-Request-ID"]
    assert assigned != bad_request_id
    assert res.json()["request_id"] == assigned
    parsed = uuid.UUID(assigned)
    assert parsed.version == 4


@pytest.mark.parametrize(
    "crlf_payload",
    [
        b"req-1\r\nX-Injected: evil",
        b"req-1\n",
        b"req-1\r",
    ],
)
def test_request_id_blocks_crlf_injection_and_generates_uuid4(crlf_payload: bytes) -> None:
    headers = _call_asgi_with_raw_request_id(_build_tiny_app(), crlf_payload)
    assigned = headers["x-request-id"]
    assert "\r" not in assigned
    assert "\n" not in assigned
    assert "x-injected" not in headers
    parsed = uuid.UUID(assigned)
    assert parsed.version == 4


# --- 3. X-Actor-Id validation ------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_actor", "expected_actor"),
    [
        ("u-maker-01", "u-maker-01"),
        ("  alice.smith@pebsteel.com  ", "alice.smith@pebsteel.com"),
        ("dept:ap_01", "dept:ap_01"),
        ("a" * 64, "a" * 64),
    ],
)
def test_actor_id_accepts_valid_identifiers(raw_actor: str, expected_actor: str) -> None:
    client = TestClient(_build_tiny_app())
    res = client.get(
        "/whoami",
        headers={"X-API-Key": PORTAL_KEY, "X-Actor-Id": raw_actor, "X-Actor-Role": "MAKER"},
    )
    assert res.status_code == 200
    assert res.json() == {"actor_id": expected_actor, "role": "MAKER"}


@pytest.mark.parametrize(
    "bad_actor",
    [
        "a" * 65,
        "alice bob",
        "alice;drop",
        "../admin",
        "user/1",
    ],
)
def test_actor_id_rejects_oversize_and_illegal_chars_with_400(bad_actor: str) -> None:
    client = TestClient(_build_tiny_app())
    res = client.get(
        "/whoami",
        headers={"X-API-Key": PORTAL_KEY, "X-Actor-Id": bad_actor, "X-Actor-Role": "MAKER"},
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "INVALID_ACTOR_ID"


@pytest.mark.parametrize(
    "control_actor",
    [
        "u-maker\r\nX-Injected: 1",
        "u-maker\n",
        "u-maker\x00admin",
        "u-maker\t01",
    ],
)
def test_actor_id_rejects_control_characters_with_400(control_actor: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        get_actor(
            client=ApiClient.PORTAL,
            x_actor_id=control_actor,
            x_actor_role="MAKER",
        )
    assert exc_info.value.status_code == 400
    assert isinstance(exc_info.value.detail, dict)
    assert exc_info.value.detail["code"] == "INVALID_ACTOR_ID"


def test_actor_id_blank_still_returns_401_missing_actor_headers() -> None:
    client = TestClient(_build_tiny_app())
    res = client.get(
        "/whoami",
        headers={"X-API-Key": PORTAL_KEY, "X-Actor-Id": "   ", "X-Actor-Role": "MAKER"},
    )
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "MISSING_ACTOR_HEADERS"


def test_n8n_client_ignores_actor_headers_even_if_malformed() -> None:
    actor = get_actor(
        client=ApiClient.N8N,
        x_actor_id="bad\r\nactor" * 20,
        x_actor_role="CHECKER",
    )
    assert actor == ActorContext(actor_id=N8N_ACTOR_ID, role=ActorRole.N8N_BOT)
