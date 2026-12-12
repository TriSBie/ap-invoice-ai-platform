import type { SerializedError } from "@reduxjs/toolkit";
import type { FetchBaseQueryError } from "@reduxjs/toolkit/query";
import { useState, type SubmitEvent } from "react";
import { Link } from "react-router";
import { formatDateTime } from "@/shared/lib/format";
import { ApiErrorAlert } from "@/shared/ui/ApiErrorAlert";
import { StatusBadge } from "@/shared/ui/StatusBadge";
import {
  useListExtractionsQuery,
  useUploadInvoiceDocumentMutation,
  type Extraction,
} from "./extractionApi";
import { ExtractionResult } from "./ExtractionResult";

// Hint for the file picker only; the backend re-checks size, MIME type and magic bytes.
const ACCEPTED_FILES = ".pdf,.png,.jpg,.jpeg,.txt";

export function ExtractionPage() {
  const recent = useListExtractionsQuery();
  const [upload, { isLoading: isUploading }] = useUploadInvoiceDocumentMutation();
  const [result, setResult] = useState<Extraction | null>(null);
  const [uploadError, setUploadError] = useState<FetchBaseQueryError | SerializedError | null>(
    null,
  );

  async function handleSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fileInput = form.elements.namedItem("file");
    const autoSubmitInput = form.elements.namedItem("autoSubmit");
    const file = fileInput instanceof HTMLInputElement ? fileInput.files?.[0] : undefined;
    if (!file) return;
    const autoSubmit = autoSubmitInput instanceof HTMLInputElement && autoSubmitInput.checked;

    setUploadError(null);
    try {
      setResult(await upload({ file, autoSubmit }).unwrap());
      form.reset();
    } catch (error) {
      setUploadError(error as FetchBaseQueryError | SerializedError);
    }
  }

  return (
    <section className="stack" aria-labelledby="extraction-title">
      <h1 id="extraction-title">Trích xuất hóa đơn bằng AI/OCR</h1>

      <form className="card" onSubmit={(event) => void handleSubmit(event)}>
        <label>
          Tệp hóa đơn (PDF, PNG, JPEG, TXT)
          <input name="file" type="file" accept={ACCEPTED_FILES} required />
        </label>
        <label className="cluster">
          <input name="autoSubmit" type="checkbox" defaultChecked />
          Tự động ghi vào sổ AP nếu AI đủ tin cậy
        </label>
        <div className="cluster">
          <button type="submit" data-variant="primary" disabled={isUploading}>
            {isUploading ? "Đang trích xuất…" : "Tải lên và trích xuất"}
          </button>
        </div>
      </form>

      {uploadError && <ApiErrorAlert error={uploadError} />}
      {result && <ExtractionResult extraction={result} />}

      <h2>Lượt trích xuất gần đây</h2>
      {recent.error && <ApiErrorAlert error={recent.error} />}
      {recent.data && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Tệp</th>
                <th>Trạng thái</th>
                <th className="num">Tin cậy</th>
                <th>Provider</th>
                <th>Hóa đơn</th>
                <th>Người tải</th>
                <th>Thời điểm</th>
              </tr>
            </thead>
            <tbody>
              {recent.data.length === 0 && (
                <tr>
                  <td colSpan={8} className="muted">
                    Chưa có lượt trích xuất nào.
                  </td>
                </tr>
              )}
              {recent.data.map((item) => (
                <tr key={item.id}>
                  <td className="mono">{item.id}</td>
                  <td>{item.filename}</td>
                  <td>
                    <StatusBadge status={item.status} />
                  </td>
                  <td className="num">{item.confidence}</td>
                  <td className="mono">{item.provider}</td>
                  <td>
                    {item.linked_invoice_id === null ? (
                      "—"
                    ) : (
                      <Link to={`/invoices/${String(item.linked_invoice_id)}`}>
                        #{item.linked_invoice_id}
                      </Link>
                    )}
                  </td>
                  <td className="mono">{item.created_by}</td>
                  <td>{formatDateTime(item.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
