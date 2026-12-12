"""Verify and map the seller-signed Vietnamese e-invoice profile."""

import base64
import hmac
import re
import time
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from cryptography.x509.verification import (
    Criticality,
    ExtensionPolicy,
    PolicyBuilder,
    Store,
    VerificationError,
)
from lxml import etree  # type: ignore[import-untyped]
from pydantic import ValidationError

from finance_ai_lab.core.money import MONEY_CONTEXT, Currency, currency_quantum, round_money
from finance_ai_lab.modules.ai_extraction.providers import ProviderRawResult
from finance_ai_lab.modules.finance_ap.schemas import (
    MAX_LINE_ITEMS,
    InvoiceLineItemDTO,
    InvoiceValidateRequest,
)

DS = "{http://www.w3.org/2000/09/xmldsig#}"
EXCLUSIVE_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
INCLUSIVE_C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
RSA_SHA1 = "http://www.w3.org/2000/09/xmldsig#rsa-sha1"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
SHA1 = "http://www.w3.org/2000/09/xmldsig#sha1"


class XmlInvoiceError(ValueError):
    """A stable code surfaced in extraction validation_errors."""


def _one(parent: etree._Element, name: str) -> etree._Element:
    elements = parent.findall(name)
    if len(elements) != 1:
        raise XmlInvoiceError("INVALID_XML_STRUCTURE")
    return elements[0]


def _text(parent: etree._Element, name: str, default: str | None = None) -> str:
    if default is not None and parent.find(name) is None:
        return default
    node = _one(parent, name)
    if len(node) or not node.text or not node.text.strip():
        raise XmlInvoiceError("INVALID_XML_STRUCTURE")
    return str(node.text).strip()


def _encoded(value: str) -> bytes:
    return base64.b64decode("".join(value.split()), validate=True)


def _method(parent: etree._Element, name: str) -> str:
    node = _one(parent, name)
    if len(node) or node.text and node.text.strip():
        raise XmlInvoiceError("UNSUPPORTED_SIGNATURE_ALGORITHM")
    return str(node.get("Algorithm", ""))


def _canonical(node: etree._Element, algorithm: str) -> bytes:
    if algorithm not in {EXCLUSIVE_C14N, INCLUSIVE_C14N}:
        raise XmlInvoiceError("UNSUPPORTED_SIGNATURE_ALGORITHM")
    return bytes(
        etree.tostring(
            node, method="c14n", exclusive=algorithm == EXCLUSIVE_C14N, with_comments=False
        )
    )


def _tax_code(value: str) -> str:
    try:
        return InvoiceValidateRequest.normalize_tax_code(value)
    except ValueError as exc:
        raise XmlInvoiceError("INVALID_TAX_CODE") from exc


def _signing_certificate(
    signature: etree._Element, ca_bundle: list[x509.Certificate]
) -> x509.Certificate:
    key_info = _one(signature, f"{DS}KeyInfo")
    data = _one(key_info, f"{DS}X509Data")
    certs = data.findall(f"{DS}X509Certificate")
    if not 1 <= len(certs) <= 6 or len(key_info) != 1 or len(certs) != len(data):
        raise XmlInvoiceError("INVALID_SIGNER_CERTIFICATE")
    try:
        chain = [x509.load_der_x509_certificate(_encoded(str(cert.text or ""))) for cert in certs]
        leaf = chain[0]
        usage = leaf.extensions.get_extension_for_class(x509.KeyUsage).value
        if not usage.digital_signature:
            raise XmlInvoiceError("INVALID_SIGNER_CERTIFICATE")
        # Invoice certificates identify the business in the subject, so a TLS SAN is optional.
        ee_policy = ExtensionPolicy.webpki_defaults_ee().may_be_present(
            x509.SubjectAlternativeName, Criticality.AGNOSTIC, None
        )
        verifier = (
            PolicyBuilder()
            .store(Store(ca_bundle))
            .max_chain_depth(4)
            .extension_policies(ca_policy=ExtensionPolicy.webpki_defaults_ca(), ee_policy=ee_policy)
            .build_client_verifier()
        )
        verifier.verify(leaf, chain[1:])
    except (ValueError, x509.ExtensionNotFound, VerificationError) as exc:
        raise XmlInvoiceError("INVALID_SIGNER_CERTIFICATE") from exc
    return leaf


