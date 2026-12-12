from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

import psycopg
from psycopg.types.json import Jsonb

from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import (
    ConflictError,
    ForbiddenActionError,
    NotFoundError,
)


@dataclass(frozen=True)
class PurchaseOrderSummary:
    po_id: int
    po_number: str
    vendor_tax_code: str
    vendor_name: str
    cost_center: str
    currency: str
    ordered_subtotal: Decimal
    ordered_qty: Decimal
    status: str
    received_qty: Decimal
    received_amount: Decimal
    already_billed_amount: Decimal = Decimal("0")
    already_billed_qty: Decimal = Decimal("0")


@dataclass(frozen=True)
class InvoiceIdentity:
    """Document identity used to look up possible duplicates before the insert."""

    vendor_tax_code: str
    invoice_no: str
    invoice_template_code: str | None
    invoice_series: str | None


@dataclass(frozen=True)
class CreateInvoiceData:
    invoice_no: str
    vendor_tax_code: str
    po_number: str | None
    currency: str
    exchange_rate: Decimal
    discount_amount: Decimal
    vat_rate: Decimal
    declared_subtotal: Decimal
    declared_vat: Decimal
    declared_total: Decimal
    computed_subtotal: Decimal
    computed_vat: Decimal
    computed_total: Decimal
    base_total_vnd: Decimal
    line_items: list[dict[str, Any]]
    discrepancies: list[str]
    match_status: str
    status: str
    idempotency_key: str
    request_hash: str
    created_by: str
    invoice_template_code: str | None = None
    invoice_series: str | None = None


@dataclass(frozen=True)
class InvoiceRecord:
    id: int
    invoice_no: str
    vendor_tax_code: str
    po_number: str | None
    currency: str
    exchange_rate: Decimal
    discount_amount: Decimal
    vat_rate: Decimal
    declared_subtotal: Decimal
    declared_vat: Decimal
    declared_total: Decimal
    computed_subtotal: Decimal
    computed_vat: Decimal
    computed_total: Decimal
    base_total_vnd: Decimal
    line_items: list[dict[str, Any]]
    discrepancies: list[str]
    match_status: str
    status: str
    version: int
    idempotency_key: str
    request_hash: str
    created_by: str
    approved_by: str | None
    approved_at: datetime | None
    rejection_reason: str | None
    created_at: datetime
    updated_at: datetime
    invoice_template_code: str | None = None
    invoice_series: str | None = None
    legacy_invoice_no: str | None = None


@dataclass(frozen=True)
class ApprovalLogRecord:
    id: int
    invoice_id: int
    action: str
    actor_id: str
    actor_role: str
    from_status: str | None
    to_status: str
    request_id: str | None
    note: str | None
    snapshot_json: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True)
class ErpOutboxRecord:
    id: int
    aggregate_type: str
    aggregate_id: int
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    status: str
    attempts: int
    last_error: str | None
    created_at: datetime


