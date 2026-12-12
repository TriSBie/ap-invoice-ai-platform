import type { SerializedError } from "@reduxjs/toolkit";
import type { FetchBaseQueryError } from "@reduxjs/toolkit/query";
import { useState } from "react";
import { toApiError } from "@/shared/api/apiError";
import { Alert } from "@/shared/ui/Alert";
import { ApiErrorAlert } from "@/shared/ui/ApiErrorAlert";
import { useActor } from "@/features/session";
import { getApprovalAvailability } from "./approvalPolicy";
import { useApproveInvoiceMutation, useRejectInvoiceMutation, type Invoice } from "./invoicesApi";

const MIN_REJECT_REASON = 3;

interface ApprovalPanelProps {
  invoice: Invoice;
  onDecided: (message: string) => void;
  onReload: () => void;
}

type Feedback =
  | { kind: "invalid"; message: string }
  | { kind: "failed"; error: FetchBaseQueryError | SerializedError };

export function ApprovalPanel({ invoice, onDecided, onReload }: ApprovalPanelProps) {
  const actor = useActor();
  const [approve, approveState] = useApproveInvoiceMutation();
  const [reject, rejectState] = useRejectInvoiceMutation();
  const [comment, setComment] = useState("");
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const availability = getApprovalAvailability(invoice, actor);
  if (availability.kind === "hidden") return null;

  const isBusy = approveState.isLoading || rejectState.isLoading;
  const isConflict = feedback?.kind === "failed" && toApiError(feedback.error).status === 409;

  async function decide(decision: "approve" | "reject") {
    const text = comment.trim();
    if (decision === "reject" && text.length < MIN_REJECT_REASON) {
      setFeedback({ kind: "invalid", message: "Nhập lý do từ chối (tối thiểu 3 ký tự)." });
      return;
    }
    setFeedback(null);
    // expected_version = the version the user is looking at. If someone changed the invoice
    // meanwhile, the backend answers 409 instead of overwriting their decision.
    const base = { id: invoice.id, expected_version: invoice.version };
    try {
      if (decision === "approve") {
        await approve({ ...base, note: text || null }).unwrap();
        onDecided(`Đã duyệt hóa đơn ${invoice.invoice_no}; bút toán đã vào hàng đợi ERP.`);
      } else {
        await reject({ ...base, reason: text }).unwrap();
        onDecided(`Đã từ chối hóa đơn ${invoice.invoice_no}.`);
      }
      setComment("");
    } catch (error) {
      setFeedback({ kind: "failed", error: error as FetchBaseQueryError | SerializedError });
    }
  }

  return (
    <section className="card" aria-labelledby="approval-title">
      <h2 id="approval-title">Quyết định duyệt</h2>
      {availability.kind === "blocked" && <Alert tone="warning" title={availability.reason} />}
      {feedback?.kind === "invalid" && <Alert tone="warning" title={feedback.message} />}
      {feedback?.kind === "failed" && (
        <ApiErrorAlert
          error={feedback.error}
          action={
            isConflict && (
              <button
                type="button"
                onClick={() => {
                  setFeedback(null);
                  onReload();
                }}
              >
                Tải bản mới nhất
              </button>
            )
          }
        />
      )}
      <label>
        Ghi chú khi duyệt / lý do khi từ chối
        <textarea
          rows={3}
          maxLength={500}
          value={comment}
          disabled={availability.kind === "blocked"}
          onChange={(event) => {
            setComment(event.target.value);
          }}
        />
      </label>
      <div className="cluster">
        <button
          type="button"
          data-variant="primary"
          disabled={availability.kind === "blocked" || isBusy}
          onClick={() => void decide("approve")}
        >
          Duyệt
        </button>
        <button
          type="button"
          data-variant="danger"
          disabled={availability.kind === "blocked" || isBusy}
          onClick={() => void decide("reject")}
        >
          Từ chối
        </button>
        <span className="muted mono">expected_version={invoice.version}</span>
      </div>
    </section>
  );
}
