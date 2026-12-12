import json
import runpy
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from fastapi.testclient import TestClient

from db_support import TEST_DSN
from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.main import create_app
from finance_ai_lab.modules.ai_extraction.providers import LocalStructuredInvoiceExtractor

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def fixture_script() -> dict[str, Any]:
    for dependency in ("reportlab", "pypdfium2", "PIL"):
        pytest.importorskip(dependency)
    return runpy.run_path(str(ROOT / "scripts/generate_einvoice_dataset.py"))


@pytest.fixture
def xml_inputs(fixture_script: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    spec = json.loads((ROOT / "evals/einvoice/spec.json").read_text(encoding="utf-8"))
    key, leaf, ca = fixture_script["fixture_certificates"](
        tmp_path / "keys", spec["seller"]["tax_code"]
    )
    trust = tmp_path / "trusted-ca.pem"
    trust.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    return {"script": fixture_script, "spec": spec, "key": key, "leaf": leaf, "trust": trust}


@pytest.fixture
def xml_client(settings: Settings, xml_inputs: dict[str, Any]) -> Iterator[TestClient]:
    probe = Database(TEST_DSN)
    try:
        probe.open()
    except Exception as exc:
        pytest.skip(f"Disposable PostgreSQL not reachable: {exc}")
    finally:
        probe.close()
    settings.database_url = TEST_DSN
    settings.company_tax_code = xml_inputs["spec"]["buyer"]["tax_code"]
    settings.einvoice_trusted_ca_pem = str(xml_inputs["trust"])
    settings.ai_min_confidence = Decimal(0)
    app = create_app(settings)
    # If XML falls through to the configured AI provider, it must fail the assertions.
    app.state.ai_provider_override = object()
    with TestClient(app) as client:
        yield client


def _upload(
    client: TestClient,
    headers: dict[str, str],
    content: bytes,
    *,
    mime: str = "application/xml",
    submit: bool = False,
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/ai-extraction/invoices",
        params={"auto_submit": str(submit).lower()},
        headers=headers,
        files={"file": ("../fixture.xml", content, mime)},
    )
    assert response.status_code in (200, 201), response.text
    document: dict[str, Any] = response.json()
    return document


def test_xml_routes_offline_and_matches_all_manifest_fields(
    xml_client: TestClient, xml_inputs: dict[str, Any], n8n_headers: dict[str, str]
) -> None:
    script = xml_inputs["script"]
    spec = xml_inputs["spec"]
    accepted = 0
    for case in spec["cases"]:
        root = script["make_invoice"](spec, case)
        expected = script["expected_fields"](root)
        script["sign_invoice"](root, xml_inputs["key"], xml_inputs["leaf"])
        content = b"\xef\xbb\xbf" + script["xml_bytes"](root)
        record = _upload(xml_client, n8n_headers, content, mime="text/xml; charset=utf-8")
        assert record["provider"] == "einvoice_xml"
        assert record["filename"] == "fixture.xml"
        assert record["input_tokens"] == record["output_tokens"] == 0
        if case.get("discount"):
            assert record["status"] == "MANUAL_ENTRY"
            assert record["validation_errors"] == ["DISCOUNT_LINE_UNSUPPORTED"]
            continue
        assert record["status"] == "EXTRACTED", record["validation_errors"]
        assert record["confidence"] == "1.000"
        payload = record["extracted_payload"]
        for field in ("discount_amount", "declared_subtotal", "declared_vat", "declared_total"):
            assert Decimal(payload.pop(field)) == Decimal(expected.pop(field))
        assert {k: payload[k] for k in expected} == expected
        accepted += 1
    assert accepted == 5


@pytest.mark.parametrize(
    ("variant", "code"),
    [
        ("doctype", "DOCTYPE_FORBIDDEN"),
        ("tampered", "INVALID_SIGNATURE"),
        ("wrong-buyer", "BUYER_TAX_CODE_MISMATCH"),
        ("multi-vat", "MULTI_VAT_RATE_UNSUPPORTED"),
        ("legacy-sha1", "UNSUPPORTED_SIGNATURE_ALGORITHM"),
        ("math", "XML_MATH_MISMATCH"),
        ("line-amount", "XML_LINE_AMOUNT_MISMATCH"),
        ("unsigned-body", "INVALID_XML_STRUCTURE"),
        ("external-ref", "INVALID_SIGNED_REFERENCE"),
        ("wrong-seller", "SELLER_CERTIFICATE_TAX_CODE_MISMATCH"),
    ],
)
def test_failed_xml_checks_block_auto_submit(
    xml_client: TestClient,
    xml_inputs: dict[str, Any],
    n8n_headers: dict[str, str],
    variant: str,
    code: str,
) -> None:
    script = xml_inputs["script"]
    spec = xml_inputs["spec"]
    root = script["make_invoice"](
        spec, spec["cases"][0], second_rate="8%" if variant == "multi-vat" else None
    )
    key, leaf = xml_inputs["key"], xml_inputs["leaf"]
    if variant == "wrong-buyer":
        root.find("DLHDon/NDHDon/NMua/MST").text = "0000000009"
    if variant == "wrong-seller":
        ca_key = script["fixture_key"](xml_inputs["trust"].parent / "keys/synthetic-ca.key")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        seller = x509.Name([x509.NameAttribute(NameOID.SERIAL_NUMBER, "0000000008")])
        leaf = script["certificate"](seller, key, leaf.issuer, ca_key, is_ca=False)
    total = root.find("DLHDon/NDHDon/TToan/TgTTTBSo")
    if variant == "math":
        total.text = str(Decimal(total.text) + 1)
    if variant == "line-amount":
        amount = root.find("DLHDon/NDHDon/DSHHDVu/HHDVu/ThTien")
        amount.text = str(Decimal(amount.text) + 1)
    script["sign_invoice"](root, key, leaf, legacy=variant == "legacy-sha1")
    if variant == "tampered":
        total.text = str(Decimal(total.text) + 1)
    if variant == "unsigned-body":
        root.insert(0, script["make_invoice"](spec, spec["cases"][1]).find("DLHDon"))
    if variant == "external-ref":
        root.find(".//ds:Reference", {"ds": script["DS"]}).set(
            "URI", "https://example.invalid/unused"
        )
    doctype = '<!DOCTYPE HDon [<!ENTITY sample "lab">]>' if variant == "doctype" else None
    record = _upload(xml_client, n8n_headers, script["xml_bytes"](root, doctype), submit=True)
    assert record["status"] == "MANUAL_ENTRY"
    assert Decimal(record["confidence"]) == 0
    assert record["linked_invoice_id"] is None
    assert record["extracted_payload"] is None
    assert record["validation_errors"][0].split(":")[0] == code


def test_sha1_opt_in_and_ca_change_recheck_previously_verified_xml(
    xml_client: TestClient,
    settings: Settings,
    xml_inputs: dict[str, Any],
    n8n_headers: dict[str, str],
) -> None:
    script = xml_inputs["script"]
    spec = xml_inputs["spec"]
    root = script["make_invoice"](spec, spec["cases"][0])
    script["sign_invoice"](root, xml_inputs["key"], xml_inputs["leaf"], legacy=True)
    content = script["xml_bytes"](root)
    settings.einvoice_allow_sha1 = True
    first = _upload(xml_client, n8n_headers, content)
    assert first["status"] == "EXTRACTED", first["validation_errors"]
    replay = _upload(xml_client, n8n_headers, content)
    assert replay["deduplicated"] is True
    assert replay["id"] == first["id"]
    _, _, other_ca = script["fixture_certificates"](
        xml_inputs["trust"].parent / "other-keys", spec["seller"]["tax_code"]
    )
    xml_inputs["trust"].write_bytes(other_ca.public_bytes(serialization.Encoding.PEM))
    rejected = _upload(xml_client, n8n_headers, content, submit=True)
    assert rejected["status"] == "MANUAL_ENTRY"
    assert rejected["validation_errors"] == ["INVALID_SIGNER_CERTIFICATE"]
    assert rejected["deduplicated"] is False


def test_xml_upload_rejects_spoofing_and_malformed_xml(
    xml_client: TestClient, n8n_headers: dict[str, str]
) -> None:
    url = "/api/v1/ai-extraction/invoices"
    for content, mime, expected in (
        (b"%PDF-nonxml", "application/xml", 422),
        (b"<HDon/>", "text/plain", 415),
    ):
        response = xml_client.post(
            url, headers=n8n_headers, files={"file": ("fixture", content, mime)}
        )
        assert response.status_code == expected
    malformed = _upload(xml_client, n8n_headers, b"<HDon>")
    assert malformed["status"] == "MANUAL_ENTRY"
    assert malformed["validation_errors"] == ["MALFORMED_XML"]


def test_xml_then_padded_ocr_cannot_create_second_ledger_invoice(
    xml_client: TestClient, xml_inputs: dict[str, Any], n8n_headers: dict[str, str]
) -> None:
    script = xml_inputs["script"]
    spec = xml_inputs["spec"]
    root = script["make_invoice"](spec, spec["cases"][0])
    script["sign_invoice"](root, xml_inputs["key"], xml_inputs["leaf"])
    xml = _upload(xml_client, n8n_headers, script["xml_bytes"](root), submit=True)
    assert xml["status"] == "SUBMITTED", xml["validation_errors"]
    assert xml["linked_invoice_id"] is not None
    assert xml["extracted_payload"]["invoice_no"] == "101"

    cast(FastAPI, xml_client.app).state.ai_provider_override = LocalStructuredInvoiceExtractor()
    ocr = """INVOICE_NO: 00000101
VENDOR_TAX_CODE: 0000000001
INVOICE_TEMPLATE_CODE: 1
INVOICE_SERIES: C26TMA
CURRENCY: VND
VAT_RATE: 0.10
SUBTOTAL: 3350000
VAT: 335000
TOTAL: 3685000
ITEM: Steel plate | 2 | 1350000
ITEM: Anchor bolt | 10 | 65000
"""
    result = xml_client.post(
        "/api/v1/ai-extraction/invoices?auto_submit=true",
        headers=n8n_headers,
        files={"file": ("ocr.txt", ocr.encode(), "text/plain")},
    )
    assert result.status_code == 409, result.text
    assert result.json()["error"]["code"] == "DUPLICATE_INVOICE"
