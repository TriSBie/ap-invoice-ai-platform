import { screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { selectSession, selectSessionNotice } from "@/shared/session";
import { buildInvoice, checkerSession, errorEnvelope } from "@/test/fixtures";
import { renderRoute } from "@/test/renderRoute";
import { server } from "@/test/server";
import { InvoiceListPage } from "./InvoiceListPage";

const LIST_URL = "/api/v1/finance-ap/invoices";

describe("InvoiceListPage", () => {
  it("sends the portal credentials and the status filter taken from the URL", async () => {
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
    expect(captured?.headers.get("X-API-Key")).toBe(checkerSession.apiKey);
    expect(captured?.headers.get("X-Actor-Id")).toBe(checkerSession.actorId);
    expect(captured?.headers.get("X-Actor-Role")).toBe("CHECKER");
    expect(captured?.headers.get("X-Request-ID")).toMatch(/^[0-9a-f-]{36}$/);
    const query = new URL(captured?.url ?? "").searchParams;
    expect(query.get("status")).toBe("NEEDS_FINANCE_REVIEW");
    expect(query.get("offset")).toBe("50");
  });

  it("ends the session and returns to sign-in when the API rejects the key (401)", async () => {
    server.use(
      http.get(LIST_URL, () =>
        HttpResponse.json(errorEnvelope("UNAUTHORIZED_API_KEY", "Invalid or missing X-API-Key"), {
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
    expect(selectSessionNotice(store.getState())).toBe("Invalid or missing X-API-Key");
  });
});
