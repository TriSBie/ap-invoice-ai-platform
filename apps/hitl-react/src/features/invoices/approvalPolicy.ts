import type { ActorRole, Session } from "@/shared/session";
import type { Invoice } from "./invoicesApi";

const APPROVER_ROLES: readonly ActorRole[] = ["CHECKER", "ADMIN"];
const PENDING_STATUSES: readonly string[] = ["AUTO_VALIDATED", "NEEDS_FINANCE_REVIEW"];

export type ApprovalAvailability =
  { kind: "hidden" } | { kind: "blocked"; reason: string } | { kind: "allowed" };

/**
 * Mirrors the backend rules so the UI does not offer actions that will be refused:
 * only CHECKER/ADMIN decide, only pending invoices, and never on one's own invoice (SoD).
 * The backend still enforces all three (service.py + chk_invoices_sod).
 */
export function getApprovalAvailability(
  invoice: Pick<Invoice, "status" | "created_by">,
  actor: Session,
): ApprovalAvailability {
  if (!APPROVER_ROLES.includes(actor.role) || !PENDING_STATUSES.includes(invoice.status)) {
    return { kind: "hidden" };
  }
  if (invoice.created_by === actor.actorId) {
    return {
      kind: "blocked",
      reason: "Tách quyền (SoD): người tạo hóa đơn không được tự duyệt hoặc từ chối.",
    };
  }
  return { kind: "allowed" };
}
