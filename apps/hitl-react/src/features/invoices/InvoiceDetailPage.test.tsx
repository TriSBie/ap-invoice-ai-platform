import { screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import type { components } from "@/shared/api/schema.gen";
import { buildInvoice, checkerSession, errorEnvelope } from "@/test/fixtures";
import { renderRoute } from "@/test/renderRoute";
import { server } from "@/test/server";
import { InvoiceDetailPage } from "./InvoiceDetailPage";

type Invoice = components["schemas"]["InvoiceDTO"];

const DETAIL_URL = "/api/v1/finance-ap/invoices/42";
const APPROVE_URL = "/api/v1/finance-ap/invoices/42/approve";

function serveInvoice(invoice: Invoice) {
  server.use(http.get(DETAIL_URL, () => HttpResponse.json({ invoice, approval_logs: [] })));
}

function renderDetail(session = checkerSession) {
  return renderRoute(InvoiceDetailPage, {
    path: "/invoices/:invoiceId",
    initialEntry: "/invoices/42",
    session,
  });
}

describe("InvoiceDetailPage approval", () => {
  it("approves with the version the checker is looking at (optimistic lock)", async () => {
    let approveBody: unknown;
    let current = buildInvoice();
    server.use(
      http.get(DETAIL_URL, () => HttpResponse.json({ invoice: current, approval_logs: [] })),
      http.post(APPROVE_URL, async ({ request }) => {
        approveBody = await request.json();
        current = buildInvoice({ status: "APPROVED", version: 4 });
        return HttpResponse.json(current);
      }),
    );
    const { user } = renderDetail();

    await user.type(await screen.findByRole("textbox"), "Khớp PO và GRN");
    await user.click(screen.getByRole("button", { name: "Duyệt" }));

    expect(await screen.findByText(/Đã duyệt hóa đơn INV-2026-0042/)).toBeInTheDocument();
    expect(approveBody).toEqual({ expected_version: 3, note: "Khớp PO và GRN" });
    // Invalidation refetched the invoice: it is no longer pending, so the panel is gone.
    expect(await screen.findByText("APPROVED")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Duyệt" })).not.toBeInTheDocument();
  });

  it("on 409 shows the conflict and reloads only when the checker asks", async () => {
    let detailRequests = 0;
    server.use(
      http.get(DETAIL_URL, () => {
        detailRequests += 1;
        return HttpResponse.json({ invoice: buildInvoice(), approval_logs: [] });
      }),
      http.post(APPROVE_URL, () =>
        HttpResponse.json(
          errorEnvelope("VERSION_CONFLICT", "Invoice was modified by another user", "req-409"),
          { status: 409 },
        ),
      ),
    );
    const { user } = renderDetail();

    await user.click(await screen.findByRole("button", { name: "Duyệt" }));

    expect(await screen.findByText("Invoice was modified by another user")).toBeInTheDocument();
    expect(screen.getByText(/VERSION_CONFLICT · HTTP 409 · request req-409/)).toBeInTheDocument();
    expect(detailRequests).toBe(1);

    await user.click(screen.getByRole("button", { name: "Tải bản mới nhất" }));
    await screen.findByRole("button", { name: "Duyệt" });
    expect(detailRequests).toBe(2);
  });

  it("blocks the creator from deciding on their own invoice (SoD)", async () => {
    serveInvoice(buildInvoice({ created_by: checkerSession.actorId }));
    renderDetail();

    expect(await screen.findByText(/Tách quyền \(SoD\)/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Duyệt" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Từ chối" })).toBeDisabled();
  });

  it("requires a rejection reason before calling the API", async () => {
    serveInvoice(buildInvoice());
    const { user } = renderDetail();

    await user.click(await screen.findByRole("button", { name: "Từ chối" }));

    // No reject handler is registered: a request here would fail the test (onUnhandledFrame).
    expect(screen.getByText("Nhập lý do từ chối (tối thiểu 3 ký tự).")).toBeInTheDocument();
  });

  it("hides decisions from a MAKER", async () => {
    serveInvoice(buildInvoice({ created_by: "someone-else" }));
    renderDetail({ ...checkerSession, actorId: "u-maker-02", role: "MAKER" });

    expect(await screen.findByRole("heading", { name: /INV-2026-0042/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Duyệt" })).not.toBeInTheDocument();
  });
});
