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

    def __init__(
        self,
        *,
        payload: dict[str, Any] | None,
        errors: list[str] | None = None,
        provider_status_code: int | None = None,
    ) -> None:
        self._provider = SimpleNamespace(model_name="stub-model")
        self._prompt_version = "v1"
        self.payload = payload
        self.errors = errors or []
        # Only set on the record when given: the absent-field case exercises
        # the defensive getattr in eval_runner, mirroring pre-field records.
        self.provider_status_code = provider_status_code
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
        if self.provider_status_code is not None:
            record.provider_status_code = self.provider_status_code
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


def _write_one_case_manifest(tmp_path: Path, expected: dict[str, Any]) -> Path:
    generated = tmp_path / "generated"
    xml_path = generated / "xml" / "c1.xml"
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    xml_path.write_bytes(b"dummy")
    manifest = {
        "synthetic": True,
        "cases": [
            {
                "id": "c1",
                "xml": "xml/c1.xml",
                "pdf": "xml/c1.xml",
                "scans": {"clean": ["xml/c1.xml"]},
                "expected": expected,
                "expected_xml_status": "EXTRACTED",
            }
        ],
        "xml_variants": [],
    }
    manifest_path = generated / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


def _seed_cache(
    cache_dir: Path,
    case_id: str,
    level: str,
    entry: dict[str, Any],
) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / (_cache_key("xml", case_id, level, "stub-model", "v1") + ".json")
    path.write_text(json.dumps(entry), encoding="utf-8")
    return path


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


def test_swapped_quantity_unit_price_same_totals_is_false_accept(tmp_path: Path) -> None:
    # Regression: 2 x 100k extracted as 1 x 200k keeps every critical field
    # (including declared totals) correct, so field-only scoring used to
    # report critical_all_correct=True / false_accept=False for a wrong doc.
    expected = {
        **EXPECTED,
        "declared_subtotal": "200000",
        "declared_vat": "20000",
        "declared_total": "220000",
        "line_items": [{"description": "Item A", "quantity": "2", "unit_price": "100000"}],
    }
    payload = {
        **expected,
        "line_items": [{"description": "Item A", "quantity": "1", "unit_price": "200000"}],
    }
    manifest_path = _write_one_case_manifest(tmp_path, expected)
    stub = _StubService(payload=payload)

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
    )

    case = report.results[0]
    assert all(case.field_results.values())  # critical fields/totals still pass
    assert case.lines_expected == 1
    assert case.lines_matched == 0
    assert case.critical_all_correct is False
    assert case.false_accept is True
    assert report.summary["xml"]["xml"]["false_accept_count"] == 1
    assert report.summary["xml"]["xml"]["document_exact_rate"] == "0"


def test_negative_valid_correct_line_is_not_false_accept(tmp_path: Path) -> None:
    # Negative control for the swap regression: the same totals with the
    # correct 2 x 100k line (numeric types instead of strings) stays valid.
    expected = {
        **EXPECTED,
        "declared_subtotal": "200000",
        "declared_vat": "20000",
        "declared_total": "220000",
        "line_items": [{"description": "Item A", "quantity": "2", "unit_price": "100000"}],
    }
    payload = {
        **expected,
        "line_items": [{"description": "Item A", "quantity": 2, "unit_price": 100000}],
    }
    manifest_path = _write_one_case_manifest(tmp_path, expected)
    stub = _StubService(payload=payload)

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
    )

    case = report.results[0]
    assert case.actual_status == "EXTRACTED"
    assert case.lines_expected == 1
    assert case.lines_matched == 1
    assert case.critical_all_correct is True
    assert case.false_accept is False


