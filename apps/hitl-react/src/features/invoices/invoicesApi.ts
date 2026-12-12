import { baseApi } from "@/shared/api/baseApi";
import type { components } from "@/shared/api/schema.gen";

type Schemas = components["schemas"];
export type Invoice = Schemas["InvoiceDTO"];
export type ApprovalLog = Schemas["ApprovalLogDTO"];
export type InvoiceLedgerStatus = Schemas["InvoiceLedgerStatus"];

export interface InvoiceListArgs {
  status?: InvoiceLedgerStatus;
  limit: number;
  offset: number;
}

const LIST_TAG = { type: "Invoice", id: "LIST" } as const;

export const invoicesApi = baseApi.injectEndpoints({
  endpoints: (build) => ({
    listInvoices: build.query<Invoice[], InvoiceListArgs>({
      query: (params) => ({ url: "/finance-ap/invoices", params }),
      providesTags: (result = []) => [
        LIST_TAG,
        ...result.map(({ id }) => ({ type: "Invoice" as const, id })),
      ],
    }),
    getInvoice: build.query<Schemas["InvoiceDetailResponse"], number>({
      query: (id) => `/finance-ap/invoices/${String(id)}`,
      providesTags: (_result, _error, id) => [{ type: "Invoice", id }],
    }),
    // Cache is invalidated only on success: after a 409 the user must look at the newer
    // version before deciding again, instead of silently retrying against it.
    approveInvoice: build.mutation<Invoice, { id: number } & Schemas["InvoiceApproveRequest"]>({
      query: ({ id, ...body }) => ({
        url: `/finance-ap/invoices/${String(id)}/approve`,
        method: "POST",
        body,
      }),
      invalidatesTags: (result, _error, { id }) =>
        result ? [{ type: "Invoice", id }, LIST_TAG, "Outbox", "Reconciliation"] : [],
    }),
    rejectInvoice: build.mutation<Invoice, { id: number } & Schemas["InvoiceRejectRequest"]>({
      query: ({ id, ...body }) => ({
        url: `/finance-ap/invoices/${String(id)}/reject`,
        method: "POST",
        body,
      }),
      invalidatesTags: (result, _error, { id }) =>
        result ? [{ type: "Invoice", id }, LIST_TAG] : [],
    }),
  }),
});

export const {
  useListInvoicesQuery,
  useGetInvoiceQuery,
  useApproveInvoiceMutation,
  useRejectInvoiceMutation,
} = invoicesApi;
