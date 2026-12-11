import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.ai_extraction.providers import InvoiceExtractorProvider
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService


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