def test_extra_line_beyond_expected_count_is_false_accept(tmp_path: Path) -> None:
    # Whole-document correctness also requires identical line counts: a
    # correct first line plus an invented extra line is still wrong.
    expected = {
        **EXPECTED,
        "declared_subtotal": "200000",
        "declared_vat": "20000",
        "declared_total": "220000",
        "line_items": [{"description": "Item A", "quantity": "2", "unit_price": "100000"}],
    }
    payload = {
        **expected,
        "line_items": [
            {"description": "Item A", "quantity": "2", "unit_price": "100000"},
            {"description": "Item B", "quantity": "1", "unit_price": "50000"},
        ],
    }
    manifest_path = _write_one_case_manifest(tmp_path, expected)
    stub = _StubService(payload=payload)

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
    )

    case = report.results[0]
    assert all(case.field_results.values())
    assert case.lines_expected == 1
    assert case.lines_matched == 1
    assert case.critical_all_correct is False
    assert case.false_accept is True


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
    # Structured status only: the error text deliberately has no "429" in it.
    stub = _StubService(
        payload=None,
        errors=["rate limited by provider"],
        provider_status_code=429,
    )

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
    )

    assert report.results[0].actual_status == "MANUAL_ENTRY"
    assert all(r.actual_status == "SKIPPED_RATE_LIMITED" for r in report.results[1:])
    assert len(stub.calls) == 1


def test_rate_limited_result_is_not_cached(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    cache_dir = tmp_path / "cache"
    stub = _StubService(
        payload=None,
        errors=["rate limited by provider"],
        provider_status_code=429,
    )

    first = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
        cache_dir=cache_dir,
    )

    assert first.results[0].actual_status == "MANUAL_ENTRY"
    assert len(stub.calls) == 1
    assert not cache_dir.exists() or list(cache_dir.glob("*.json")) == []

    # A later run must call the provider again instead of replaying the 429.
    healthy = _StubService(payload=EXPECTED)
    second = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(healthy)},
        cache_dir=cache_dir,
    )

    case = next(r for r in second.results if r.case_id == "c1")
    assert case.from_cache is False
    assert case.critical_all_correct is True
    assert case.false_accept is False
    assert len(healthy.calls) == 3


def test_provider_status_code_is_cached_when_present(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    cache_dir = tmp_path / "cache"
    stub = _StubService(payload=EXPECTED, provider_status_code=200)

    run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
        cache_dir=cache_dir,
    )

    cached_files = sorted(cache_dir.glob("*.json"))
    assert len(cached_files) == 3
    for cached_file in cached_files:
        assert json.loads(cached_file.read_text(encoding="utf-8"))["provider_status_code"] == 200


def test_legacy_cache_without_provider_status_code_is_readable(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    cache_dir = tmp_path / "cache"
    legacy_entry = {
        "model_name": "stub-model",
        "prompt_version": "v1",
        "status": "EXTRACTED",
        "confidence": "0.900",
        "extracted_payload": EXPECTED,
        "validation_errors": [],
        "latency_ms": 5,
        "input_tokens": 10,
        "output_tokens": 5,
        "estimated_cost_usd": None,
    }
    for case_id, level in (("c1", "xml"), ("c2", "xml"), ("tampered-total", "xml-variant")):
        _seed_cache(cache_dir, case_id, level, dict(legacy_entry))
    stub = _StubService(payload=dict(EXPECTED, declared_total="999"))

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
        cache_dir=cache_dir,
    )

    assert stub.calls == []
    assert all(r.from_cache for r in report.results)
    case = next(r for r in report.results if r.case_id == "c1")
    assert case.critical_all_correct is True
    assert case.false_accept is False


def test_cached_provider_429_stops_branch_for_uncached_cases(tmp_path: Path) -> None:
    manifest_path = _write_manifest(tmp_path)
    cache_dir = tmp_path / "cache"
    _seed_cache(
        cache_dir,
        "c1",
        "xml",
        {
            "model_name": "stub-model",
            "prompt_version": "v1",
            "status": "MANUAL_ENTRY",
            "confidence": "0.900",
            "extracted_payload": None,
            "validation_errors": ["rate limited by provider"],
            "provider_status_code": 429,
            "latency_ms": 5,
            "input_tokens": 10,
            "output_tokens": 5,
            "estimated_cost_usd": None,
        },
    )
    stub = _StubService(payload=EXPECTED)

    report = run_einvoice_eval(
        manifest_path=manifest_path,
        branch_services={"xml": _as_service(stub)},
        cache_dir=cache_dir,
    )

    assert stub.calls == []
    assert report.results[0].case_id == "c1"
    assert report.results[0].actual_status == "MANUAL_ENTRY"
    assert report.results[0].from_cache is True
    assert all(r.actual_status == "SKIPPED_RATE_LIMITED" for r in report.results[1:])