def _verify_body(
    root: etree._Element, ca_bundle: list[x509.Certificate], allow_sha1: bool
) -> tuple[etree._Element, x509.Certificate]:
    if root.tag != "HDon":
        raise XmlInvoiceError("INVALID_XML_STRUCTURE")
    body = _one(root, "DLHDon")
    signatures = root.findall(f"DSCKS/NBan/{DS}Signature")
    if not signatures:
        raise XmlInvoiceError("MISSING_SELLER_SIGNATURE")
    signature = _one(_one(_one(root, "DSCKS"), "NBan"), f"{DS}Signature")
    info = _one(signature, f"{DS}SignedInfo")
    ref = _one(info, f"{DS}Reference")
    body_id = body.get("Id")
    if (
        not body_id
        or ref.get("URI") != f"#{body_id}"
        or len(info) != 3
        or len(ref) != 3
        or sum(element.get("Id") == body_id for element in root.iter()) != 1
    ):
        raise XmlInvoiceError("INVALID_SIGNED_REFERENCE")
    transforms = _one(ref, f"{DS}Transforms")
    if len(transforms) != 1:
        raise XmlInvoiceError("UNSUPPORTED_SIGNATURE_ALGORITHM")
    transform = _method(transforms, f"{DS}Transform")
    canonicalization = _method(info, f"{DS}CanonicalizationMethod")
    methods = (
        _method(info, f"{DS}SignatureMethod"),
        _method(ref, f"{DS}DigestMethod"),
    )
    if methods == (RSA_SHA256, SHA256):
        algorithm: hashes.HashAlgorithm = hashes.SHA256()
    elif allow_sha1 and methods == (RSA_SHA1, SHA1):
        algorithm = hashes.SHA1()  # noqa: S303 - explicit legacy XML signature opt-in
    else:
        raise XmlInvoiceError("UNSUPPORTED_SIGNATURE_ALGORITHM")

    body_bytes = _canonical(body, transform)
    digest = hashes.Hash(algorithm)
    digest.update(body_bytes)
    if not hmac.compare_digest(digest.finalize(), _encoded(_text(ref, f"{DS}DigestValue"))):
        raise XmlInvoiceError("INVALID_SIGNATURE")

    leaf = _signing_certificate(signature, ca_bundle)
    key = leaf.public_key()
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
        raise XmlInvoiceError("INVALID_SIGNER_CERTIFICATE")
    key.verify(
        _encoded(_text(signature, f"{DS}SignatureValue")),
        _canonical(info, canonicalization),
        padding.PKCS1v15(),
        algorithm,
    )
    # Map a standalone parse of the verified bytes, never the unsigned wrapper.
    return etree.fromstring(body_bytes, parser=_parser()), leaf


def _parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False, load_dtd=False, no_network=True, remove_comments=True
    )


