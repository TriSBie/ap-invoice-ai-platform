import { createElement } from "react";
import type { RouteObject } from "react-router";
import { RequireRole } from "@/features/session";
import { ERP_VIEWER_ROLES } from "./erpRoles";

export { ERP_VIEWER_ROLES } from "./erpRoles";

export const erpRoutes: RouteObject[] = [
  {
    path: "erp",
    element: createElement(RequireRole, { roles: ERP_VIEWER_ROLES }),
    children: [
      {
        index: true,
        lazy: async () => ({ Component: (await import("./ErpPage")).ErpPage }),
      },
    ],
  },
];
