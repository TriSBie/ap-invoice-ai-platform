import difflib
import hashlib
import json
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pypdfium2  # type: ignore[import-untyped]

from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.ai_extraction.providers import (
    INVOICE_EXTRACTION_PROMPT,
    OPENAI_JSON_SYSTEM_PROMPT,
    InvoiceExtractorProvider,
    ocr_invoice_text,
)
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService

try:
    from rapidfuzz import fuzz as _rf_fuzz
except ImportError:  # pragma: no cover - exercised only without the eval extra
    _rf_fuzz = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class EvalCaseResult:
    case_id: str
    filename: str
    passed: bool
    expected_status: str
    actual_status: str
    expected_math_status: str | None
    actual_math_status: str | None
    failures: list[str]
    latency_ms: int
    # Calibration: the confidence the gate used, whether the gate accepted the extraction
    # (EXTRACTED), and whether the manifest says it was a correct, acceptable extraction.
    effective_confidence: Decimal
    accepted: bool
    extraction_matched: bool
    false_accept: bool


@dataclass(frozen=True, slots=True)
class EvalReport:
    total_cases: int
    passed_cases: int
    pass_rate: Decimal
    results: list[EvalCaseResult]
    min_confidence: Decimal
    # Cases accepted above the threshold although the extraction was wrong.
    false_accept_count: int