def _map_invoice(
    body: etree._Element, buyer_tax_code: str, leaf: x509.Certificate
) -> dict[str, Any]:
    header = _one(body, "TTChung")
    details = _one(body, "NDHDon")
    buyer = _tax_code(_text(_one(details, "NMua"), "MST"))
    if buyer != buyer_tax_code:
        raise XmlInvoiceError("BUYER_TAX_CODE_MISMATCH")
    seller = _tax_code(_text(_one(details, "NBan"), "MST"))
    identities = leaf.subject.get_attributes_for_oid(NameOID.SERIAL_NUMBER)
    if len(identities) != 1 or _tax_code(str(identities[0].value)) != seller:
        raise XmlInvoiceError("SELLER_CERTIFICATE_TAX_CODE_MISMATCH")
    currency_code = _text(header, "DVTTe")
    try:
        currency = Currency(currency_code)
    except ValueError as exc:
        raise XmlInvoiceError("UNSUPPORTED_CURRENCY") from exc

    totals = _one(details, "TToan")
    breakdown = _one(totals, "THTTLTSuat").findall("LTSuat")
    if len(breakdown) > 1:
        raise XmlInvoiceError("MULTI_VAT_RATE_UNSUPPORTED")
    if not breakdown:
        raise XmlInvoiceError("INVALID_XML_STRUCTURE")
    vat = _text(breakdown[0], "TSuat")
    warnings: list[str] = []
    if vat in {"KCT", "KKKNT"}:
        vat_rate = Decimal(0)
        warnings.append(f"XML_VAT_CODE: {vat}")
    elif re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?%", vat):
        vat_rate = Decimal(vat[:-1]) / Decimal(100)
    else:
        raise XmlInvoiceError("UNSUPPORTED_VAT_RATE")

    rows = _one(details, "DSHHDVu").findall("HHDVu")
    if not 1 <= len(rows) <= MAX_LINE_ITEMS:
        raise XmlInvoiceError("INVALID_XML_LINE_COUNT")
    items: list[dict[str, str]] = []
    for row in rows:
        kind = _text(row, "TChat")
        if kind == "3":
            raise XmlInvoiceError("DISCOUNT_LINE_UNSUPPORTED")
        if kind in {"2", "4"}:
            continue
        if kind != "1":
            raise XmlInvoiceError("UNSUPPORTED_XML_LINE_TYPE")
        if _text(row, "TSuat", vat) != vat:
            raise XmlInvoiceError("MULTI_VAT_RATE_UNSUPPORTED")
        item = {
            "description": _text(row, "THHDVu"),
            "quantity": _text(row, "SLuong"),
            "unit_price": _text(row, "DGia"),
        }
        if row.find("ThTien") is not None:
            try:
                line = InvoiceLineItemDTO.model_validate(item)
                amount = Decimal(_text(row, "ThTien"))
            except (ValidationError, InvalidOperation) as exc:
                raise XmlInvoiceError("INVALID_XML_LINE_AMOUNT") from exc
            with localcontext(MONEY_CONTEXT):
                computed = round_money(line.quantity * line.unit_price, currency_quantum(currency))
            if not amount.is_finite() or computed != amount:
                raise XmlInvoiceError("XML_LINE_AMOUNT_MISMATCH")
        items.append(item)
    if len(rows) != len(items):
        warnings.append(f"XML_NON_BILLABLE_LINES_IGNORED: {len(rows) - len(items)}")
    return {
        "invoice_no": _text(header, "SHDon"),
        "invoice_template_code": _text(header, "KHMSHDon"),
        "invoice_series": _text(header, "KHHDon"),
        "vendor_tax_code": seller,
        "currency": currency.value,
        "exchange_rate": _text(header, "TGia", "") or None,
        "vat_rate": str(vat_rate),
        "discount_amount": _text(totals, "TTCKTMai", "0"),
        "declared_subtotal": _text(totals, "TgTCThue"),
        "declared_vat": _text(totals, "TgTThue"),
        "declared_total": _text(totals, "TgTTTBSo"),
        "line_items": items,
        "confidence": "1.000",
        "warnings": warnings,
    }


class XmlEInvoiceExtractor:
    provider_name = "einvoice_xml"
    model_name = "vn-einvoice-xml-v1"

    def __init__(
        self,
        *,
        company_tax_code: str | None = None,
        trusted_ca_pem: str | None = None,
        allow_sha1: bool = False,
    ) -> None:
        self._company_tax_code = company_tax_code
        self._trusted_ca_pem = trusted_ca_pem
        self._allow_sha1 = allow_sha1

    def extract(
        self, *, file_bytes: bytes, content_type: str, filename: str, prompt_version: str
    ) -> ProviderRawResult:
        started = time.perf_counter()
        payload = None
        error = None
        try:
            root = etree.fromstring(file_bytes, parser=_parser())
            if root.getroottree().docinfo.doctype:
                raise XmlInvoiceError("DOCTYPE_FORBIDDEN")
            if not self._company_tax_code or not self._trusted_ca_pem:
                raise XmlInvoiceError("XML_TRUST_NOT_CONFIGURED")
            try:
                buyer = _tax_code(self._company_tax_code)
                ca_bundle = x509.load_pem_x509_certificates(Path(self._trusted_ca_pem).read_bytes())
                if not all(
                    cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                    for cert in ca_bundle
                ):
                    raise ValueError("Trust bundle must contain only CA certificates")
            except (OSError, ValueError, x509.ExtensionNotFound) as exc:
                raise XmlInvoiceError("INVALID_XML_TRUST_CONFIGURATION") from exc
            body, leaf = _verify_body(root, ca_bundle, self._allow_sha1)
            payload = _map_invoice(body, buyer, leaf)
        except XmlInvoiceError as exc:
            error = str(exc)
        except etree.XMLSyntaxError:
            error = "MALFORMED_XML"
        except (InvalidSignature, UnsupportedAlgorithm, ValueError, etree.C14NError):
            error = "INVALID_SIGNATURE"
        return ProviderRawResult(
            provider=self.provider_name,
            model_name=self.model_name,
            raw_json=payload,
            raw_text=None,
            input_tokens=0,
            output_tokens=0,
            estimated_cost_usd=Decimal(0),
            latency_ms=int((time.perf_counter() - started) * 1000),
            error=error,
        )
