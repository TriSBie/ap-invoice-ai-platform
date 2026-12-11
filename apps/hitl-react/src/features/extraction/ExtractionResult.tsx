import { Link } from "react-router";
import { Alert } from "@/shared/ui/Alert";
import { StatusBadge } from "@/shared/ui/StatusBadge";
import type { Extraction } from "./extractionApi";

/** Outcome of one upload: what the AI read, why it fell back, and where the invoice went. */
export function ExtractionResult({ extraction }: { extraction: Extraction }) {
  const invoiceId = extraction.linked_invoice_id;
  return (
    <section className="card" aria-labelledby="extraction-result-title">
      <div className="cluster">
        <h2 id="extraction-result-title">Kết quả: {extraction.filename}</h2>
        <StatusBadge status={extraction.status} />
        {extraction.deduplicated && (
          <span className="muted">(trùng SHA-256, dùng lại kết quả cũ)</span>
        )}
      </div>
      {extraction.status === "MANUAL_ENTRY" && (
        <Alert tone="warning" title="AI không đủ tin cậy: cần nhập tay">
          {extraction.validation_errors.length > 0 && (
            <ul>
              {extraction.validation_errors.map((message) => (
                <li key={message}>{message}</li>
              ))}
            </ul>
          )}
        </Alert>
      )}
      <dl>
        <dt>Độ tin cậy</dt>
        <dd>{extraction.confidence}</dd>
        <dt>Provider / model</dt>
        <dd className="mono">
          {extraction.provider} / {extraction.model_name}
        </dd>
        <dt>Token vào / ra</dt>
        <dd>
          {extraction.input_tokens} / {extraction.output_tokens}
        </dd>
        <dt>Chi phí ước tính</dt>
        <dd>{extraction.estimated_cost_usd} USD</dd>
        <dt>Độ trễ</dt>
        <dd>{extraction.latency_ms} ms</dd>
        <dt>Hóa đơn trong sổ</dt>
        <dd>
          {invoiceId === null ? (
            "Chưa tạo"
          ) : (
            <>
              <Link to={`/invoices/${String(invoiceId)}`}>#{invoiceId}</Link>{" "}
              {extraction.linked_invoice_status && (
                <StatusBadge status={extraction.linked_invoice_status} />
              )}
            </>
          )}
        </dd>
      </dl>
    </section>
  );
}
