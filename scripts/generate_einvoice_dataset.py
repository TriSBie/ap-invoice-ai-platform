"""Generate synthetic XML-DSig, PDF and scanned e-invoice fixtures offline."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import random
import re
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pypdfium2
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from lxml import etree
from PIL import Image, ImageDraw, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from finance_ai_lab.core.money import MONEY_CONTEXT, Currency, currency_quantum, round_money

ROOT = Path(__file__).resolve().parents[1] / "evals" / "einvoice"
DS = "http://www.w3.org/2000/09/xmldsig#"
EXCLUSIVE_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
DPI = 300
ROWS_PER_PAGE = 10
FONT_NAME = "SyntheticInvoice"


def add(parent: etree._Element, name: str, value: object = None, **attrs: str) -> etree._Element:
    node = etree.SubElement(parent, name, **attrs)
    if value is not None:
        node.text = str(value)
    return node


def make_invoice(
    spec: dict[str, Any], case: dict[str, Any], *, second_rate: str | None = None
) -> etree._Element:
    root = etree.Element("HDon")
    signed = add(root, "DLHDon", Id=f"invoice-{case['id']}")
    header = add(signed, "TTChung")
    for tag, value in (
        ("PBan", "2.1.0"),
        ("THDon", "HÓA ĐƠN GIÁ TRỊ GIA TĂNG"),
        ("KHMSHDon", "1"),
        ("KHHDon", "C26TMA"),
        ("SHDon", case["number"]),
        ("NLap", spec["issued_on"]),
        ("DVTTe", case["currency"]),
        ("TGia", case.get("exchange_rate")),
    ):
        if value is not None:
            add(header, tag, value)
    details = add(signed, "NDHDon")
    for tag, party in (("NBan", spec["seller"]), ("NMua", spec["buyer"])):
        entry = add(details, tag)
        add(entry, "Ten", party["name"])
        add(entry, "MST", party["tax_code"])
    items = add(details, "DSHHDVu")
    quantum = currency_quantum(Currency(case["currency"]))
    discount = Decimal(case.get("discount", "0"))
    buckets: dict[str, Decimal] = {}
    with localcontext(MONEY_CONTEXT):
        for idx, (description, quantity, unit_price) in enumerate(case["items"], 1):
            rate = second_rate if idx == 2 and second_rate is not None else case["vat"]
            amount = round_money(Decimal(quantity) * Decimal(unit_price), quantum)
            line = add(items, "HHDVu")
            for tag, value in (
                ("TChat", 1),
                ("STT", idx),
                ("THHDVu", description),
                ("SLuong", quantity),
                ("DGia", unit_price),
                ("ThTien", amount),
                ("TSuat", rate),
            ):
                add(line, tag, value)
            buckets[rate] = buckets.get(rate, Decimal(0)) + amount
        if discount:
            line = add(items, "HHDVu")
            add(line, "TChat", 3)
            add(line, "THHDVu", "Chiết khấu thương mại")
            add(line, "ThTien", discount)
            add(line, "TSuat", case["vat"])
        totals = add(details, "TToan")
        subtotals = add(totals, "THTTLTSuat")
        subtotal = sum(buckets.values(), Decimal(0))
        total_vat = Decimal(0)
        for rate, gross in buckets.items():
            net = gross - (discount if rate == case["vat"] else Decimal(0))
            vat = round_money(net * vat_fraction(rate), quantum)
            row = add(subtotals, "LTSuat")
            add(row, "TSuat", rate)
            add(row, "ThTien", net)
            add(row, "TThue", vat)
            total_vat += vat
        add(totals, "TTCKTMai", discount)
        add(totals, "TgTCThue", subtotal)
        add(totals, "TgTThue", total_vat)
        add(totals, "TgTTTBSo", subtotal - discount + total_vat)
    return root


def vat_fraction(rate: str) -> Decimal:
    return Decimal(0) if rate == "KCT" else Decimal(rate.removesuffix("%")) / Decimal(100)


def fixture_key(path: Path) -> rsa.RSAPrivateKey:
    if path.exists():
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError(f"Expected a synthetic RSA key at {path}")
        return key
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    return key


def certificate(
    subject: x509.Name,
    key: rsa.RSAPrivateKey,
    issuer: x509.Name,
    issuer_key: rsa.RSAPrivateKey,
    *,
    is_ca: bool,
) -> x509.Certificate:
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(1 if is_ca else 2)
        .not_valid_before(datetime(2025, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2045, 1, 1, tzinfo=UTC))
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=0 if is_ca else None), True)
        .add_extension(
            x509.KeyUsage(not is_ca, False, False, False, False, is_ca, is_ca, False, False), True
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), False
        )
    )
    if not is_ca:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), False
        )
    return builder.sign(issuer_key, hashes.SHA256())


def fixture_certificates(
    pki: Path, tax_code: str
) -> tuple[rsa.RSAPrivateKey, x509.Certificate, x509.Certificate]:
    pki.mkdir(parents=True, exist_ok=True)
    ca_key = fixture_key(pki / "synthetic-ca.key")
    seller_key = fixture_key(pki / "synthetic-seller.key")
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Finance AI Lab Synthetic CA")])
    seller = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Finance AI Lab Synthetic Seller"),
            x509.NameAttribute(NameOID.SERIAL_NUMBER, tax_code),
        ]
    )
    return (
        seller_key,
        certificate(seller, seller_key, ca_name, ca_key, is_ca=False),
        certificate(ca_name, ca_key, ca_name, ca_key, is_ca=True),
    )


def sign_invoice(
    root: etree._Element, key: rsa.RSAPrivateKey, cert: x509.Certificate, *, legacy: bool = False
) -> None:
    """Write a single detached same-document reference for synthetic fixtures."""
    body = root.find("DLHDon")
    assert body is not None
    wrapper = add(add(root, "DSCKS"), "NBan")
    signature = etree.SubElement(wrapper, f"{{{DS}}}Signature", nsmap={"ds": DS})
    info = add(signature, f"{{{DS}}}SignedInfo")
    add(info, f"{{{DS}}}CanonicalizationMethod", Algorithm=EXCLUSIVE_C14N)
    add(
        info,
        f"{{{DS}}}SignatureMethod",
        Algorithm=f"{DS}rsa-sha1"
        if legacy
        else "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256",
    )
    ref = add(info, f"{{{DS}}}Reference", URI=f"#{body.get('Id')}")
    add(add(ref, f"{{{DS}}}Transforms"), f"{{{DS}}}Transform", Algorithm=EXCLUSIVE_C14N)
    add(
        ref,
        f"{{{DS}}}DigestMethod",
        Algorithm=f"{DS}sha1" if legacy else "http://www.w3.org/2001/04/xmlenc#sha256",
    )
    # SHA-1 is included only to exercise the extractor's legacy-signature opt-in.
    algorithm = hashes.SHA1() if legacy else hashes.SHA256()  # noqa: S303
    digest = hashes.Hash(algorithm)
    digest.update(etree.tostring(body, method="c14n", exclusive=True))
    add(ref, f"{{{DS}}}DigestValue", base64.b64encode(digest.finalize()).decode("ascii"))
    value = key.sign(
        etree.tostring(info, method="c14n", exclusive=True),
        padding.PKCS1v15(),
        algorithm,
    )
    add(signature, f"{{{DS}}}SignatureValue", base64.b64encode(value).decode("ascii"))
    data = add(add(signature, f"{{{DS}}}KeyInfo"), f"{{{DS}}}X509Data")
    add(
        data,
        f"{{{DS}}}X509Certificate",
        base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii"),
    )


def expected_fields(root: etree._Element) -> dict[str, Any]:
    body = root.find("DLHDon")
    assert body is not None
    paths = {
        "invoice_no": "TTChung/SHDon",
        "vendor_tax_code": "NDHDon/NBan/MST",
        "invoice_template_code": "TTChung/KHMSHDon",
        "invoice_series": "TTChung/KHHDon",
        "currency": "TTChung/DVTTe",
        "exchange_rate": "TTChung/TGia",
        "discount_amount": "NDHDon/TToan/TTCKTMai",
        "declared_subtotal": "NDHDon/TToan/TgTCThue",
        "declared_vat": "NDHDon/TToan/TgTThue",
        "declared_total": "NDHDon/TToan/TgTTTBSo",
    }
    fields: dict[str, Any] = {name: body.findtext(path) for name, path in paths.items()}
    fields["invoice_no"] = fields["invoice_no"].lstrip("0") or "0"
    fields["exchange_rate"] = fields["exchange_rate"] or "1"
    fields["vat_rate"] = str(vat_fraction(body.findtext("NDHDon/TToan/THTTLTSuat/LTSuat/TSuat")))
    fields["line_items"] = [
        {
            "description": item.findtext("THHDVu"),
            "quantity": item.findtext("SLuong"),
            "unit_price": item.findtext("DGia"),
        }
        for item in body.findall("NDHDon/DSHHDVu/HHDVu")
        if item.findtext("TChat") == "1"
    ]
    return fields


def write_pdf(path: Path, spec: dict[str, Any], root: etree._Element) -> None:
    fields = expected_fields(root)
    canvas = Canvas(str(path), pagesize=A4, invariant=True, pageCompression=True)
    canvas.setTitle("Hóa đơn giả lập")
    rows = fields["line_items"]
    pages = (len(rows) + ROWS_PER_PAGE - 1) // ROWS_PER_PAGE
    for page_no, offset in enumerate(range(0, len(rows), ROWS_PER_PAGE), 1):
        canvas.setFont(FONT_NAME, 20)
        canvas.drawString(46, 777, "HÓA ĐƠN GIÁ TRỊ GIA TĂNG")
        canvas.setFont(FONT_NAME, 11)
        canvas.drawString(46, 750, "DỮ LIỆU GIẢ LẬP • KHÔNG DÙNG ĐỂ THANH TOÁN")
        number = root.findtext("DLHDon/TTChung/SHDon")
        series = fields["invoice_series"]
        canvas.drawString(46, 720, f"Mẫu số: 1    Ký hiệu: {series}    Số hóa đơn: {number}")
        canvas.drawString(46, 701, f"Ngày lập: {spec['issued_on']}    Trang {page_no}/{pages}")
        for y, label, party in ((676, "Bên bán", spec["seller"]), (657, "Bên mua", spec["buyer"])):
            canvas.drawString(46, y, f"{label}: {party['name']}   MST: {party['tax_code']}")
        currency = fields["currency"]
        fx = fields["exchange_rate"]
        canvas.drawString(46, 632, f"Tiền tệ: {currency}    Tỷ giá: {fx}")
        canvas.line(46, 612, 549, 612)
        canvas.drawString(46, 594, "STT     Tên hàng hóa, dịch vụ")
        canvas.drawRightString(416, 594, "Số lượng")
        canvas.drawRightString(549, 594, "Đơn giá")
        for index, item in enumerate(rows[offset : offset + ROWS_PER_PAGE], offset + 1):
            y = 567 - (index - offset - 1) * 35
            canvas.drawString(46, y, str(index))
            canvas.drawString(92, y, item["description"])
            canvas.drawRightString(416, y, item["quantity"])
            canvas.drawRightString(549, y, item["unit_price"])
            canvas.line(46, y - 11, 549, y - 11)
        if page_no == pages:
            for y, label, key in (
                (205, "Cộng tiền hàng", "declared_subtotal"),
                (182, "Chiết khấu thương mại", "discount_amount"),
                (159, "Tiền thuế GTGT", "declared_vat"),
                (136, "Tổng tiền thanh toán", "declared_total"),
            ):
                canvas.drawRightString(420, y, label)
                canvas.drawRightString(549, y, f"{fields[key]} {currency}")
            vat = root.findtext("DLHDon/NDHDon/TToan/THTTLTSuat/LTSuat/TSuat")
            canvas.drawRightString(549, 109, f"Thuế suất GTGT: {vat}")
        canvas.showPage()
    canvas.save()


def degrade(image: Image.Image, seed: int, *, severe: bool, backend: str) -> Image.Image:
    if backend == "augraphy":
        import numpy as np
        from augraphy import AugraphyPipeline, InkBleed, NoiseTexturize

        array = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
        pipeline = AugraphyPipeline(
            ink_phase=[InkBleed(intensity_range=(0.4, 0.7) if severe else (0.1, 0.2), p=1)],
            paper_phase=[NoiseTexturize(p=1)] if severe else [],
            random_seed=seed,
        )
        return Image.fromarray(pipeline(array)[:, :, ::-1].copy())

    rng = random.Random(seed)  # noqa: S311 - reproducible image noise
    level = 2 if severe else 1
    scan = image.convert("L")
    draw = ImageDraw.Draw(scan)
    for _ in range(1300 * level):
        x, y = rng.randrange(scan.width), rng.randrange(scan.height)
        draw.point((x, y), fill=rng.randint(90, 226))
    scan = scan.rotate(level * 0.45, resample=Image.Resampling.BILINEAR, fillcolor=249)
    scan = scan.filter(ImageFilter.GaussianBlur(0.55 * level))
    reduced = (scan.width // level, scan.height // level)
    return scan.resize(reduced, Image.Resampling.BILINEAR).resize(scan.size)


def write_scans(path: Path, out: Path, seed: int, backend: str) -> dict[str, list[str]]:
    scans: dict[str, list[str]] = {"clean": [], "noisy": [], "bad": []}
    with pypdfium2.PdfDocument(path) as document:
        for index in range(len(document)):
            page = document[index]
            bitmap = page.render(scale=DPI / 72)
            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
                page.close()
            page_seed = int.from_bytes(
                hashlib.sha256(f"{seed}:{path.stem}:{index}".encode()).digest()[:4], "big"
            ) % (2**31)
            for level, quality in (("clean", 95), ("noisy", 75), ("bad", 40)):
                scan = (
                    image
                    if level == "clean"
                    else degrade(image, page_seed, severe=level == "bad", backend=backend)
                )
                relative = f"scans/{level}/{path.stem}-{index + 1:02}.jpg"
                scan.save(out / relative, quality=quality, dpi=(DPI, DPI))
                scans[level].append(relative)
    return scans


def generate(
    spec: dict[str, Any], out: Path, pki: Path, font: Path, seed: int, backend: str
) -> None:
    if spec.get("synthetic") is not True:
        raise ValueError("Only specs with synthetic=true are permitted")
    cases = spec["cases"]
    case_ids = [case["id"] for case in cases]
    if len(case_ids) != len(set(case_ids)) or any(
        not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", case_id) for case_id in case_ids
    ):
        raise ValueError("Case IDs must be unique lowercase slugs")
    ttfont = TTFont(FONT_NAME, str(font))
    for character in "Thép tấm Xà gồ Bu lông HÓA ĐƠN GIÁ TRỊ GIA TĂNG ệ ư ớ ộ ề ể ấ":
        if ord(character) not in ttfont.face.charWidths:
            raise ValueError(f"Font lacks Vietnamese glyph {character!r}: {font}")
    pdfmetrics.registerFont(ttfont)
    for folder in ("xml", "pdf", "scans/clean", "scans/noisy", "scans/bad"):
        (out / folder).mkdir(parents=True, exist_ok=True)
    key, cert, ca = fixture_certificates(pki, spec["seller"]["tax_code"])
    (out / "trusted-ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    manifest: dict[str, Any] = {
        "synthetic": True,
        "seed": seed,
        "scan_dpi": DPI,
        "scan_backend": backend,
        "company_tax_code": spec["buyer"]["tax_code"],
        "trusted_ca": "trusted-ca.pem",
        "cases": [],
        "xml_variants": [],
    }
    for case in cases:
        root = make_invoice(spec, case)
        expected = expected_fields(root)
        slug = case["id"]
        xml = f"xml/{slug}.xml"
        pdf = f"pdf/{slug}.pdf"
        sign_invoice(root, key, cert)
        (out / xml).write_bytes(xml_bytes(root))
        write_pdf(out / pdf, spec, root)
        manifest["cases"].append(
            {
                "id": slug,
                "xml": xml,
                "pdf": pdf,
                "scans": write_scans(out / pdf, out, seed, backend),
                "expected": expected,
                "expected_xml_status": "MANUAL_ENTRY" if case.get("discount") else "EXTRACTED",
            }
        )

    first = cases[0]
    for variant, reason in (
        ("tampered-total", "INVALID_SIGNATURE"),
        ("doctype", "DOCTYPE_FORBIDDEN"),
        ("wrong-buyer", "BUYER_TAX_CODE_MISMATCH"),
        ("multi-vat", "MULTI_VAT_RATE_UNSUPPORTED"),
        ("rsa-sha1", "UNSUPPORTED_SIGNATURE_ALGORITHM"),
    ):
        root = make_invoice(spec, first, second_rate="8%" if variant == "multi-vat" else None)
        if variant == "wrong-buyer":
            buyer = root.find("DLHDon/NDHDon/NMua/MST")
            assert buyer is not None
            buyer.text = "0000000009"
        sign_invoice(root, key, cert, legacy=variant == "rsa-sha1")
        if variant == "tampered-total":
            total = root.find("DLHDon/NDHDon/TToan/TgTTTBSo")
            assert total is not None and total.text is not None
            total.text = str(Decimal(total.text) + 1)
        doctype = (
            '<!DOCTYPE HDon [<!ENTITY fixture "synthetic">]>' if variant == "doctype" else None
        )
        relative = f"xml/{variant}.xml"
        (out / relative).write_bytes(xml_bytes(root, doctype))
        entry = {
            "id": variant,
            "xml": relative,
            "expected_xml_status": "MANUAL_ENTRY",
            "reason": reason,
        }
        if variant == "rsa-sha1":
            entry["expected_xml_status_when_sha1_allowed"] = "EXTRACTED"
        manifest["xml_variants"].append(entry)
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def xml_bytes(root: etree._Element, doctype: str | None = None) -> bytes:
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True, doctype=doctype)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=ROOT / "spec.json")
    parser.add_argument("--out", type=Path, default=ROOT / "generated")
    parser.add_argument("--pki-dir", type=Path, default=ROOT / ".pki")
    parser.add_argument(
        "--font", type=Path, required=True, help="Vietnamese TTF, e.g. NotoSans-Regular.ttf"
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--scan-backend", choices=("augraphy", "pillow"), default="augraphy")
    args = parser.parse_args()
    if args.scan_backend == "augraphy":
        try:
            __import__("augraphy")
        except ImportError as exc:
            parser.error(
                f"{exc}. Install the eval-augmentation extra or use --scan-backend pillow."
            )
    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    generate(spec, args.out, args.pki_dir, args.font, args.seed, args.scan_backend)
    print(args.out / "manifest.json")


if __name__ == "__main__":
    main()
