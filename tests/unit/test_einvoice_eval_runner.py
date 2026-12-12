import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from finance_ai_lab.modules.ai_extraction.eval_runner import (
    _cache_key,
    _prompt_fingerprint,
    run_einvoice_eval,
)
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService

EXPECTED = {
    "invoice_no": "101",
    "vendor_tax_code": "0000000001",
    "invoice_template_code": "1",
    "invoice_series": "C26TMA",
    "currency": "VND",
    "exchange_rate": "1",
    "discount_amount": "0",
    "vat_rate": "0.1",
    "declared_subtotal": "3350000",
    "declared_vat": "335000",
    "declared_total": "3685000",
    "line_items": [
        {"description": "Thép tấm SS400", "quantity": "2", "unit_price": "1350000"},
        {"description": "Bu lông neo M24", "quantity": "10", "unit_price": "65000"},
    ],
}


class _StubService:
    """Duck-typed AIExtractionService stand-in recording every call."""

    def __init__(self, *, payload: dict[str, Any] | None, errors: list[str] | None = None) -> None:
        self._provider = SimpleNamespace(model_name="stub-model")
        self._prompt_version = "v1"
        self.payload = payload
        self.errors = errors or []
        self.calls: list[str] = []

    def extract_invoice(
        self, *, file_bytes: bytes, filename: str, content_type: str, actor: Any
    ) -> tuple[Any, None, bool]:
        self.calls.append(filename)
        status = "MANUAL_ENTRY" if self.errors else "EXTRACTED"
        record = SimpleNamespace(
            status=status,
            confidence=Decimal("0.900"),
            extracted_payload=None if self.errors else self.payload,
            validation_errors=list(self.errors),
            latency_ms=5,
            input_tokens=10,
            output_tokens=5,
            estimated_cost_usd=None,
        )
        return record, None, False


def _as_service(stub: _StubService) -> AIExtractionService:
    return cast(AIExtractionService, stub)


def _write_manifest(tmp_path: Path, *, synthetic: bool = True) -> Path:
    generated = tmp_path / "generated"
    for rel in ("xml/c1.xml", "xml/c2.xml", "xml/tampered.xml", "pdf/c1.pdf", "pdf/c2.pdf"):
        path = generated / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"dummy")
    manifest = {
        "synthetic": synthetic,
        "cases": [
            {
                "id": "c1",
                "xml": "xml/c1.xml",
                "pdf": "pdf/c1.pdf",
                "scans": {"clean": ["xml/c1.xml"]},
                "expected": EXPECTED,
                "expected_xml_status": "EXTRACTED",
            },
            {
                "id": "c2",
                "xml": "xml/c2.xml",
                "pdf": "pdf/c2.pdf",
                "scans": {"clean": ["xml/c2.xml"]},
                "expected": EXPECTED,
                "expected_xml_status": "EXTRACTED",
            },
        ],
        "xml_variants": [
            {
                "id": "tampered-total",
                "xml": "xml/tampered.xml",
                "expected_xml_status": "MANUAL_ENTRY",
                "reason": "INVALID_SIGNATURE",
            }
        ],
    }
    manifest_path = generated / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


def test_cache_key_embeds_prompt_fingerprint() -> None:
    key = _cache_key("xml", "c1", "xml", "some-model", "v1")
    assert f"p{_prompt_fingerprint()}" in key
    assert len(_prompt_fingerprint()) == 8


def test_synthetic_guard_refuses_non_synthetic_manifest(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path, synthetic=False)

    with pytest.raises(ValueError, match="synthetic"):
        run_einvoice_eval(
            manifest_path=manifest_path,
            branch_services={"xml": _as_service(_StubService(payload=EXPECTED))},
        )


def test_xml_branch_scoring_and_false_accept(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    wrong = dict(EXPECTED, declared_total="999")
    stub = _StubService(payload=wrong)

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
    )

    by_case = {r.case_id: r for r in report.results}
    assert by_case["c1"].field_results["declared_total"] is False
    assert by_case["c1"].field_results["invoice_no"] is True
    assert by_case["c1"].false_accept is True
    assert by_case["c1"].lines_matched == 2
    assert report.summary["xml"]["xml"]["false_accept_count"] == 2


def test_correct_extraction_of_policy_manual_case_is_not_false_accept(
    tmp_path: Path,
) -> None:
    manifest_path = _write_manifest(tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["cases"][0]["expected_xml_status"] = "MANUAL_ENTRY"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    stub = _StubService(payload=EXPECTED)

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
    )

    case = next(r for r in report.results if r.case_id == "c1")
    assert case.actual_status == "EXTRACTED"
    assert case.critical_all_correct is True
    assert case.false_accept is False


def test_cache_hits_avoid_repeat_calls(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    cache_dir = tmp_path / "cache"
    stub = _StubService(payload=EXPECTED)

    first = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
        cache_dir=cache_dir,
    )
    calls_after_first = len(stub.calls)
    assert calls_after_first == 3  # 2 cases + 1 variant
    assert all(not r.from_cache for r in first.results)

    second = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
        cache_dir=cache_dir,
    )
    assert len(stub.calls) == calls_after_first
    assert all(r.from_cache for r in second.results)
    assert second.summary["xml"]["xml"]["document_exact_rate"] == "1"


def test_budget_cap_skips_remaining_cases(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    stub = _StubService(payload=EXPECTED)

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
        max_calls=1,
    )

    assert len(stub.calls) == 1
    skipped = [r for r in report.results if r.actual_status == "SKIPPED_BUDGET"]
    assert len(skipped) == 2
    total_skipped = sum(level["skipped"] for level in report.summary["xml"].values())
    assert total_skipped == 2


def test_rate_limit_stops_branch(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    stub = _StubService(payload=None, errors=["gateway HTTP 429 rate limited"])

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
    )

    assert report.results[0].actual_status == "MANUAL_ENTRY"
    assert all(r.actual_status == "SKIPPED_RATE_LIMITED" for r in report.results[1:])
    assert len(stub.calls) == 1
