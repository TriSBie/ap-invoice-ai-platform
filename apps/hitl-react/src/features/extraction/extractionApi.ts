import { baseApi } from "@/shared/api/baseApi";
import type { components } from "@/shared/api/schema.gen";

export type Extraction = components["schemas"]["ExtractionDTO"];

const LIST_TAG = { type: "Extraction", id: "LIST" } as const;
const RECENT_LIMIT = 20;

export const extractionApi = baseApi.injectEndpoints({
  endpoints: (build) => ({
    listExtractions: build.query<Extraction[], void>({
      query: () => ({ url: "/ai-extraction/extractions", params: { limit: RECENT_LIMIT } }),
      providesTags: [LIST_TAG],
    }),
    uploadInvoiceDocument: build.mutation<Extraction, { file: File; autoSubmit: boolean }>({
      query: ({ file, autoSubmit }) => {
        // multipart/form-data: fetch sets the boundary header itself for a FormData body.
        const body = new FormData();
        body.append("file", file);
        return {
          url: "/ai-extraction/invoices",
          method: "POST",
          params: { auto_submit: autoSubmit },
          body,
        };
      },
      // auto_submit may create a ledger invoice, which changes the invoice queue too.
      invalidatesTags: (result) =>
        result
          ? [
              LIST_TAG,
              ...(result.linked_invoice_id ? [{ type: "Invoice", id: "LIST" } as const] : []),
            ]
          : [],
    }),
  }),
});

export const { useListExtractionsQuery, useUploadInvoiceDocumentMutation } = extractionApi;
