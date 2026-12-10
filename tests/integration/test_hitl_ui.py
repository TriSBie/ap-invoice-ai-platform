import re

from fastapi.testclient import TestClient

from finance_ai_lab.core.config import Settings
from finance_ai_lab.main import create_app

SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
EXTERNAL_SCRIPT_RE = re.compile(r"<script\b[^>]*\bsrc\s*=", re.IGNORECASE)
EXTERNAL_LINK_RE = re.compile(r"""<link\b[^>]*\bhref\s*=\s*["']https?://""", re.IGNORECASE)
UNSAFE_DOM_SINKS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write")


def test_hitl_page_serves_html_with_security_headers(settings: Settings) -> None:
    client = TestClient(create_app(settings))
    res = client.get("/hitl")

    assert res.status_code == 200
    assert "text/html" in res.headers.get("content-type", "").lower()
    assert res.headers.get("X-Content-Type-Options") == "nosniff"
    assert "no-store" in res.headers.get("Cache-Control", "").lower()
    assert res.headers.get("X-Request-ID")


def test_hitl_page_wires_key_api_endpoints(settings: Settings) -> None:
    client = TestClient(create_app(settings))
    res = client.get("/hitl")

    assert res.status_code == 200
    html = res.text

    expected_endpoints = (
        "/api/v1/finance-ap/invoices",
        "/api/v1/ai-extraction/invoices",
        "/api/v1/ai-extraction/metrics",
        "/api/v1/ai-extraction/extractions",
        "/api/v1/erp-integration/reconciliation",
        "/api/v1/erp-integration/outbox",
        "/api/v1/erp-integration/outbox/dispatch",
    )
    for endpoint in expected_endpoints:
        assert endpoint in html, f"Expected endpoint {endpoint!r} in /hitl console"


def test_hitl_script_avoids_innerhtml_and_external_cdn(settings: Settings) -> None:
    client = TestClient(create_app(settings))
    res = client.get("/hitl")

    assert res.status_code == 200
    html = res.text

    assert not EXTERNAL_SCRIPT_RE.search(html), "HITL console must not load external CDN scripts"
    assert not EXTERNAL_LINK_RE.search(html), "HITL console must not load external CDN stylesheets"

    scripts = SCRIPT_BLOCK_RE.findall(html)
    assert scripts, "Expected inline script block in /hitl console"
    combined_script = "\n".join(scripts)

    for sink in UNSAFE_DOM_SINKS:
        assert sink not in combined_script, f"Forbidden DOM sink {sink!r} found in /hitl script"

    assert "document.createElement" in combined_script
    assert "textContent" in combined_script
    assert "sessionStorage" in combined_script


def test_hitl_page_contains_no_hardcoded_secrets(settings: Settings) -> None:
    client = TestClient(create_app(settings))
    res = client.get("/hitl")

    assert res.status_code == 200
    html = res.text

    disallowed_tokens = (
        settings.portal_api_key.get_secret_value(),
        settings.n8n_api_key.get_secret_value(),
        "dev-portal-",
        "dev-n8n-",
        "AIzaSy",
        "change-me",
    )
    for token in disallowed_tokens:
        assert token not in html, f"Disallowed hardcoded credential marker {token!r} found in /hitl"
