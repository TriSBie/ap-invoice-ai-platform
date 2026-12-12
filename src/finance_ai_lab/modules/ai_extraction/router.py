from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status

from finance_ai_lab.core.config import Settings, get_settings
from finance_ai_lab.core.db import require_database
from finance_ai_lab.core.security import ActorContext, ActorRole, require_roles
from finance_ai_lab.modules.ai_extraction.einvoice_xml import XmlEInvoiceExtractor
from finance_ai_lab.modules.ai_extraction.providers import (
    GeminiVisionInvoiceExtractor,
    InvoiceExtractorProvider,
    LocalStructuredInvoiceExtractor,
    OcrGeminiInvoiceExtractor,
    OpenAICompatibleInvoiceExtractor,
)
from finance_ai_lab.modules.ai_extraction.repository import (
    ExtractionRecord,
    PostgresExtractionRepository,
)
from finance_ai_lab.modules.ai_extraction.schemas import (
    ExtractionDTO,
    ExtractionMetricsSummaryDTO,
    ExtractionStatus,
)
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService
from finance_ai_lab.modules.finance_ap.router import build_finance_ap_service
from finance_ai_lab.modules.finance_ap.schemas import InvoiceValidateResponse

router = APIRouter(prefix="/api/v1/ai-extraction", tags=["AI Extraction"])


def build_extractor_provider(settings: Settings) -> InvoiceExtractorProvider:
    if settings.ai_provider == "ocr_gemini":
        if settings.gemini_api_key is None:
            raise RuntimeError("GEMINI_API_KEY is required when AI_PROVIDER=ocr_gemini")
        inner = GeminiVisionInvoiceExtractor(
            api_key=settings.gemini_api_key.get_secret_value(),
            model_name=settings.ai_model_name,
            timeout_seconds=settings.ai_timeout_seconds,
        )
        return OcrGeminiInvoiceExtractor(inner, dpi=settings.ocr_dpi)
    if settings.ai_provider == "gemini":
        if settings.gemini_api_key is None:
            raise RuntimeError("GEMINI_API_KEY is required when AI_PROVIDER=gemini")
        return GeminiVisionInvoiceExtractor(
            api_key=settings.gemini_api_key.get_secret_value(),
            model_name=settings.ai_model_name,
            timeout_seconds=settings.ai_timeout_seconds,
        )
    if settings.ai_provider == "openai_compatible":
        base_url = (settings.ai_base_url or "").strip()
        if settings.ai_api_key is None or not base_url:
            raise RuntimeError(
                "AI_BASE_URL and AI_API_KEY are required when AI_PROVIDER=openai_compatible"
            )
        return OpenAICompatibleInvoiceExtractor(
            base_url=base_url,
            api_key=settings.ai_api_key.get_secret_value(),
            model_name=settings.ai_model_name,
            timeout_seconds=settings.ai_timeout_seconds,
        )
    return LocalStructuredInvoiceExtractor()


def get_extraction_service(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AIExtractionService:
    db = require_database(getattr(request.app.state, "db", None))
    provider = getattr(request.app.state, "ai_provider_override", None) or build_extractor_provider(
        settings
    )
    return AIExtractionService(
        provider=provider,
        xml_provider=XmlEInvoiceExtractor(
            company_tax_code=settings.company_tax_code,
            trusted_ca_pem=settings.einvoice_trusted_ca_pem,
            allow_sha1=settings.einvoice_allow_sha1,
        ),
        repo=PostgresExtractionRepository(db),
        finance_ap_service=build_finance_ap_service(db),
        prompt_version=settings.ai_prompt_version,
        max_file_bytes=settings.ai_max_file_bytes,
        min_confidence=settings.ai_min_confidence,
    )


ExtractionServiceDep = Annotated[AIExtractionService, Depends(get_extraction_service)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
UploadActorDep = Annotated[
    ActorContext,
    Depends(require_roles(ActorRole.MAKER, ActorRole.CHECKER, ActorRole.ADMIN, ActorRole.N8N_BOT)),
]
MetricsActorDep = Annotated[
    ActorContext,
    Depends(require_roles(ActorRole.CHECKER, ActorRole.ADMIN)),
]


def _to_extraction_dto(
    record: ExtractionRecord,
    *,
    math_preview: InvoiceValidateResponse | None = None,
    deduplicated: bool = False,
    linked_invoice_status: str | None = None,
    linked_invoice_discrepancies: list[str] | None = None,
) -> ExtractionDTO:
    data = asdict(record)
    data["math_preview"] = math_preview
    data["deduplicated"] = deduplicated
    data["linked_invoice_status"] = linked_invoice_status
    data["linked_invoice_discrepancies"] = list(linked_invoice_discrepancies or [])
    return ExtractionDTO.model_validate(data)


@router.post(
    "/invoices",
    response_model=ExtractionDTO,
    status_code=status.HTTP_201_CREATED,
)
def extract_invoice_document(
    request: Request,
    response: Response,
    actor: UploadActorDep,
    service: ExtractionServiceDep,
    settings: SettingsDep,
    file: Annotated[UploadFile, File(...)],
    auto_submit: Annotated[bool, Query()] = False,
) -> ExtractionDTO:
    """Uploads a PDF, PNG, JPEG, TXT or signed XML invoice and extracts its fields.

    On low confidence, invalid LLM JSON, or provider failure, records and returns MANUAL_ENTRY
    instead of guessing or failing with 500.
    """
    # Read at most max_file_bytes + 1 so oversized uploads cannot exhaust server memory.
    file_bytes = file.file.read(settings.ai_max_file_bytes + 1)
    request_id = getattr(request.state, "request_id", None)
    record, math_preview, deduplicated = service.extract_invoice(
        file_bytes=file_bytes,
        filename=file.filename,
        content_type=file.content_type or "application/octet-stream",
        actor=actor,
        auto_submit=auto_submit,
        request_id=request_id,
    )
    if deduplicated:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Extraction-Deduplicated"] = "true"
    linked_status, linked_discrepancies = service.get_linked_invoice_outcome(
        record.linked_invoice_id
    )
    return _to_extraction_dto(
        record,
        math_preview=math_preview,
        deduplicated=deduplicated,
        linked_invoice_status=linked_status,
        linked_invoice_discrepancies=linked_discrepancies,
    )


@router.get("/extractions", response_model=list[ExtractionDTO])
def list_extractions(
    _actor: UploadActorDep,
    service: ExtractionServiceDep,
    status_filter: Annotated[ExtractionStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ExtractionDTO]:
    records = service.list_extractions(
        status_filter=status_filter.value if status_filter is not None else None,
        limit=limit,
        offset=offset,
    )
    return [_to_extraction_dto(r) for r in records]


@router.get("/extractions/{extraction_id}", response_model=ExtractionDTO)
def get_extraction_detail(
    extraction_id: int,
    _actor: UploadActorDep,
    service: ExtractionServiceDep,
) -> ExtractionDTO:
    record = service.get_extraction(extraction_id)
    linked_status, linked_discrepancies = service.get_linked_invoice_outcome(
        record.linked_invoice_id
    )
    return _to_extraction_dto(
        record,
        linked_invoice_status=linked_status,
        linked_invoice_discrepancies=linked_discrepancies,
    )


@router.get("/metrics", response_model=ExtractionMetricsSummaryDTO)
def get_extraction_metrics(
    _actor: MetricsActorDep,
    service: ExtractionServiceDep,
) -> ExtractionMetricsSummaryDTO:
    """FinOps & reliability summary: status counts, token usage, cost USD, average latency."""
    return ExtractionMetricsSummaryDTO.model_validate(asdict(service.get_metrics_summary()))
