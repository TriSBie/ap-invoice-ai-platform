import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_einvoice_xml_fixtures_cover_signed_and_failure_cases(tmp_path: Path) -> None:
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL")
    pytest.importorskip("cryptography")
    etree = pytest.importorskip("lxml.etree")

    script = runpy.run_path(str(ROOT / "scripts/generate_einvoice_dataset.py"))
    spec = json.loads((ROOT / "evals/einvoice/spec.json").read_text(encoding="utf-8"))
    key, leaf, ca = script["fixture_certificates"](tmp_path, spec["seller"]["tax_code"])
    case = spec["cases"][0]
    root = script["make_invoice"](spec, case)
    expected = script["expected_fields"](root)
    assert expected["invoice_no"] == "101"
    assert expected["declared_subtotal"] == "3350000"
    assert expected["declared_total"] == "3685000"

    script["sign_invoice"](root, key, leaf)
    data = script["xml_bytes"](root)
    same_key, same_leaf, same_ca = script["fixture_certificates"](
        tmp_path, spec["seller"]["tax_code"]
    )
    duplicate = script["make_invoice"](spec, case)
    script["sign_invoice"](duplicate, same_key, same_leaf)
    assert script["xml_bytes"](duplicate) == data
    assert same_ca == ca

    parsed = etree.fromstring(data)
    ns = {"ds": script["DS"]}
    ref = parsed.find("DSCKS/NBan/ds:Signature/ds:SignedInfo/ds:Reference", ns)
    assert ref is not None
    assert ref.get("URI") == f"#invoice-{case['id']}"

    multi_vat = script["make_invoice"](spec, case, second_rate="8%")
    assert multi_vat.findall("DLHDon/NDHDon/TToan/THTTLTSuat/LTSuat/TSuat")[1].text == "8%"
