import { Link } from "react-router";
import { Alert } from "@/shared/ui/Alert";
import { ApiErrorAlert } from "@/shared/ui/ApiErrorAlert";
import { useGetReconciliationQuery } from "./erpApi";

/** Finance AP ledger vs ERP outbox: approved invoices without an outbox row are "orphans". */
export function ReconciliationCard() {
  const { data, error } = useGetReconciliationQuery();
  if (error) return <ApiErrorAlert error={error} />;
  if (!data) return <p className="muted">Đang đối soát…</p>;

  return (
    <section className="card" aria-labelledby="reconciliation-title">
      <h2 id="reconciliation-title">Đối soát sổ AP ↔ ERP</h2>
      {data.in_sync ? (
        <Alert tone="success" title="Sổ AP và hàng đợi ERP khớp nhau" />
      ) : (
        <Alert tone="danger" title="Phát hiện lệch giữa sổ AP và ERP">
          {data.orphaned_approved_invoice_ids.length > 0 && (
            <span>
              Hóa đơn đã duyệt nhưng thiếu bút toán ERP:{" "}
              {data.orphaned_approved_invoice_ids.map((id) => (
                <Link key={id} to={`/invoices/${String(id)}`} className="mono">
                  #{id}{" "}
                </Link>
              ))}
            </span>
          )}
        </Alert>
      )}
      <dl>
        <dt>Đã duyệt / đã ghi ERP</dt>
        <dd>
          {data.approved_invoices} / {data.posted_invoices}
        </dd>
        <dt>Outbox PENDING · PROCESSING</dt>
        <dd>
          {data.outbox_pending} · {data.outbox_processing}
        </dd>
        <dt>Outbox SENT · FAILED</dt>
        <dd>
          {data.outbox_sent} · {data.outbox_failed}
        </dd>
      </dl>
    </section>
  );
}
