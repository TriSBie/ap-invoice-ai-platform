import styles from "./StatusBadge.module.css";

type Tone = "neutral" | "info" | "success" | "warning" | "danger";

// Display-only mapping for every workflow status the backend returns (invoice ledger, match,
// AI extraction, ERP outbox). Unknown values fall back to neutral instead of failing.
const TONE_BY_STATUS: Partial<Record<string, Tone>> = {
  AUTO_VALIDATED: "info",
  NEEDS_FINANCE_REVIEW: "warning",
  APPROVED: "success",
  REJECTED: "danger",
  POSTED_TO_ERP: "success",
  MATCHED: "success",
  MISMATCH: "danger",
  NO_PO: "warning",
  EXTRACTED: "info",
  SUBMITTED: "success",
  MANUAL_ENTRY: "warning",
  PENDING: "neutral",
  PROCESSING: "info",
  SENT: "success",
  FAILED: "danger",
};

export function StatusBadge({ status }: { status: string }) {
  const tone = TONE_BY_STATUS[status] ?? "neutral";
  return <span className={[styles.badge, styles[tone]].join(" ")}>{status}</span>;
}
