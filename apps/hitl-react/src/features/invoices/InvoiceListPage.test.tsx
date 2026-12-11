import { screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { selectSession, selectSessionNotice } from "@/shared/session";
import { buildInvoice, errorEnvelope } from "@/test/fixtures";
import { renderRoute } from "@/test/renderRoute";
import { server } from "@/test/server";
import { InvoiceListPage } from "./InvoiceListPage";

const LIST_URL = "/api/v1/finance-ap/invoices";

describe("InvoiceListPage", () => {
  it("sends no credentials of its own and takes the status filter from the URL", async () => {
    let captured: Request | undefined;
    server.use(
      http.get(LIST_URL, ({ request }) => {
        captured = request;
        return HttpResponse.json([buildInvoice()]);
      }),
    );

    renderRoute(InvoiceListPage, {
      path: "/invoices",
      initialEntry: "/invoices?status=NEEDS_FINANCE_REVIEW&page=2",
    });

    expect(await screen.findByRole("link", { name: "INV-2026-0042" })).toBeInTheDocument();
    // Identity is added by the BFF from the session cookie; the page must not send any.
    expect(captured?.headers.get("X-API-Key")).toBeNull();
    expect(captured?.headers.get("X-Actor-Id")).toBeNull();
    expect(captured?.headers.get("X-Portal-CSRF")).toBe("1");
    expect(captured?.headers.get("X-Request-ID")).toMatch(/^[0-9a-f-]{36}$/);
    const query = new URL(captured?.url ?? "").searchParams;
    expect(query.get("status")).toBe("NEEDS_FINANCE_REVIEW");
    expect(query.get("offset")).toBe("50");
  });

  it("ends the session and returns to sign-in when the BFF session expired (401)", async () => {
    server.use(
      http.get(LIST_URL, () =>
        HttpResponse.json(errorEnvelope("UNAUTHENTICATED", "Sign in to continue"), {
          status: 401,
        }),
      ),
    );

    const { store } = renderRoute(InvoiceListPage, {
      path: "/invoices",
      initialEntry: "/invoices",
    });

    expect(await screen.findByText("SIGN-IN PAGE")).toBeInTheDocument();
    expect(selectSession(store.getState())).toBeNull();
    expect(selectSessionNotice(store.getState())).toBe("Sign in to continue");
  });
});
