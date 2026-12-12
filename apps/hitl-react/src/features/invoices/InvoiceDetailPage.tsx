import { useState } from "react";
import { Link, useParams } from "react-router";
import { formatDateTime, formatMoney } from "@/shared/lib/format";
import { Alert } from "@/shared/ui/Alert";
import { ApiErrorAlert } from "@/shared/ui/ApiErrorAlert";
import { StatusBadge } from "@/shared/ui/StatusBadge";
import { ApprovalPanel } from "./ApprovalPanel";
import { useGetInvoiceQuery, type ApprovalLog, type Invoice } from "./invoicesApi";

/** line_items is free-form JSON from the ledger; render only primitive values. */
function cell(value: unknown): string {
  return typeof value === "string" || typeof value === "number" ? String(value) : "—";
}

export function InvoiceDetailPage() {
  const invoiceId = Number(useParams().invoiceId);
  const isValidId = Number.isInteger(invoiceId) && invoiceId > 0;
  const { data, error, isLoading, refetch } = useGetInvoiceQuery(invoiceId, { skip: !isValidId });
  const [decisionMessage, setDecisionMessage] = useState<string | null>(null);

  if (!isValidId) return <Alert tone="warning" title="Mã hóa đơn không hợp lệ" />;
  if (isLoading) return <p className="muted">Đang tải hóa đơn…</p>;
  if (error) {
    return (
      <ApiErrorAlert
        error={error}
        action={
          <button type="button" onClick={() => void refetch()}>
            Thử lại
          </button>
        }
      />
    );
  }
  if (!data) return null;

  const { invoice, approval_logs: approvalLogs } = data;
  return (
    <article className="stack" aria-labelledby="invoice-title">
      <Link to="/invoices">← Sổ hóa đơn</Link>
      <div className="cluster">
        <h1 id="invoice-title">Hóa đơn {invoice.invoice_no}</h1>
        <StatusBadge status={invoice.status} />
        <StatusBadge status={invoice.match_status} />
        <span className="muted mono">v{invoice.version}</span>
      </div>

      {decisionMessage && <Alert tone="success" title={decisionMessage} />}
      {invoice.discrepancies.length > 0 && (
        <Alert tone="warning" title="Sai lệch cần kế toán soát xét">
          <ul>
            {invoice.discrepancies.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </Alert>
      )}

      <InvoiceAmounts invoice={invoice} />
      <ApprovalPanel
        invoice={invoice}
        onDecided={setDecisionMessage}
        onReload={() => void refetch()}
      />

      <section className="stack" aria-labelledby="lines-title">
        <h2 id="lines-title">Dòng hàng</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Mô tả</th>
                <th className="num">Số lượng</th>
                <th className="num">Đơn giá</th>
              </tr>
            </thead>
            <tbody>
              {invoice.line_items.map((item, index) => (
                // Line items have no id; their position is stable for a given invoice version.
                <tr key={index}>
                  <td>{cell(item.description)}</td>
                  <td className="num">{cell(item.quantity)}</td>
                  <td className="num">{cell(item.unit_price)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <ApprovalTrail logs={approvalLogs} />
    </article>
  );
}

function InvoiceAmounts({ invoice }: { invoice: Invoice }) {
  const money = (amount: string) => formatMoney(amount, invoice.currency);
  return (
    <section className="card" aria-labelledby="amounts-title">
      <h2 id="amounts-title">Số tiền (khai báo / hệ thống tính lại)</h2>
      <dl>
        <dt>Nhà cung cấp (MST)</dt>
        <dd className="mono">{invoice.vendor_tax_code}</dd>
        <dt>Mẫu số / Ký hiệu</dt>
        <dd className="mono">
          {invoice.invoice_template_code ?? "—"} / {invoice.invoice_series ?? "—"}
        </dd>
        <dt>PO</dt>
        <dd className="mono">{invoice.po_number ?? "Không gắn PO"}</dd>
        <dt>Tạm tính</dt>
        <dd>
          {money(invoice.declared_subtotal)} / {money(invoice.computed_subtotal)}
        </dd>
        <dt>Chiết khấu</dt>
        <dd>{money(invoice.discount_amount)}</dd>
        <dt>VAT ({invoice.vat_rate})</dt>
        <dd>
          {money(invoice.declared_vat)} / {money(invoice.computed_vat)}
        </dd>
        <dt>Tổng cộng</dt>
        <dd>
          {money(invoice.declared_total)} / {money(invoice.computed_total)}
        </dd>
        <dt>Tỷ giá → VND</dt>
        <dd>{invoice.exchange_rate}</dd>
        <dt>Quy đổi VND</dt>
        <dd>{formatMoney(invoice.base_total_vnd, "VND")}</dd>
        <dt>Người tạo</dt>
        <dd className="mono">{invoice.created_by}</dd>
      </dl>
    </section>
  );
}

function ApprovalTrail({ logs }: { logs: ApprovalLog[] }) {
  return (
    <section className="stack" aria-labelledby="trail-title">
      <h2 id="trail-title">Nhật ký phê duyệt (bất biến)</h2>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Thời điểm</th>
              <th>Hành động</th>
              <th>Người thực hiện</th>
              <th>Trạng thái</th>
              <th>Ghi chú</th>
              <th>Request ID</th>
            </tr>
          </thead>
          <tbody>
            {logs.map((log) => (
              <tr key={log.id}>
                <td>{formatDateTime(log.created_at)}</td>
                <td>{log.action}</td>
                <td className="mono">
                  {log.actor_id} · {log.actor_role}
                </td>
                <td className="mono">
                  {log.from_status ?? "∅"} → {log.to_status}
                </td>
                <td>{log.note ?? "—"}</td>
                <td className="mono">{log.request_id ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
