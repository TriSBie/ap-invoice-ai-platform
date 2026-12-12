import { Link, useSearchParams } from "react-router";
import { invoiceLedgerStatusValues } from "@/shared/api/schema.gen";
import { formatDateTime, formatMoney } from "@/shared/lib/format";
import { ApiErrorAlert } from "@/shared/ui/ApiErrorAlert";
import { StatusBadge } from "@/shared/ui/StatusBadge";
import { useListInvoicesQuery, type InvoiceLedgerStatus } from "./invoicesApi";

const PAGE_SIZE = 50;

function parseStatus(value: string | null): InvoiceLedgerStatus | undefined {
  return invoiceLedgerStatusValues.find((status) => status === value);
}

function parsePage(value: string | null): number {
  const page = Number(value);
  return Number.isInteger(page) && page > 0 ? page : 1;
}

/** Filters live in the URL, so a filtered queue can be bookmarked and shared. */
export function InvoiceListPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const status = parseStatus(searchParams.get("status"));
  const page = parsePage(searchParams.get("page"));
  const { data, error, isLoading, isFetching, refetch } = useListInvoicesQuery({
    status,
    limit: PAGE_SIZE,
    offset: (page - 1) * PAGE_SIZE,
  });

  function updateQuery(next: { status?: string; page?: number }) {
    setSearchParams((current) => {
      const params = new URLSearchParams(current);
      if (next.status !== undefined) {
        if (next.status) params.set("status", next.status);
        else params.delete("status");
        params.delete("page");
      }
      if (next.page !== undefined) {
        if (next.page > 1) params.set("page", String(next.page));
        else params.delete("page");
      }
      return params;
    });
  }

  const invoices = data ?? [];

  return (
    <section className="stack" aria-labelledby="invoices-title">
      <div className="cluster">
        <h1 id="invoices-title">Sổ hóa đơn AP</h1>
        {isFetching && <span className="muted">Đang tải…</span>}
      </div>

      <div className="cluster">
        <label>
          Trạng thái
          <select
            value={status ?? ""}
            onChange={(event) => {
              updateQuery({ status: event.target.value });
            }}
          >
            <option value="">Tất cả</option>
            {invoiceLedgerStatusValues.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && (
        <ApiErrorAlert
          error={error}
          action={
            <button type="button" onClick={() => void refetch()}>
              Thử lại
            </button>
          }
        />
      )}

      {!isLoading && !error && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Số hóa đơn</th>
                <th>MST nhà cung cấp</th>
                <th>PO</th>
                <th className="num">Tổng khai báo</th>
                <th>Đối chiếu</th>
                <th>Trạng thái</th>
                <th>Người tạo</th>
                <th>Tạo lúc</th>
              </tr>
            </thead>
            <tbody>
              {invoices.length === 0 && (
                <tr>
                  <td colSpan={8} className="muted">
                    Không có hóa đơn nào khớp bộ lọc.
                  </td>
                </tr>
              )}
              {invoices.map((invoice) => (
                <tr key={invoice.id}>
                  <td>
                    <Link to={`/invoices/${String(invoice.id)}`}>{invoice.invoice_no}</Link>
                  </td>
                  <td className="mono">{invoice.vendor_tax_code}</td>
                  <td className="mono">{invoice.po_number ?? "—"}</td>
                  <td className="num">{formatMoney(invoice.declared_total, invoice.currency)}</td>
                  <td>
                    <StatusBadge status={invoice.match_status} />
                  </td>
                  <td>
                    <StatusBadge status={invoice.status} />
                  </td>
                  <td className="mono">{invoice.created_by}</td>
                  <td>{formatDateTime(invoice.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <nav className="cluster" aria-label="Phân trang">
        <button
          type="button"
          disabled={page === 1}
          onClick={() => {
            updateQuery({ page: page - 1 });
          }}
        >
          Trang trước
        </button>
        <span className="muted">Trang {page}</span>
        <button
          type="button"
          disabled={invoices.length < PAGE_SIZE}
          onClick={() => {
            updateQuery({ page: page + 1 });
          }}
        >
          Trang sau
        </button>
      </nav>
    </section>
  );
}
