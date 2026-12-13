from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from psycopg.types.json import Jsonb

from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import NotFoundError


@dataclass(frozen=True, slots=True)
class CreateExtractionData:
    file_sha256: str
    filename: str
    content_type: str
    file_size_bytes: int
    provider: str
    model_name: str
    prompt_version: str
    status: str
    confidence: Decimal
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal | None
    latency_ms: int
    raw_output: dict[str, Any] | None
    extracted_payload: dict[str, Any] | None
    validation_errors: list[str]
    created_by: str
    request_id: str | None
    # Not persisted: carries the provider HTTP status for this run only
    # (eval runner uses it to stop on 429 without caching transient errors).
    provider_status_code: int | None = None


@dataclass(frozen=True, slots=True)
class ExtractionRecord:
    id: int
    file_sha256: str
    filename: str
    content_type: str
    file_size_bytes: int
    provider: str
    model_name: str
    prompt_version: str
    status: str
    confidence: Decimal
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal | None
    latency_ms: int
    raw_output: dict[str, Any] | None
    extracted_payload: dict[str, Any] | None
    validation_errors: list[str]
    linked_invoice_id: int | None
    created_by: str
    request_id: str | None
    created_at: datetime
    updated_at: datetime
    provider_status_code: int | None = None


@dataclass(frozen=True, slots=True)
class ExtractionMetricsSummary:
    total_extractions: int
    extracted_count: int
    submitted_count: int
    manual_entry_count: int
    total_input_tokens: int
    total_output_tokens: int
    total_estimated_cost_usd: Decimal
    avg_latency_ms: int
    unknown_cost_count: int = 0


class ExtractionRepository(Protocol):
    def get_by_sha256(self, file_sha256: str, prompt_version: str) -> ExtractionRecord | None: ...

    def insert_or_get_dedup(self, data: CreateExtractionData) -> tuple[ExtractionRecord, bool]: ...

    def get_by_id(self, extraction_id: int) -> ExtractionRecord | None: ...

    def list_extractions(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ExtractionRecord]: ...

    def link_invoice(self, extraction_id: int, invoice_id: int) -> ExtractionRecord: ...

    def get_metrics_summary(self) -> ExtractionMetricsSummary: ...


