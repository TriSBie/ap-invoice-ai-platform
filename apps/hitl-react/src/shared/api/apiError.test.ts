import { describe, expect, it } from "vitest";
import { toApiError } from "./apiError";

describe("toApiError", () => {
  it("reads code, message, fields and request id from the backend envelope", () => {
    const error = toApiError({
      status: 422,
      data: {
        error: {
          code: "VALIDATION_ERROR",
          message: "Request payload failed schema validation",
          fields: [{ loc: "body.reason", msg: "String should have at least 3 characters" }],
        },
        request_id: "req-123",
      },
    });

    expect(error).toEqual({
      status: 422,
      code: "VALIDATION_ERROR",
      message: "Request payload failed schema validation",
      requestId: "req-123",
      fields: [{ loc: "body.reason", msg: "String should have at least 3 characters" }],
    });
  });

  it("falls back to the HTTP status when the body is not an envelope (e.g. proxy 502 page)", () => {
    expect(toApiError({ status: 502, data: "<html>Bad Gateway</html>" })).toMatchObject({
      status: 502,
      code: "HTTP_ERROR",
    });
  });

  it("explains a network failure without an HTTP status", () => {
    expect(
      toApiError({ status: "FETCH_ERROR", error: "TypeError: Failed to fetch" }),
    ).toMatchObject({ status: null, code: "FETCH_ERROR" });
  });
});
