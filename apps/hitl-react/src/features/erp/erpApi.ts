import { baseApi } from "@/shared/api/baseApi";
import type { components } from "@/shared/api/schema.gen";

type Schemas = components["schemas"];
export type OutboxItem = Schemas["OutboxItemDTO"];
export type OutboxStatus = Schemas["OutboxStatus"];
export type DispatchBatchResult = Schemas["DispatchBatchResultDTO"];

const OUTBOX_PAGE_SIZE = 50;
const DISPATCH_BATCH_SIZE = 20;

export const erpApi = baseApi.injectEndpoints({
  endpoints: (build) => ({
    getReconciliation: build.query<Schemas["ReconciliationReportDTO"], void>({
      query: () => "/erp-integration/reconciliation",
      providesTags: ["Reconciliation"],
    }),
    listOutbox: build.query<OutboxItem[], OutboxStatus | undefined>({
      query: (status) => ({
        url: "/erp-integration/outbox",
        params: { status, limit: OUTBOX_PAGE_SIZE },
      }),
      providesTags: ["Outbox"],
    }),
    // Posting changes invoices to POSTED_TO_ERP, so every cached invoice view is stale.
    dispatchOutbox: build.mutation<DispatchBatchResult, void>({
      query: () => ({
        url: "/erp-integration/outbox/dispatch",
        method: "POST",
        body: { limit: DISPATCH_BATCH_SIZE } satisfies Schemas["OutboxDispatchRequest"],
      }),
      invalidatesTags: ["Outbox", "Reconciliation", "Invoice"],
    }),
    retryOutboxItem: build.mutation<Schemas["OutboxRetryResponse"], number>({
      query: (outboxId) => ({
        url: `/erp-integration/outbox/${String(outboxId)}/retry`,
        method: "POST",
      }),
      invalidatesTags: ["Outbox", "Reconciliation"],
    }),
  }),
});

export const {
  useGetReconciliationQuery,
  useListOutboxQuery,
  useDispatchOutboxMutation,
  useRetryOutboxItemMutation,
} = erpApi;