def run_golden_evals(
    *,
    manifest_path: Path,
    provider: InvoiceExtractorProvider | None = None,
    min_confidence: Decimal = Decimal("0.75"),
) -> EvalReport:
    """Runs all golden invoice eval cases from manifest_path and scores exact-match accuracy."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    base_dir = manifest_path.parent
    service = AIExtractionService(provider=provider, min_confidence=min_confidence)
    eval_actor = ActorContext(actor_id="eval-runner", role=ActorRole.N8N_BOT)

    results: list[EvalCaseResult] = []
    for entry in manifest["cases"]:
        case_id = str(entry["id"])
        rel_file = str(entry["file"])
        content_type = str(entry["content_type"])
        expected_status = str(entry["expected_status"])
        expected_math_status: str | None = entry.get("expected_math_status")
        expected_fields: dict[str, Any] = entry.get("expected_fields", {})

        file_path = base_dir / rel_file
        file_bytes = file_path.read_bytes()
        record, math_preview, _ = service.extract_invoice(
            file_bytes=file_bytes,
            filename=file_path.name,
            content_type=content_type,
            actor=eval_actor,
        )

        failures: list[str] = []
        field_failures: list[str] = []
        if record.status != expected_status:
            failures.append(f"status: expected {expected_status}, got {record.status}")

        actual_math_status = (
            math_preview.suggested_status.value if math_preview is not None else None
        )
        if expected_math_status is not None and actual_math_status != expected_math_status:
            failures.append(
                f"math_status: expected {expected_math_status}, got {actual_math_status}"
            )

        if expected_fields:
            payload = record.extracted_payload or {}
            for field_name, expected_val in expected_fields.items():
                actual_val = payload.get(field_name)
                if field_name in {
                    "declared_subtotal",
                    "declared_vat",
                    "declared_total",
                    "discount_amount",
                    "exchange_rate",
                    "vat_rate",
                }:
                    if actual_val is None or Decimal(str(actual_val)) != Decimal(str(expected_val)):
                        field_failures.append(
                            f"{field_name}: expected {expected_val}, got {actual_val}"
                        )
                elif actual_val != expected_val:
                    field_failures.append(
                        f"{field_name}: expected {expected_val!r}, got {actual_val!r}"
                    )
        failures.extend(field_failures)

        if expected_status == "MANUAL_ENTRY" and not record.validation_errors:
            failures.append("MANUAL_ENTRY case must record at least one validation_error")

        # A MANUAL_ENTRY case in the manifest is one whose extraction cannot be trusted,
        # so accepting it counts as wrong even when no expected_fields are listed.
        accepted = record.status == "EXTRACTED"
        extraction_matched = expected_status == "EXTRACTED" and not field_failures

        results.append(
            EvalCaseResult(
                case_id=case_id,
                filename=file_path.name,
                passed=len(failures) == 0,
                expected_status=expected_status,
                actual_status=record.status,
                expected_math_status=expected_math_status,
                actual_math_status=actual_math_status,
                failures=failures,
                latency_ms=record.latency_ms,
                effective_confidence=record.confidence,
                accepted=accepted,
                extraction_matched=extraction_matched,
                false_accept=accepted and not extraction_matched,
            )
        )

    total = len(results)
    passed = sum(1 for r in results if r.passed)
    pass_rate = (Decimal(passed) / Decimal(total)) if total > 0 else Decimal("0")
    return EvalReport(
        total_cases=total,
        passed_cases=passed,
        pass_rate=pass_rate,
        results=results,
        min_confidence=min_confidence,
        false_accept_count=sum(1 for r in results if r.false_accept),
    )


# --- PRD-002 einvoice eval (T-206): per-field scoring across branches ---------

CRITICAL_FIELDS = (
    "invoice_no",
    "vendor_tax_code",
    "invoice_template_code",
    "invoice_series",
    "currency",
    "exchange_rate",
    "discount_amount",
    "vat_rate",
    "declared_subtotal",
    "declared_vat",
    "declared_total",
)
_NUMERIC_FIELDS = frozenset(
    {
        "exchange_rate",
        "discount_amount",
        "vat_rate",
        "declared_subtotal",
        "declared_vat",
        "declared_total",
        # Line-item quantity/unit_price are compared numerically too (so
        # 2, "2" and Decimal("2") are the same value at the same index).
        "quantity",
        "unit_price",
    }
)
_SKIPPED_BUDGET = "SKIPPED_BUDGET"
_SKIPPED_RATE_LIMITED = "SKIPPED_RATE_LIMITED"


@dataclass(frozen=True, slots=True)
class BranchEvalCaseResult:
    case_id: str
    branch: str
    level: str
    filename: str
    expected_status: str
    actual_status: str
    field_results: dict[str, bool]
    critical_all_correct: bool
    lines_expected: int
    lines_matched: int
    description_similarity: Decimal
    false_accept: bool
    false_reject: bool
    from_cache: bool
    skipped_budget: bool
    latency_ms: int
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal | None


@dataclass(frozen=True, slots=True)
class EinvoiceEvalReport:
    results: list[BranchEvalCaseResult]
    summary: dict[str, Any]


def _coerce_provider_status_code(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _record_provider_status_code(record: Any) -> int | None:
    # Structured provider status is added by the provider layer; older records
    # may not carry the field at all, so read it defensively.
    return _coerce_provider_status_code(
        getattr(record, "provider_status_code", None) or getattr(record, "error_status_code", None)
    )


def _field_correct(field: str, expected: Any, actual: Any) -> bool:
    if actual is None:
        return False
    if field in _NUMERIC_FIELDS:
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except Exception:
            return False
    return str(actual).strip() == str(expected).strip()


def _description_similarity(expected: str, actual: str) -> Decimal:
    if _rf_fuzz is not None:
        ratio = _rf_fuzz.ratio(expected, actual) / 100
    else:
        ratio = difflib.SequenceMatcher(None, expected, actual).ratio()
    return Decimal(str(round(ratio, 4)))


def _score_payload(
    expected: dict[str, Any], payload: dict[str, Any] | None
) -> tuple[dict[str, bool], int, int, int, Decimal]:
    actual_payload = payload or {}
    field_results: dict[str, bool] = {}
    for field in CRITICAL_FIELDS:
        if field in expected:
            field_results[field] = _field_correct(field, expected[field], actual_payload.get(field))
    expected_lines: list[dict[str, Any]] = list(expected.get("line_items") or [])
    actual_lines: list[dict[str, Any]] = list(actual_payload.get("line_items") or [])
    matched = 0
    similarities: list[Decimal] = []
    for idx, exp_line in enumerate(expected_lines):
        if idx >= len(actual_lines):
            break
        act_line = actual_lines[idx]
        qty_ok = _field_correct("quantity", exp_line.get("quantity"), act_line.get("quantity"))
        price_ok = _field_correct(
            "unit_price", exp_line.get("unit_price"), act_line.get("unit_price")
        )
        if qty_ok and price_ok:
            matched += 1
        similarities.append(
            _description_similarity(
                str(exp_line.get("description", "")), str(act_line.get("description", ""))
            )
        )
    avg_similarity = (
        sum(similarities, Decimal("0")) / Decimal(len(similarities))
        if similarities
        else Decimal("0")
    )
    return field_results, len(expected_lines), matched, len(actual_lines), avg_similarity


def _provider_model_and_prompt(service: AIExtractionService) -> tuple[str, str]:
    provider = getattr(service, "_provider", None)
    model = getattr(provider, "model_name", None) or getattr(provider, "_model_name", None)
    prompt = getattr(service, "_prompt_version", None)
    return (str(model) if model else "unknown-model", str(prompt) if prompt else "unknown-prompt")


def _prompt_fingerprint() -> str:
    digest = hashlib.sha256(
        (INVOICE_EXTRACTION_PROMPT + "\n" + OPENAI_JSON_SYSTEM_PROMPT).encode("utf-8")
    ).hexdigest()
    return digest[:8]


def _cache_key(branch: str, case_id: str, level: str, model: str, prompt: str) -> str:
    # The prompt-text fingerprint is part of the key: editing a prompt must
    # invalidate cached raw results even if prompt_version was not bumped.
    raw = f"{branch}__{case_id}__{level}__{model}__{prompt}__p{_prompt_fingerprint()}"
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in raw)


def _summarize(results: list[BranchEvalCaseResult]) -> dict[str, Any]:
    grouped: dict[tuple[str, str], list[BranchEvalCaseResult]] = {}
    for r in results:
        grouped.setdefault((r.branch, r.level), []).append(r)
    summary: dict[str, Any] = {}
    for (branch, level), items in sorted(grouped.items()):
        scored = [
            r
            for r in items
            if not r.skipped_budget
            and r.actual_status not in {_SKIPPED_BUDGET, _SKIPPED_RATE_LIMITED}
        ]
        field_accuracy: dict[str, str] = {}
        all_fields = sorted({f for r in scored for f in r.field_results})
        for field in all_fields:
            denom = sum(1 for r in scored if field in r.field_results)
            correct = sum(1 for r in scored if r.field_results.get(field))
            field_accuracy[field] = str(Decimal(correct) / Decimal(denom)) if denom else "0"
        known_costs = [r.estimated_cost_usd for r in scored if r.estimated_cost_usd is not None]
        lines_expected = sum(r.lines_expected for r in scored)
        lines_matched = sum(r.lines_matched for r in scored)
        summary.setdefault(branch, {})[level] = {
            "cases": len(scored),
            "skipped": len(items) - len(scored),
            "field_accuracy": field_accuracy,
            "document_exact_rate": str(
                Decimal(sum(1 for r in scored if r.critical_all_correct)) / Decimal(len(scored))
            )
            if scored
            else "0",
            "false_accept_count": sum(1 for r in scored if r.false_accept),
            "false_reject_count": sum(1 for r in scored if r.false_reject),
            "line_items_matched": lines_matched,
            "line_items_expected": lines_expected,
            "line_item_accuracy": str(Decimal(lines_matched) / Decimal(lines_expected))
            if lines_expected
            else "0",
            "description_similarity_avg": str(
                sum((r.description_similarity for r in scored), Decimal("0")) / Decimal(len(scored))
            )
            if scored
            else "0",
            "total_input_tokens": sum(r.input_tokens for r in scored),
            "total_output_tokens": sum(r.output_tokens for r in scored),
            "total_known_cost_usd": str(sum(known_costs, Decimal("0"))),
            "unknown_cost_count": sum(1 for r in scored if r.estimated_cost_usd is None),
            "avg_latency_ms": int(sum(r.latency_ms for r in scored) / len(scored)) if scored else 0,
        }
    return summary


def run_einvoice_eval(
    *,
    manifest_path: Path,
    branch_services: dict[str, AIExtractionService],
    cache_dir: Path | None = None,
    max_calls: int | None = None,
    throttle_seconds: float = 0.0,
    sleep: Any = time.sleep,
) -> EinvoiceEvalReport:
    """Run PRD-002 einvoice eval branches over a synthetic manifest (T-206).

    Branch keys: ``xml`` (signed XML + error variants), ``textlayer`` (PDF
    text layer), ``ocr-<level>`` (per-page scans joined, OCR'd locally).
    Refuses to run unless the manifest is marked ``synthetic: true`` so real
    documents can never be sent to a free-tier provider by accident. Results
    are cached per (case, branch, level, model, prompt_version); ``max_calls``
    caps uncached provider calls and a structured provider 429 status stops
    the current branch (remaining uncached cases are reported as skipped,
    never retried blindly); a 429 result is not written to the cache.
    """
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("synthetic") is not True:
        raise ValueError("Refusing to run einvoice eval: manifest is not marked synthetic:true")
    base_dir = manifest_path.parent
    cases: list[dict[str, Any]] = list(manifest.get("cases") or [])
    variants: list[dict[str, Any]] = list(manifest.get("xml_variants") or [])
    actor = ActorContext(actor_id="eval-runner", role=ActorRole.N8N_BOT)

    # Resolve each branch into (case_id, level, filename, extractor) jobs.
    jobs: list[tuple[str, str, str, str, dict[str, Any], str]] = []
    for branch in branch_services:
        if branch == "xml":
            for case in cases:
                jobs.append(
                    (branch, str(case["id"]), "xml", str(case["xml"]), case, "application/xml")
                )
            for variant in variants:
                jobs.append(
                    (
                        branch,
                        str(variant["id"]),
                        "xml-variant",
                        str(variant["xml"]),
                        variant,
                        "application/xml",
                    )
                )
        elif branch == "textlayer":
            for case in cases:
                jobs.append(
                    (
                        branch,
                        str(case["id"]),
                        "clean-pdf",
                        str(case["pdf"]),
                        case,
                        "application/pdf",
                    )
                )
        elif branch.startswith("ocr-"):
            level = branch[len("ocr-") :]
            for case in cases:
                scans = (case.get("scans") or {}).get(level) or []
                if scans:
                    # One job per document: pages are OCR'd and joined below.
                    jobs.append((branch, str(case["id"]), level, str(scans[0]), case, "image/jpeg"))
        else:
            raise ValueError(f"Unknown eval branch: {branch!r}")

    results: list[BranchEvalCaseResult] = []
    calls_made = 0
    rate_limited_branches: set[str] = set()

    for branch, case_id, level, rel_file, entry, content_type in jobs:
        service = branch_services[branch]
        model_name, prompt_version = _provider_model_and_prompt(service)
        expected: dict[str, Any] = entry.get("expected") or {}
        expected_status = str(entry.get("expected_xml_status") or "EXTRACTED")
        cache_path: Path | None = None
        if cache_dir is not None:
            cache_path = cache_dir / (
                _cache_key(branch, case_id, level, model_name, prompt_version) + ".json"
            )

        cached: dict[str, Any] | None = None
        if cache_path is not None and cache_path.exists():
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                loaded.get("model_name") == model_name
                and loaded.get("prompt_version") == prompt_version
            ):
                cached = loaded

        if cached is None:
            if branch in rate_limited_branches:
                results.append(
                    BranchEvalCaseResult(
                        case_id=case_id,
                        branch=branch,
                        level=level,
                        filename=Path(rel_file).name,
                        expected_status=expected_status,
                        actual_status=_SKIPPED_RATE_LIMITED,
                        field_results={},
                        critical_all_correct=False,
                        lines_expected=0,
                        lines_matched=0,
                        description_similarity=Decimal("0"),
                        false_accept=False,
                        false_reject=False,
                        from_cache=False,
                        skipped_budget=True,
                        latency_ms=0,
                        input_tokens=0,
                        output_tokens=0,
                        estimated_cost_usd=None,
                    )
                )
                continue
            if max_calls is not None and calls_made >= max_calls:
                results.append(
                    BranchEvalCaseResult(
                        case_id=case_id,
                        branch=branch,
                        level=level,
                        filename=Path(rel_file).name,
                        expected_status=expected_status,
                        actual_status=_SKIPPED_BUDGET,
                        field_results={},
                        critical_all_correct=False,
                        lines_expected=0,
                        lines_matched=0,
                        description_similarity=Decimal("0"),
                        false_accept=False,
                        false_reject=False,
                        from_cache=False,
                        skipped_budget=True,
                        latency_ms=0,
                        input_tokens=0,
                        output_tokens=0,
                        estimated_cost_usd=None,
                    )
                )
                continue
            if throttle_seconds > 0:
                sleep(throttle_seconds)
            calls_made += 1
            file_path = base_dir / rel_file
            raw_bytes = file_path.read_bytes()
            if branch == "textlayer":
                document = pypdfium2.PdfDocument(raw_bytes)
                try:
                    text = "\n".join(str(page.get_textpage().get_text_range()) for page in document)
                finally:
                    document.close()
                send_bytes: bytes = text.encode("utf-8")
                send_type = "text/plain"
                send_name = f"{case_id}.txt"
            elif branch.startswith("ocr-"):
                # OCR every page of the document locally, join the text, and
                # score once at document level. The branch service receives
                # text/plain (the OCR wrapper passes text through; a plain
                # inner provider receives the same reconstructed text).
                provider_obj = getattr(service, "_provider", None)
                dpi = int(getattr(provider_obj, "_dpi", 300) or 300)
                lang = str(getattr(provider_obj, "_lang", "vie+eng") or "vie+eng")
                scan_rels = (entry.get("scans") or {}).get(level) or [rel_file]
                joined = "\n".join(
                    ocr_invoice_text(
                        (base_dir / str(scan_rel)).read_bytes(),
                        "image/jpeg",
                        dpi=dpi,
                        lang=lang,
                    )
                    for scan_rel in scan_rels
                )
                send_bytes = joined.encode("utf-8")
                send_type = "text/plain"
                send_name = f"{case_id}.txt"
            else:
                send_bytes = raw_bytes
                send_type = content_type
                send_name = file_path.name
            record, _math, _dedup = service.extract_invoice(
                file_bytes=send_bytes,
                filename=send_name,
                content_type=send_type,
                actor=actor,
            )
            provider_status_code = _record_provider_status_code(record)
            cached = {
                "model_name": model_name,
                "prompt_version": prompt_version,
                "status": str(record.status),
                "confidence": str(record.confidence),
                "extracted_payload": record.extracted_payload,
                "validation_errors": list(record.validation_errors),
                "latency_ms": int(record.latency_ms),
                "input_tokens": int(record.input_tokens),
                "output_tokens": int(record.output_tokens),
                "estimated_cost_usd": (
                    str(record.estimated_cost_usd)
                    if record.estimated_cost_usd is not None
                    else None
                ),
            }
            if provider_status_code is not None:
                cached["provider_status_code"] = provider_status_code
            # Check the structured 429 status before any cache write: a
            # rate-limited result must never be cached (a later run would
            # otherwise replay it as a legitimate result), and the branch
            # stops here. The current case is still scored from the
            # in-memory record below.
            if provider_status_code == 429:
                rate_limited_branches.add(branch)
            elif cache_path is not None:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps(cached, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            from_cache = False
        else:
            from_cache = True
            # A cached 429 (written by an older run/tool) still stops the
            # branch for subsequent uncached cases; legacy cache entries
            # without the field are read via .get() and simply yield None.
            if _coerce_provider_status_code(cached.get("provider_status_code")) == 429:
                rate_limited_branches.add(branch)

        assert cached is not None
        payload = cached.get("extracted_payload")
        field_results, lines_expected, lines_matched, lines_actual, similarity = _score_payload(
            expected, payload if isinstance(payload, dict) else None
        )
        actual_status = str(cached["status"])
        accepted = actual_status == "EXTRACTED"
        # Critical correctness is whole-document: when the expected payload
        # carries line_items, every expected line must match at the same
        # index (quantity and unit_price correct), the line count must be
        # identical, and every expected critical field must be correct.
        # Totals alone passing (e.g. 2x100k extracted as 1x200k) is wrong.
        if "line_items" in expected:
            lines_correct = lines_matched == lines_expected and lines_actual == lines_expected
            critical_correct = all(field_results.values()) and lines_correct
        else:
            critical_correct = bool(field_results) and all(field_results.values())
        if not expected:
            critical_correct = actual_status == expected_status
        # False accept means the gate let a WRONG extraction through. When the
        # manifest carries expected fields, wrongness is whole-document as
        # above: a case expected MANUAL_ENTRY by branch policy (e.g. the XML
        # TChat=3 discount rule R2) whose whole document extracts correctly
        # is not a false accept, but an accepted whole-document mismatch
        # (critical fields and/or lines) is one. Without expected fields,
        # accepting a should-be-manual case is a false accept.
        if expected:
            false_accept = accepted and not critical_correct
        else:
            false_accept = accepted and expected_status == "MANUAL_ENTRY"
        false_reject = expected_status == "EXTRACTED" and not accepted
        cost_raw = cached.get("estimated_cost_usd")
        results.append(
            BranchEvalCaseResult(
                case_id=case_id,
                branch=branch,
                level=level,
                filename=Path(rel_file).name,
                expected_status=expected_status,
                actual_status=actual_status,
                field_results=field_results,
                critical_all_correct=critical_correct,
                lines_expected=lines_expected,
                lines_matched=lines_matched,
                description_similarity=similarity,
                false_accept=false_accept,
                false_reject=false_reject,
                from_cache=from_cache,
                skipped_budget=False,
                latency_ms=int(cached.get("latency_ms") or 0),
                input_tokens=int(cached.get("input_tokens") or 0),
                output_tokens=int(cached.get("output_tokens") or 0),
                estimated_cost_usd=Decimal(str(cost_raw)) if cost_raw is not None else None,
            )
        )

    return EinvoiceEvalReport(results=results, summary=_summarize(results))
