import { describe, expect, it } from "vitest";
import type { PortalActor } from "../auth/portal-actor.js";
import { buildDownstreamHeaders, buildUpstreamHeaders } from "./upstream-headers.js";

const actor: PortalActor = { actorId: "maker.an", role: "MAKER", displayName: "Nguyễn An" };

describe("buildUpstreamHeaders", () => {
  it("takes identity from the session and drops what the browser claimed", () => {
    const headers = buildUpstreamHeaders(
      {
        "content-type": "application/json",
        cookie: "fap.sid=secret-session",
        authorization: "Bearer stolen",
        "x-api-key": "browser-guess",
        "x-actor-id": "checker.binh",
        "x-actor-role": "ADMIN",
        "idempotency-key": "invoice-create-123",
      },
      actor,
      "req-1",
      "portal-key",
    );

    expect(headers).toEqual({
      "content-type": "application/json",
      "idempotency-key": "invoice-create-123",
      "x-api-key": "portal-key",
      "x-actor-id": "maker.an",
      "x-actor-role": "MAKER",
      "x-request-id": "req-1",
    });
  });
});

describe("buildDownstreamHeaders", () => {
  it("drops hop-by-hop headers and upstream cookies", () => {
    const headers = buildDownstreamHeaders({
      "content-type": "application/json",
      "x-request-id": "req-1",
      connection: "keep-alive",
      "transfer-encoding": "chunked",
      "set-cookie": ["tracking=1"],
    });

    expect(headers).toEqual({ "content-type": "application/json", "x-request-id": "req-1" });
  });
});