def _row_to_record(row: dict[str, Any]) -> ExtractionRecord:
    return ExtractionRecord(
        id=int(row["id"]),
        file_sha256=str(row["file_sha256"]),
        filename=str(row["filename"]),
        content_type=str(row["content_type"]),
        file_size_bytes=int(row["file_size_bytes"]),
        provider=str(row["provider"]),
        model_name=str(row["model_name"]),
        prompt_version=str(row["prompt_version"]),
        status=str(row["status"]),
        confidence=Decimal(str(row["confidence"])),
        input_tokens=int(row["input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        estimated_cost_usd=(
            Decimal(str(row["estimated_cost_usd"]))
            if row["estimated_cost_usd"] is not None
            else None
        ),
        latency_ms=int(row["latency_ms"]),
        raw_output=dict(row["raw_output"]) if row["raw_output"] is not None else None,
        extracted_payload=(
            dict(row["extracted_payload"]) if row["extracted_payload"] is not None else None
        ),
        validation_errors=[str(e) for e in (row["validation_errors"] or [])],
        linked_invoice_id=(
            int(row["linked_invoice_id"]) if row["linked_invoice_id"] is not None else None
        ),
        created_by=str(row["created_by"]),
        request_id=str(row["request_id"]) if row["request_id"] is not None else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class PostgresExtractionRepository:
    """PostgreSQL repository for ai_extractions with race-safe SHA-256 deduplication."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get_by_sha256(self, file_sha256: str, prompt_version: str) -> ExtractionRecord | None:
        with self._db.connection() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM ai_extractions
                WHERE file_sha256 = %s
                  AND prompt_version = %s
                  AND status IN ('EXTRACTED', 'SUBMITTED')
                """,
                (file_sha256, prompt_version),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    def insert_or_get_dedup(self, data: CreateExtractionData) -> tuple[ExtractionRecord, bool]:
        """Atomically inserts a new extraction or returns the concurrent winner.

        MANUAL_ENTRY attempts are always inserted for full auditability without
        poisoning the partial unique dedup index reserved for EXTRACTED/SUBMITTED.
        """
        params = (
            data.file_sha256,
            data.filename,
            data.content_type,
            data.file_size_bytes,
            data.provider,
            data.model_name,
            data.prompt_version,
            data.status,
            data.confidence,
            data.input_tokens,
            data.output_tokens,
            data.estimated_cost_usd,
            data.latency_ms,
            Jsonb(data.raw_output) if data.raw_output is not None else None,
            Jsonb(data.extracted_payload) if data.extracted_payload is not None else None,
            Jsonb(data.validation_errors),
            data.created_by,
            data.request_id,
        )
        with self._db.transaction() as conn:
            if data.status == "MANUAL_ENTRY":
                inserted = conn.execute(
                    """
                    INSERT INTO ai_extractions (
                        file_sha256, filename, content_type, file_size_bytes,
                        provider, model_name, prompt_version, status, confidence,
                        input_tokens, output_tokens, estimated_cost_usd, latency_ms,
                        raw_output, extracted_payload, validation_errors,
                        created_by, request_id
                    )
                    VALUES (
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s
                    )
                    RETURNING *
                    """,
                    params,
                ).fetchone()
                if inserted is None:  # pragma: no cover — defensive guard
                    raise RuntimeError("Insert into ai_extractions returned no row")
                return _row_to_record(inserted), True

            if data.status not in ("EXTRACTED", "SUBMITTED"):
                raise ValueError(f"Unsupported extraction status: {data.status}")

            inserted = conn.execute(
                """
                INSERT INTO ai_extractions (
                    file_sha256, filename, content_type, file_size_bytes,
                    provider, model_name, prompt_version, status, confidence,
                    input_tokens, output_tokens, estimated_cost_usd, latency_ms,
                    raw_output, extracted_payload, validation_errors,
                    created_by, request_id
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s
                )
                ON CONFLICT (file_sha256, prompt_version)
                    WHERE status IN ('EXTRACTED', 'SUBMITTED')
                    DO NOTHING
                RETURNING *
                """,
                params,
            ).fetchone()
            if inserted is not None:
                return _row_to_record(inserted), True

            existing = conn.execute(
                """
                SELECT *
                FROM ai_extractions
                WHERE file_sha256 = %s
                  AND prompt_version = %s
                  AND status IN ('EXTRACTED', 'SUBMITTED')
                """,
                (data.file_sha256, data.prompt_version),
            ).fetchone()
            if existing is None:  # pragma: no cover — defensive guard
                raise RuntimeError("Conflict on ai_extractions without existing row")
            return _row_to_record(existing), False

    def get_by_id(self, extraction_id: int) -> ExtractionRecord | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM ai_extractions WHERE id = %s",
                (extraction_id,),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    def list_extractions(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ExtractionRecord]:
        with self._db.connection() as conn:
            if status_filter:
                rows = conn.execute(
                    """
                    SELECT *
                    FROM ai_extractions
                    WHERE status = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (status_filter, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT *
                    FROM ai_extractions
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (limit, offset),
                ).fetchall()
        return [_row_to_record(r) for r in rows]

    def link_invoice(self, extraction_id: int, invoice_id: int) -> ExtractionRecord:
        with self._db.transaction() as conn:
            updated = conn.execute(
                """
                UPDATE ai_extractions
                SET linked_invoice_id = %s,
                    status = 'SUBMITTED',
                    updated_at = NOW()
                WHERE id = %s
                RETURNING *
                """,
                (invoice_id, extraction_id),
            ).fetchone()
            if updated is None:
                raise NotFoundError(
                    code="EXTRACTION_NOT_FOUND",
                    message=f"Extraction {extraction_id} not found",
                )
            return _row_to_record(updated)

    def get_metrics_summary(self) -> ExtractionMetricsSummary:
        with self._db.connection() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*)::int AS total_extractions,
                    COUNT(*) FILTER (WHERE status = 'EXTRACTED')::int AS extracted_count,
                    COUNT(*) FILTER (WHERE status = 'SUBMITTED')::int AS submitted_count,
                    COUNT(*) FILTER (WHERE status = 'MANUAL_ENTRY')::int AS manual_entry_count,
                    COALESCE(SUM(input_tokens), 0)::int AS total_input_tokens,
                    COALESCE(SUM(output_tokens), 0)::int AS total_output_tokens,
                    COALESCE(SUM(estimated_cost_usd), 0) AS total_estimated_cost_usd,
                    COUNT(*) FILTER (WHERE estimated_cost_usd IS NULL)::int AS unknown_cost_count,
                    COALESCE(ROUND(AVG(latency_ms))::int, 0) AS avg_latency_ms
                FROM ai_extractions
                """
            ).fetchone()
        if row is None:  # pragma: no cover
            return ExtractionMetricsSummary(0, 0, 0, 0, 0, 0, Decimal("0.000000"), 0, 0)
        return ExtractionMetricsSummary(
            total_extractions=int(row["total_extractions"]),
            extracted_count=int(row["extracted_count"]),
            submitted_count=int(row["submitted_count"]),
            manual_entry_count=int(row["manual_entry_count"]),
            total_input_tokens=int(row["total_input_tokens"]),
            total_output_tokens=int(row["total_output_tokens"]),
            total_estimated_cost_usd=Decimal(str(row["total_estimated_cost_usd"])),
            avg_latency_ms=int(row["avg_latency_ms"]),
            unknown_cost_count=int(row["unknown_cost_count"]),
        )
