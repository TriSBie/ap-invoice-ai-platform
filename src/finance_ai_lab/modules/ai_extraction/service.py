import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from pydantic import ValidationError

from finance_ai_lab.core.exceptions import DomainError, NotFoundError
from finance_ai_lab.core.money import MAX_NUMERIC_18_2
from finance_ai_lab.core.security import ActorContext
from finance_ai_lab.modules.ai_extraction.providers import (
    InvoiceExtractorProvider,
    LocalStructuredInvoiceExtractor,
    ProviderRawResult,
)
from finance_ai_lab.modules.ai_extraction.repository import (
    CreateExtractionData,
    ExtractionMetricsSummary,
    ExtractionRecord,
    ExtractionRepository,
)
from finance_ai_lab.modules.ai_extraction.schemas import (
    ALLOWED_CONTENT_TYPES,
    ExtractedInvoicePayload,
    ExtractionStatus,
)
from finance_ai_lab.modules.finance_ap.schemas import (
    InvoiceCreateRequest,
    InvoiceValidateResponse,
)
from finance_ai_lab.modules.finance_ap.service import FinanceAPService


def _sanitize_filename(filename: str | None) -> str:
    """Strips directory components so uploaded filenames cannot inject paths."""
    raw = (filename or "").strip()
    if not raw:
        return "unnamed"
    base = PureWindowsPath(PurePosixPath(raw).name).name.strip()
    return (base or "unnamed")[:255]


def _validate_file_upload(*, file_bytes: bytes, content_type: str, max_file_bytes: int) -> str:
    """Validates file size, MIME allowlist, and magic bytes (blocks spoofed uploads)."""
    normalized_type = content_type.split(";", 1)[0].strip().lower()
    if normalized_type not in ALLOWED_CONTENT_TYPES:
        raise DomainError(
            code="UNSUPPORTED_MEDIA_TYPE",
            message=(
                f"Content-Type '{normalized_type}' is not allowed; "
                f"expected one of {sorted(ALLOWED_CONTENT_TYPES)}"
            ),
            http_status=415,
        )
    if len(file_bytes) == 0:
        raise DomainError(
            code="EMPTY_FILE",
            message="Uploaded invoice file is empty",
            http_status=422,
        )
    if len(file_bytes) > max_file_bytes:
        raise DomainError(
            code="FILE_TOO_LARGE",
            message=f"File exceeds maximum allowed size of {max_file_bytes} bytes",
            http_status=413,
        )

    if normalized_type == "application/pdf" and not file_bytes.startswith(b"%PDF-"):
        raise DomainError(
            code="INVALID_FILE_SIGNATURE",
            message="File claims application/pdf but lacks valid %PDF- magic header",
            http_status=422,
        )
    if normalized_type == "image/png" and not file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise DomainError(
            code="INVALID_FILE_SIGNATURE",
            message="File claims image/png but lacks valid PNG magic header",
            http_status=422,
        )
    if normalized_type == "image/jpeg" and not file_bytes.startswith(b"\xff\xd8\xff"):
        raise DomainError(
            code="INVALID_FILE_SIGNATURE",
            message="File claims image/jpeg but lacks valid JPEG magic header",
            http_status=422,
        )
    if normalized_type == "text/plain":
        if b"\x00" in file_bytes:
            raise DomainError(
                code="INVALID_FILE_SIGNATURE",
                message="text/plain upload must not contain binary NUL bytes",
                http_status=422,
            )
        try:
            file_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DomainError(
                code="INVALID_FILE_SIGNATURE",
                message="text/plain upload must be valid UTF-8 text",
                http_status=422,
            ) from exc

    return normalized_type


def _format_validation_errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in exc.errors()]


