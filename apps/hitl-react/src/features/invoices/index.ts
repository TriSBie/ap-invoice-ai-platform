import type { RouteObject } from "react-router";

export const invoiceRoutes: RouteObject[] = [
  {
    path: "invoices",
    lazy: async () => ({ Component: (await import("./InvoiceListPage")).InvoiceListPage }),
  },
  {
    path: "invoices/:invoiceId",
    lazy: async () => ({ Component: (await import("./InvoiceDetailPage")).InvoiceDetailPage }),
  },
];
