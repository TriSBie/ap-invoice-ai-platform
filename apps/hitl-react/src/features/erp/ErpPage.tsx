import type { SerializedError } from "@reduxjs/toolkit";
import type { FetchBaseQueryError } from "@reduxjs/toolkit/query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { outboxStatusValues } from "@/shared/api/schema.gen";
import { formatDateTime } from "@/shared/lib/format";
import { Alert } from "@/shared/ui/Alert";
import { ApiErrorAlert } from "@/shared/ui/ApiErrorAlert";
import { StatusBadge } from "@/shared/ui/StatusBadge";
import { useActor } from "@/features/session";
import { ERP_OPERATOR_ROLES } from "./erpRoles";
import {
  useDispatchOutboxMutation,
  useListOutboxQuery,
  useRetryOutboxItemMutation,
  type DispatchBatchResult,
} from "./erpApi";
import { ReconciliationCard } from "./ReconciliationCard";

type ActionError = FetchBaseQueryError | SerializedError;

export function ErpPage() {
  const { role } = useActor();
  const canOperate = ERP_OPERATOR_ROLES.includes(role);
  const [searchParams, setSearchParams] = useSearchParams();
  const status = outboxStatusValues.find((value) => value === searchParams.get("status"));
  const outbox = useListOutboxQuery(status);
  const [dispatchBatch, dispatchState] = useDispatchOutboxMutation();
  const [retryItem, retryState] = useRetryOutboxItemMutation();
  const [lastDispatch, setLastDispatch] = useState<DispatchBatchResult | null>(null);
  const [actionError, setActionError] = useState<ActionError | null>(null);

  /** Runs an ERP mutation and shows its failure in one place; results update via cache tags. */
  async function run(action: () => Promise<void>) {
    setActionError(null);
    try {
      await action();
    } catch (error) {
      setActionError(error as ActionError);
    }
  }

  return (
    <section className="stack" aria-labelledby="erp-title">
      <h1 id="erp-title">Đồng bộ ERP (Transactional Outbox)</h1>
      <ReconciliationCard />

      <div className="cluster">
        <label>
          Trạng thái outbox
          <select
            value={status ?? ""}
            onChange={(event) => {
              setSearchParams(event.target.value ? { status: event.target.value } : {});
            }}
          >
            <option value="">Tất cả</option>
            {outboxStatusValues.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
        {canOperate && (
          <button
            type="button"
            data-variant="primary"
            disabled={dispatchState.isLoading}
            onClick={() =>
              void run(async () => {
                setLastDispatch(await dispatchBatch().unwrap());
              })
            }
          >
            Gửi lô PENDING sang ERP
          </button>
        )}
      </div>

      {actionError && <ApiErrorAlert error={actionError} />}
      {lastDispatch && (
        <Alert
          tone={lastDispatch.failed > 0 ? "warning" : "success"}
          title={`Đã xử lý ${String(lastDispatch.claimed)} bút toán: ${String(lastDispatch.sent)} gửi thành công, ${String(lastDispatch.failed)} lỗi.`}
        />
      )}
      {outbox.error && <ApiErrorAlert error={outbox.error} />}

      {outbox.data && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Hóa đơn</th>
                <th>Sự kiện</th>
                <th>Trạng thái</th>
                <th className="num">Lần thử</th>
                <th>Mã ERP / lỗi gần nhất</th>
                <th>Thử lại lúc</th>
                {canOperate && <th aria-label="Thao tác" />}
              </tr>
            </thead>
            <tbody>
              {outbox.data.length === 0 && (
                <tr>
                  <td colSpan={canOperate ? 8 : 7} className="muted">
                    Hàng đợi trống.
                  </td>
                </tr>
              )}
              {outbox.data.map((item) => (
                <tr key={item.id}>
                  <td className="mono">{item.id}</td>
                  <td>
                    <Link to={`/invoices/${String(item.aggregate_id)}`}>#{item.aggregate_id}</Link>
                  </td>
                  <td className="mono">{item.event_type}</td>
                  <td>
                    <StatusBadge status={item.status} />
                  </td>
                  <td className="num">{item.attempts}</td>
                  <td className="mono">{item.external_erp_ref ?? item.last_error ?? "—"}</td>
                  <td>{item.sent_at ? "—" : formatDateTime(item.next_retry_at)}</td>
                  {canOperate && (
                    <td>
                      {item.status === "FAILED" && (
                        <button
                          type="button"
                          disabled={retryState.isLoading}
                          onClick={() =>
                            void run(async () => {
                              await retryItem(item.id).unwrap();
                            })
                          }
                        >
                          Thử lại
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