class AIExtractionService:
    """Orchestrates Trust Boundary #2 (LLM/OCR -> Pydantic Firewall -> Finance AP).

    Keeps zero FastAPI imports so unit tests and golden evals run directly in Python.
    """

    def __init__(
        self,
        *,
        provider: InvoiceExtractorProvider | None = None,
        repo: ExtractionRepository | None = None,
        finance_ap_service: FinanceAPService | None = None,
        prompt_version: str = "ap-invoice-v1",
        max_file_bytes: int = 5 * 1024 * 1024,
        min_confidence: Decimal = Decimal("0.75"),
    ) -> None:
        self._provider: InvoiceExtractorProvider = provider or LocalStructuredInvoiceExtractor()
        self._repo = repo
        self._finance_ap_service = finance_ap_service
        self._math_validator = FinanceAPService()
        self._prompt_version = prompt_version
        self._max_file_bytes = max_file_bytes
        self._min_confidence = min_confidence

    def _require_repo(self) -> ExtractionRepository:
        if self._repo is None:
            raise RuntimeError("ExtractionRepository is required for persistence operations")
        return self._repo

    def _compute_math_preview(
        self, payload_dict: dict[str, Any] | None, actor: ActorContext
    ) -> InvoiceValidateResponse | None:
        if payload_dict is None:
            return None
        try:
            invoice_req = InvoiceCreateRequest.model_validate(payload_dict)
        except ValidationError:
            return None
        return self._math_validator.validate_invoice_math(payload=invoice_req, actor=actor)

    def _evaluate_raw_result(
        self,
        *,
        raw: ProviderRawResult,
        actor: ActorContext,
    ) -> tuple[
        ExtractionStatus,
        Decimal,
        dict[str, Any] | None,
        list[str],
        InvoiceValidateResponse | None,
    ]:
        """Applies strict Pydantic schema + Finance math firewall on untrusted AI output."""
        if raw.error or raw.raw_json is None:
            return (
                ExtractionStatus.MANUAL_ENTRY,
                Decimal("0.000"),
                None,
                [raw.error or "Extractor returned empty payload"],
                None,
            )

        try:
            structured = ExtractedInvoicePayload.model_validate(raw.raw_json)
        except ValidationError as exc:
            return (
                ExtractionStatus.MANUAL_ENTRY,
                Decimal("0.000"),
                None,
                [f"Schema validation failed: {e}" for e in _format_validation_errors(exc)],
                None,
            )

        errors: list[str] = list(structured.warnings)
        try:
            invoice_req = structured.to_invoice_create_request()
        except ValidationError as exc:
            errors.extend(
                f"Finance domain validation failed: {e}" for e in _format_validation_errors(exc)
            )
            return (
                ExtractionStatus.MANUAL_ENTRY,
                structured.confidence,
                None,
                errors,
                None,
            )

        if structured.confidence < self._min_confidence:
            errors.append(
                f"Extraction confidence {structured.confidence} is below "
                f"minimum threshold {self._min_confidence}"
            )
            return (
                ExtractionStatus.MANUAL_ENTRY,
                structured.confidence,
                None,
                errors,
                None,
            )

        math_preview = self._math_validator.validate_invoice_math(payload=invoice_req, actor=actor)
        overflow_fields = [
            field_name
            for field_name, value in (
                ("computed_subtotal", math_preview.computed_subtotal),
                ("computed_vat", math_preview.computed_vat),
                ("computed_total", math_preview.computed_total),
                ("base_total_vnd", math_preview.base_total_vnd),
            )
            if value > MAX_NUMERIC_18_2
        ]
        if overflow_fields:
            for field_name in overflow_fields:
                errors.append(f"Computed {field_name} exceeds PostgreSQL NUMERIC(18,2) limit")
            return (
                ExtractionStatus.MANUAL_ENTRY,
                structured.confidence,
                None,
                errors,
                math_preview,
            )

        canonical_payload = invoice_req.model_dump(mode="json")
        return (
            ExtractionStatus.EXTRACTED,
            structured.confidence,
            canonical_payload,
            errors,
            math_preview,
        )

    def extract_invoice(
        self,
        *,
        file_bytes: bytes,
        filename: str | None,
        content_type: str,
        actor: ActorContext,
        auto_submit: bool = False,
        request_id: str | None = None,
    ) -> tuple[ExtractionRecord, InvoiceValidateResponse | None, bool]:
        """Extracts structured invoice JSON, deduplicates by SHA-256, and falls back safely.

        Returns (ExtractionRecord, math_preview, deduplicated).
        """
        safe_type = _validate_file_upload(
            file_bytes=file_bytes,
            content_type=content_type,
            max_file_bytes=self._max_file_bytes,
        )
        safe_name = _sanitize_filename(filename)
        file_sha256 = hashlib.sha256(file_bytes).hexdigest()

        # 1. Fast-path SHA-256 deduplication before paying any LLM tokens
        if self._repo is not None:
            existing = self._repo.get_by_sha256(file_sha256, self._prompt_version)
            if existing is not None:
                math_preview = self._compute_math_preview(existing.extracted_payload, actor)
                existing = self._maybe_auto_submit(
                    record=existing,
                    actor=actor,
                    auto_submit=auto_submit,
                    request_id=request_id,
                )
                return existing, math_preview, True

        # 2. Invoke external/local provider inside a fail-safe boundary (never 500 on AI crash)
        try:
            raw = self._provider.extract(
                file_bytes=file_bytes,
                content_type=safe_type,
                filename=safe_name,
                prompt_version=self._prompt_version,
            )
        except Exception as exc:
            raw = ProviderRawResult(
                provider=getattr(self._provider, "provider_name", "unknown"),
                model_name=getattr(self._provider, "model_name", "unknown"),
                raw_json=None,
                raw_text=None,
                input_tokens=0,
                output_tokens=0,
                estimated_cost_usd=Decimal("0.000000"),
                latency_ms=0,
                error=f"Extractor crashed unexpectedly: {type(exc).__name__}",
            )

        # 3. Trust Boundary #2: Pydantic schema + Finance math firewall
        extraction_status, confidence, canonical_payload, validation_errors, math_preview = (
            self._evaluate_raw_result(raw=raw, actor=actor)
        )

        create_data = CreateExtractionData(
            file_sha256=file_sha256,
            filename=safe_name,
            content_type=safe_type,
            file_size_bytes=len(file_bytes),
            provider=raw.provider,
            model_name=raw.model_name,
            prompt_version=self._prompt_version,
            status=extraction_status.value,
            confidence=confidence,
            input_tokens=raw.input_tokens,
            output_tokens=raw.output_tokens,
            estimated_cost_usd=raw.estimated_cost_usd,
            latency_ms=raw.latency_ms,
            raw_output=raw.raw_json,
            extracted_payload=canonical_payload,
            validation_errors=validation_errors,
            created_by=actor.actor_id,
            request_id=request_id,
        )

        if self._repo is None:
            now = datetime.now(UTC)
            ephemeral = ExtractionRecord(
                id=0,
                file_sha256=create_data.file_sha256,
                filename=create_data.filename,
                content_type=create_data.content_type,
                file_size_bytes=create_data.file_size_bytes,
                provider=create_data.provider,
                model_name=create_data.model_name,
                prompt_version=create_data.prompt_version,
                status=create_data.status,
                confidence=create_data.confidence,
                input_tokens=create_data.input_tokens,
                output_tokens=create_data.output_tokens,
                estimated_cost_usd=create_data.estimated_cost_usd,
                latency_ms=create_data.latency_ms,
                raw_output=create_data.raw_output,
                extracted_payload=create_data.extracted_payload,
                validation_errors=create_data.validation_errors,
                linked_invoice_id=None,
                created_by=create_data.created_by,
                request_id=create_data.request_id,
                created_at=now,
                updated_at=now,
            )
            return ephemeral, math_preview, False

        record, created = self._repo.insert_or_get_dedup(create_data)
        deduplicated = not created
        record = self._maybe_auto_submit(
            record=record,
            actor=actor,
            auto_submit=auto_submit,
            request_id=request_id,
        )
        return record, math_preview, deduplicated

    def _maybe_auto_submit(
        self,
        *,
        record: ExtractionRecord,
        actor: ActorContext,
        auto_submit: bool,
        request_id: str | None,
    ) -> ExtractionRecord:
        if (
            not auto_submit
            or record.status != ExtractionStatus.EXTRACTED.value
            or record.linked_invoice_id is not None
            or record.extracted_payload is None
            or self._finance_ap_service is None
            or self._repo is None
        ):
            return record

        invoice_req = InvoiceCreateRequest.model_validate(record.extracted_payload)
        idem_key = f"ai-ext-{record.file_sha256[:24]}-{record.prompt_version}"
        invoice_record, _ = self._finance_ap_service.submit_invoice(
            payload=invoice_req,
            actor=actor,
            idempotency_key=idem_key,
            request_id=request_id,
        )
        return self._repo.link_invoice(record.id, invoice_record.id)

    def get_linked_invoice_outcome(
        self, linked_invoice_id: int | None
    ) -> tuple[str | None, list[str]]:
        """Resolves linked Finance AP invoice status & discrepancies via FinanceAPService.

        Ensures downstream orchestrators (n8n Switch) route on the real 3-Way Match ledger
        status rather than only the stateless math_preview.
        """
        if linked_invoice_id is None or self._finance_ap_service is None:
            return None, []
        try:
            invoice_record, _ = self._finance_ap_service.get_invoice_detail(linked_invoice_id)
        except NotFoundError:
            return None, []
        return invoice_record.status, list(invoice_record.discrepancies)

    def get_extraction(self, extraction_id: int) -> ExtractionRecord:
        repo = self._require_repo()
        record = repo.get_by_id(extraction_id)
        if record is None:
            raise NotFoundError(
                code="EXTRACTION_NOT_FOUND",
                message=f"Extraction {extraction_id} not found",
            )
        return record

    def list_extractions(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ExtractionRecord]:
        return self._require_repo().list_extractions(
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )

    def get_metrics_summary(self) -> ExtractionMetricsSummary:
        return self._require_repo().get_metrics_summary()
