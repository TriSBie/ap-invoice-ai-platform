import { fireEvent, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import type { components } from "@/shared/api/schema.gen";
import { makerSession } from "@/test/fixtures";
import { renderRoute } from "@/test/renderRoute";
import { server } from "@/test/server";
import { ExtractionPage } from "./ExtractionPage";

const manualEntry: components["schemas"]["ExtractionDTO"] = {
  id: 7,
  file_sha256: "a".repeat(64),
  filename: "blurry-scan.png",
  content_type: "image/png",
  file_size_bytes: 2048,
  provider: "local",
  model_name: "local-structured",
  prompt_version: "ap-invoice-v1",
  status: "MANUAL_ENTRY",
  confidence: "0.41",
  input_tokens: 0,
  output_tokens: 0,
  estimated_cost_usd: "0",
  latency_ms: 12,
  extracted_payload: null,
  validation_errors: ["confidence 0.41 below AI_MIN_CONFIDENCE 0.75"],
  linked_invoice_id: null,
  linked_invoice_status: null,
  linked_invoice_discrepancies: [],
  math_preview: null,
  deduplicated: false,
  created_by: makerSession.actorId,
  created_at: "2026-12-11T02:00:00Z",
};

describe("ExtractionPage", () => {
  it("uploads the file as multipart with auto_submit and explains a MANUAL_ENTRY fallback", async () => {
    let autoSubmit: string | null = null;
    let uploadedContent: string | undefined;
    server.use(
      http.get("/api/v1/ai-extraction/extractions", () => HttpResponse.json([])),
      http.post("/api/v1/ai-extraction/invoices", async ({ request }) => {
        autoSubmit = new URL(request.url).searchParams.get("auto_submit");
        const file = (await request.formData()).get("file");
        // Compare bytes, not the name: jsdom -> Node fetch interop drops the filename in tests.
        uploadedContent = file === null || typeof file === "string" ? undefined : await file.text();
        return HttpResponse.json(manualEntry, { status: 201 });
      }),
    );
    const { user } = renderRoute(ExtractionPage, {
      path: "/extraction",
      initialEntry: "/extraction",
      session: makerSession,
    });

    const fileInput = await screen.findByLabelText<HTMLInputElement>(/Tệp hóa đơn/);
    await user.upload(fileInput, new File(["fake png"], "blurry-scan.png", { type: "image/png" }));
    // jsdom does not see files set by user.upload in `required` validation, so a button click
    // would be blocked there (browsers accept it). Submit the form directly instead.
    if (!fileInput.form) throw new Error("file input must be inside the upload form");
    fireEvent.submit(fileInput.form);

    expect(await screen.findByText("AI không đủ tin cậy: cần nhập tay")).toBeInTheDocument();
    expect(screen.getByText("confidence 0.41 below AI_MIN_CONFIDENCE 0.75")).toBeInTheDocument();
    expect(uploadedContent).toBe("fake png");
    expect(autoSubmit).toBe("true");
  });
});
