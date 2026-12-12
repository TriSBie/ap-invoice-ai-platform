import { Navigate, type RouteObject } from "react-router";
import { erpRoutes } from "@/features/erp";
import { extractionRoutes } from "@/features/extraction";
import { invoiceRoutes } from "@/features/invoices";
import { RequireSession, sessionRoutes } from "@/features/session";
import { AppLayout } from "./AppLayout";
import { PageLoading } from "./PageLoading";
import { RouteErrorPage } from "./RouteErrorPage";

/**
 * Route tree. Each feature owns its routes (lazy-loaded pages, role guards); the app only
 * composes them, so a new bounded context plugs in without touching other features.
 */
export const appRoutes: RouteObject[] = [
  {
    path: "/",
    ErrorBoundary: RouteErrorPage,
    HydrateFallback: PageLoading,
    children: [
      ...sessionRoutes,
      {
        Component: RequireSession,
        children: [
          {
            Component: AppLayout,
            ErrorBoundary: RouteErrorPage,
            children: [
              { index: true, element: <Navigate to="/invoices" replace /> },
              ...invoiceRoutes,
              ...extractionRoutes,
              ...erpRoutes,
            ],
          },
        ],
      },
    ],
  },
];