class InvoiceRepository(Protocol):
    """Persistence contract for Finance AP — decouples service logic from SQL details."""

    def get_po_with_grn_summary(self, po_number: str) -> PurchaseOrderSummary | None: ...

    def get_by_id(self, invoice_id: int) -> InvoiceRecord | None: ...

    def get_by_idempotency_key(self, idempotency_key: str) -> InvoiceRecord | None: ...

    def list_invoices(
        self, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[InvoiceRecord]: ...

    def create_invoice_with_audit(
        self,
        data: CreateInvoiceData,
        actor_role: str,
        request_id: str | None = None,
    ) -> tuple[InvoiceRecord, bool]: ...

    def create_invoice_matched_atomic(
        self,
        po_number: str | None,
        identity: InvoiceIdentity,
        decide: Callable[[PurchaseOrderSummary | None, list[int]], CreateInvoiceData],
        actor_role: str,
        request_id: str | None = None,
    ) -> tuple[InvoiceRecord, bool]: ...

    def approve_invoice_atomic(
        self,
        invoice_id: int,
        expected_version: int,
        actor_id: str,
        actor_role: str,
        request_id: str | None = None,
        note: str | None = None,
    ) -> InvoiceRecord: ...

    def reject_invoice_atomic(
        self,
        invoice_id: int,
        expected_version: int,
        actor_id: str,
        actor_role: str,
        reason: str,
        request_id: str | None = None,
    ) -> InvoiceRecord: ...

    def list_approval_logs(self, invoice_id: int) -> list[ApprovalLogRecord]: ...

    def list_outbox(self, limit: int = 50) -> list[ErpOutboxRecord]: ...


APPROVABLE_STATUSES = frozenset({"AUTO_VALIDATED", "NEEDS_FINANCE_REVIEW"})


def _row_to_invoice(row: dict[str, Any]) -> InvoiceRecord:
    return InvoiceRecord(
        id=int(row["id"]),
        invoice_no=str(row["invoice_no"]),
        vendor_tax_code=str(row["vendor_tax_code"]),
        po_number=row["po_number"],
        currency=str(row["currency"]),
        exchange_rate=Decimal(row["exchange_rate"]),
        discount_amount=Decimal(row["discount_amount"]),
        vat_rate=Decimal(row["vat_rate"]),
        declared_subtotal=Decimal(row["declared_subtotal"]),
        declared_vat=Decimal(row["declared_vat"]),
        declared_total=Decimal(row["declared_total"]),
        computed_subtotal=Decimal(row["computed_subtotal"]),
        computed_vat=Decimal(row["computed_vat"]),
        computed_total=Decimal(row["computed_total"]),
        base_total_vnd=Decimal(row["base_total_vnd"]),
        line_items=list(row["line_items"]),
        discrepancies=list(row["discrepancies"]),
        match_status=str(row["match_status"]),
        status=str(row["status"]),
        version=int(row["version"]),
        idempotency_key=str(row["idempotency_key"]),
        request_hash=str(row["request_hash"]),
        created_by=str(row["created_by"]),
        approved_by=row["approved_by"],
        approved_at=row["approved_at"],
        rejection_reason=row["rejection_reason"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        invoice_template_code=row["invoice_template_code"],
        invoice_series=row["invoice_series"],
        legacy_invoice_no=row.get("legacy_invoice_no"),
    )


def _invoice_snapshot(record: InvoiceRecord) -> dict[str, Any]:
    return {
        "invoice_id": record.id,
        "invoice_no": record.invoice_no,
        "vendor_tax_code": record.vendor_tax_code,
        "invoice_template_code": record.invoice_template_code,
        "invoice_series": record.invoice_series,
        "po_number": record.po_number,
        "currency": record.currency,
        "computed_total": str(record.computed_total),
        "base_total_vnd": str(record.base_total_vnd),
        "match_status": record.match_status,
        "status": record.status,
        "version": record.version,
    }


def _load_modifiable_invoice(
    conn: psycopg.Connection[dict[str, Any]],
    invoice_id: int,
    expected_version: int,
    action_verb: str,
    *,
    enforce_sod_actor_id: str | None = None,
) -> InvoiceRecord:
    current_row = conn.execute(
        "SELECT * FROM invoices WHERE id = %s",
        (invoice_id,),
    ).fetchone()
    if current_row is None:
        raise NotFoundError(
            code="INVOICE_NOT_FOUND",
            message=f"Invoice {invoice_id} not found",
        )
    current = _row_to_invoice(current_row)

    if current.status not in APPROVABLE_STATUSES:
        raise ConflictError(
            code="INVALID_INVOICE_STATE",
            message=(
                f"Invoice {invoice_id} is in status {current.status} and cannot be {action_verb}"
            ),
        )
    if (
        enforce_sod_actor_id is not None
        and current.created_by.strip().lower() == enforce_sod_actor_id.strip().lower()
    ):
        raise ForbiddenActionError(
            code="SOD_VIOLATION",
            message="Segregation of Duties: creator cannot approve their own invoice",
        )
    if current.version != expected_version:
        raise ConflictError(
            code="INVOICE_VERSION_CONFLICT",
            message=(
                f"Version conflict: expected {expected_version}, current is {current.version}"
            ),
        )
    return current


def _append_approval_log(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    invoice_id: int,
    action: str,
    actor_id: str,
    actor_role: str,
    from_status: str | None,
    to_status: str,
    snapshot: dict[str, Any],
    request_id: str | None = None,
    note: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO approval_logs (
            invoice_id, action, actor_id, actor_role,
            from_status, to_status, request_id, note, snapshot_json
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            invoice_id,
            action,
            actor_id,
            actor_role,
            from_status,
            to_status,
            request_id,
            note,
            Jsonb(snapshot),
        ),
    )


# Same vendor + number, not REJECTED, and not provably a different document: for template
# and series each, the values are equal or one side is NULL. Exact identity matches are left
# to the unique index (409 DUPLICATE_INVOICE).
_POSSIBLE_DUPLICATES_SQL = """
        SELECT id FROM invoices
        WHERE vendor_tax_code = %(vendor)s
          AND (
              invoice_no = %(invoice_no)s
              OR (
                  ((invoice_template_code IS NOT NULL AND invoice_series IS NOT NULL)
                   OR (%(template)s::text IS NOT NULL AND %(series)s::text IS NOT NULL))
                  AND invoice_no ~ '^[0-9]+$'
                  AND %(invoice_no)s ~ '^[0-9]+$'
                  AND ltrim(invoice_no, '0') = ltrim(%(invoice_no)s, '0')
              )
          )
          AND status <> 'REJECTED'
          AND (invoice_template_code IS NULL OR %(template)s::text IS NULL
               OR invoice_template_code = %(template)s)
          AND (invoice_series IS NULL OR %(series)s::text IS NULL
               OR invoice_series = %(series)s)
          AND NOT (invoice_template_code IS NOT DISTINCT FROM %(template)s::text
                   AND invoice_series IS NOT DISTINCT FROM %(series)s::text)
        ORDER BY id
"""


def _find_possible_duplicate_ids(
    conn: psycopg.Connection[dict[str, Any]], identity: InvoiceIdentity
) -> list[int]:
    rows = conn.execute(
        _POSSIBLE_DUPLICATES_SQL,
        {
            "vendor": identity.vendor_tax_code,
            "invoice_no": identity.invoice_no,
            "template": identity.invoice_template_code,
            "series": identity.invoice_series,
        },
    ).fetchall()
    return [int(r["id"]) for r in rows]


_INSERT_INVOICE_SQL = """
        INSERT INTO invoices (
            invoice_no, vendor_tax_code, po_number, currency, exchange_rate,
            discount_amount, vat_rate, declared_subtotal, declared_vat, declared_total,
            computed_subtotal, computed_vat, computed_total, base_total_vnd,
            line_items, discrepancies, match_status, status,
            idempotency_key, request_hash, created_by,
            invoice_template_code, invoice_series
        ) VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s
        )
        ON CONFLICT (idempotency_key) DO NOTHING
        RETURNING *
"""


def _insert_invoice_with_audit(
    conn: psycopg.Connection[dict[str, Any]],
    data: CreateInvoiceData,
    *,
    actor_role: str,
    request_id: str | None,
) -> tuple[InvoiceRecord, bool]:
    """Inserts invoice + SUBMITTED audit log inside the caller's transaction.

    Returns `(record, created)`; `created=False` is a safe idempotent replay for a matching
    `(idempotency_key, request_hash)`. Raises `ConflictError` on idempotency payload mismatch
    or a duplicate VN e-invoice identity
    `(vendor_tax_code, invoice_template_code, invoice_series, invoice_no)`.
    """
    params = (
        data.invoice_no,
        data.vendor_tax_code,
        data.po_number,
        data.currency,
        data.exchange_rate,
        data.discount_amount,
        data.vat_rate,
        data.declared_subtotal,
        data.declared_vat,
        data.declared_total,
        data.computed_subtotal,
        data.computed_vat,
        data.computed_total,
        data.base_total_vnd,
        Jsonb(data.line_items),
        Jsonb(data.discrepancies),
        data.match_status,
        data.status,
        data.idempotency_key,
        data.request_hash,
        data.created_by,
        data.invoice_template_code,
        data.invoice_series,
    )
    try:
        inserted = conn.execute(_INSERT_INVOICE_SQL, params).fetchone()
    except psycopg.errors.UniqueViolation as err:
        raise ConflictError(
            code="DUPLICATE_INVOICE",
            message=(
                f"Invoice {data.invoice_no} (template {data.invoice_template_code or '-'}, "
                f"series {data.invoice_series or '-'}) for vendor {data.vendor_tax_code} "
                "already exists"
            ),
        ) from err
    except psycopg.errors.ForeignKeyViolation as err:
        raise NotFoundError(
            code="PO_NOT_FOUND",
            message=f"Purchase order {data.po_number} does not exist",
        ) from err
    if inserted is None:
        existing_row = conn.execute(
            "SELECT * FROM invoices WHERE idempotency_key = %s",
            (data.idempotency_key,),
        ).fetchone()
        if existing_row is None:
            raise ConflictError(
                code="IDEMPOTENCY_CONFLICT",
                message="Concurrent idempotency conflict; please retry",
            )
        existing = _row_to_invoice(existing_row)
        if existing.request_hash != data.request_hash:
            raise ConflictError(
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
                message="Idempotency-Key was already used with a different payload",
            )
        return existing, False

    record = _row_to_invoice(inserted)
    _append_approval_log(
        conn,
        invoice_id=record.id,
        action="SUBMITTED",
        actor_id=data.created_by,
        actor_role=actor_role,
        from_status=None,
        to_status=record.status,
        snapshot=_invoice_snapshot(record),
        request_id=request_id,
    )
    return record, True


class PostgresInvoiceRepository:
    """PostgreSQL implementation (psycopg v3) with strict atomic transactions."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get_po_with_grn_summary(self, po_number: str) -> PurchaseOrderSummary | None:
        with self._db.connection() as conn:
            return self._po_summary_on(conn, po_number)

    @staticmethod
    def _po_summary_on(
        conn: psycopg.Connection[dict[str, Any]], po_number: str
    ) -> PurchaseOrderSummary | None:
        """Aggregates PO + GRN + already-billed totals on the caller's connection."""
        sql = """
            WITH target_po AS (
                SELECT
                    po.id AS po_id,
                    po.po_number,
                    po.vendor_tax_code,
                    po.vendor_name,
                    po.cost_center,
                    po.currency,
                    po.ordered_subtotal,
                    po.ordered_qty,
                    po.status
                FROM purchase_orders po
                WHERE po.po_number = %s
            ),
            grn_agg AS (
                SELECT
                    COALESCE(SUM(grn.received_qty), 0) AS received_qty,
                    COALESCE(SUM(grn.received_amount), 0) AS received_amount
                FROM goods_receipts grn
                JOIN target_po po ON grn.po_id = po.po_id
            ),
            billed_amount_agg AS (
                SELECT
                    COALESCE(
                        SUM(GREATEST(inv.computed_subtotal - inv.discount_amount, 0)),
                        0
                    ) AS already_billed_amount
                FROM invoices inv
                JOIN target_po po ON inv.po_number = po.po_number
                WHERE inv.status <> 'REJECTED'
            ),
            billed_qty_agg AS (
                SELECT
                    COALESCE(SUM((elem->>'quantity')::numeric), 0) AS already_billed_qty
                FROM invoices inv
                JOIN target_po po ON inv.po_number = po.po_number
                CROSS JOIN LATERAL jsonb_array_elements(inv.line_items) AS elem
                WHERE inv.status <> 'REJECTED'
            )
            SELECT
                po.po_id,
                po.po_number,
                po.vendor_tax_code,
                po.vendor_name,
                po.cost_center,
                po.currency,
                po.ordered_subtotal,
                po.ordered_qty,
                po.status,
                grn.received_qty,
                grn.received_amount,
                ba.already_billed_amount,
                bq.already_billed_qty
            FROM target_po po
            CROSS JOIN grn_agg grn
            CROSS JOIN billed_amount_agg ba
            CROSS JOIN billed_qty_agg bq
        """
        row = conn.execute(sql, (po_number,)).fetchone()
        if row is None:
            return None
        return PurchaseOrderSummary(
            po_id=int(row["po_id"]),
            po_number=str(row["po_number"]),
            vendor_tax_code=str(row["vendor_tax_code"]),
            vendor_name=str(row["vendor_name"]),
            cost_center=str(row["cost_center"]),
            currency=str(row["currency"]),
            ordered_subtotal=Decimal(row["ordered_subtotal"]),
            ordered_qty=Decimal(row["ordered_qty"]),
            status=str(row["status"]),
            received_qty=Decimal(row["received_qty"]),
            received_amount=Decimal(row["received_amount"]),
            already_billed_amount=Decimal(row["already_billed_amount"]),
            already_billed_qty=Decimal(row["already_billed_qty"]),
        )

    def get_by_id(self, invoice_id: int) -> InvoiceRecord | None:
        with self._db.connection() as conn:
            row = conn.execute("SELECT * FROM invoices WHERE id = %s", (invoice_id,)).fetchone()
        return _row_to_invoice(row) if row is not None else None

    def get_by_idempotency_key(self, idempotency_key: str) -> InvoiceRecord | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM invoices WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
        return _row_to_invoice(row) if row is not None else None

    def list_invoices(
        self, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[InvoiceRecord]:
        with self._db.connection() as conn:
            if status:
                rows = conn.execute(
                    """
                    SELECT * FROM invoices
                    WHERE status = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (status, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM invoices
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (limit, offset),
                ).fetchall()
        return [_row_to_invoice(r) for r in rows]

    def create_invoice_with_audit(
        self,
        data: CreateInvoiceData,
        actor_role: str,
        request_id: str | None = None,
    ) -> tuple[InvoiceRecord, bool]:
        """Inserts a pre-decided invoice + SUBMITTED audit log atomically (no PO lock)."""
        with self._db.transaction() as conn:
            return _insert_invoice_with_audit(
                conn, data, actor_role=actor_role, request_id=request_id
            )

    def create_invoice_matched_atomic(
        self,
        po_number: str | None,
        identity: InvoiceIdentity,
        decide: Callable[[PurchaseOrderSummary | None, list[int]], CreateInvoiceData],
        actor_role: str,
        request_id: str | None = None,
    ) -> tuple[InvoiceRecord, bool]:
        """Runs 3-Way Matching and the insert in one transaction under a PO row lock.

        `FOR NO KEY UPDATE` serializes concurrent invoices billed against the same PO, so the
        second one cannot reuse a stale cumulative total and pass as MATCHED. Under READ
        COMMITTED the summary query runs after the lock is granted and therefore sees invoices
        committed while this transaction waited. The lock does not block FK checks
        (`FOR KEY SHARE`) from unrelated inserts such as goods receipts.

        It also passes `decide` the ids of possible duplicates (same vendor + number, VN
        identity missing on one side). Known gap: that lookup is not serialized, so two
        concurrent inserts of the same vendor + number, one with and one without
        template/series, against different POs (or no PO) can both miss each other. Rare and
        accepted; exact identity duplicates are still blocked by the unique index.
        """
        with self._db.transaction() as conn:
            po: PurchaseOrderSummary | None = None
            if po_number is not None:
                conn.execute(
                    "SELECT id FROM purchase_orders WHERE po_number = %s FOR NO KEY UPDATE",
                    (po_number,),
                )
                po = self._po_summary_on(conn, po_number)
            data = decide(po, _find_possible_duplicate_ids(conn, identity))
            return _insert_invoice_with_audit(
                conn, data, actor_role=actor_role, request_id=request_id
            )

    def approve_invoice_atomic(
        self,
        invoice_id: int,
        expected_version: int,
        actor_id: str,
        actor_role: str,
        request_id: str | None = None,
        note: str | None = None,
    ) -> InvoiceRecord:
        """Atomically verifies DB SoD + optimistic lock version, approves invoice,
        appends audit log, and enqueues ERP Outbox row in one transaction.
        """
        with self._db.transaction() as conn:
            current = _load_modifiable_invoice(
                conn,
                invoice_id=invoice_id,
                expected_version=expected_version,
                action_verb="approved",
                enforce_sod_actor_id=actor_id,
            )

            updated_row = conn.execute(
                """
                UPDATE invoices
                SET status = 'APPROVED',
                    approved_by = %s,
                    approved_at = NOW(),
                    version = version + 1,
                    updated_at = NOW()
                WHERE id = %s
                  AND version = %s
                  AND status IN ('AUTO_VALIDATED', 'NEEDS_FINANCE_REVIEW')
                RETURNING *
                """,
                (actor_id, invoice_id, expected_version),
            ).fetchone()
            if updated_row is None:
                raise ConflictError(
                    code="INVOICE_VERSION_CONFLICT",
                    message="Invoice was modified concurrently; please reload and retry",
                )

            updated = _row_to_invoice(updated_row)
            snapshot = _invoice_snapshot(updated)

            _append_approval_log(
                conn,
                invoice_id=updated.id,
                action="APPROVED",
                actor_id=actor_id,
                actor_role=actor_role,
                from_status=current.status,
                to_status="APPROVED",
                snapshot=snapshot,
                request_id=request_id,
                note=note,
            )

            outbox_payload = {
                **snapshot,
                "approved_by": updated.approved_by,
                "approved_at": updated.approved_at.isoformat() if updated.approved_at else None,
            }
            conn.execute(
                """
                INSERT INTO erp_outbox (
                    aggregate_type, aggregate_id, event_type, idempotency_key, payload
                ) VALUES ('INVOICE', %s, 'INVOICE_APPROVED_FOR_ERP', %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (
                    updated.id,
                    f"erp-post-invoice-{updated.id}",
                    Jsonb(outbox_payload),
                ),
            )
            return updated

    def reject_invoice_atomic(
        self,
        invoice_id: int,
        expected_version: int,
        actor_id: str,
        actor_role: str,
        reason: str,
        request_id: str | None = None,
    ) -> InvoiceRecord:
        # SoD deliberately applies to approval only (PRD: a CHECKER approves only invoices created
        # by someone else). Rejecting moves money nowhere: the invoice leaves the payable queue
        # and stops consuming PO budget, so its creator may withdraw it.
        with self._db.transaction() as conn:
            current = _load_modifiable_invoice(
                conn,
                invoice_id=invoice_id,
                expected_version=expected_version,
                action_verb="rejected",
            )

            updated_row = conn.execute(
                """
                UPDATE invoices
                SET status = 'REJECTED',
                    rejection_reason = %s,
                    version = version + 1,
                    updated_at = NOW()
                WHERE id = %s
                  AND version = %s
                  AND status IN ('AUTO_VALIDATED', 'NEEDS_FINANCE_REVIEW')
                RETURNING *
                """,
                (reason, invoice_id, expected_version),
            ).fetchone()
            if updated_row is None:
                raise ConflictError(
                    code="INVOICE_VERSION_CONFLICT",
                    message="Invoice was modified concurrently; please reload and retry",
                )

            updated = _row_to_invoice(updated_row)
            _append_approval_log(
                conn,
                invoice_id=updated.id,
                action="REJECTED",
                actor_id=actor_id,
                actor_role=actor_role,
                from_status=current.status,
                to_status="REJECTED",
                snapshot=_invoice_snapshot(updated),
                request_id=request_id,
                note=reason,
            )
            return updated

    def list_approval_logs(self, invoice_id: int) -> list[ApprovalLogRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM approval_logs
                WHERE invoice_id = %s
                ORDER BY id DESC
                """,
                (invoice_id,),
            ).fetchall()
        return [
            ApprovalLogRecord(
                id=int(r["id"]),
                invoice_id=int(r["invoice_id"]),
                action=str(r["action"]),
                actor_id=str(r["actor_id"]),
                actor_role=str(r["actor_role"]),
                from_status=r["from_status"],
                to_status=str(r["to_status"]),
                request_id=r["request_id"],
                note=r["note"],
                snapshot_json=dict(r["snapshot_json"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def list_outbox(self, limit: int = 50) -> list[ErpOutboxRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM erp_outbox
                ORDER BY id DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [
            ErpOutboxRecord(
                id=int(r["id"]),
                aggregate_type=str(r["aggregate_type"]),
                aggregate_id=int(r["aggregate_id"]),
                event_type=str(r["event_type"]),
                idempotency_key=str(r["idempotency_key"]),
                payload=dict(r["payload"]),
                status=str(r["status"]),
                attempts=int(r["attempts"]),
                last_error=r["last_error"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
