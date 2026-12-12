import type { IncomingHttpHeaders, OutgoingHttpHeaders } from "node:http";
import type { PortalActor } from "../auth/portal-actor.js";

/**
 * Allowlist of browser headers FastAPI may see. Everything else is dropped, in particular
 * Cookie (the session id stays here) and any X-API-Key / X-Actor-* the browser tries to send.
 */
const FORWARDED_REQUEST_HEADERS = [
  "accept",
  "accept-language",
  "content-length",
  "content-type",
  "idempotency-key",
  "if-none-match",
  "user-agent",
] as const;

/** Hop-by-hop headers belong to one connection; Set-Cookie from upstream must never reach the browser. */
const DROPPED_RESPONSE_HEADERS = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "set-cookie",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

export function buildUpstreamHeaders(
  incoming: IncomingHttpHeaders,
  actor: PortalActor,
  requestId: string,
  portalApiKey: string,
): OutgoingHttpHeaders {
  const headers: Record<string, string | string[]> = {};
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = incoming[name];
    if (value !== undefined) headers[name] = value;
  }
  // Identity comes only from the server-side session.
  headers["x-api-key"] = portalApiKey;
  headers["x-actor-id"] = actor.actorId;
  headers["x-actor-role"] = actor.role;
  headers["x-request-id"] = requestId;
  return headers;
}

export function buildDownstreamHeaders(upstream: IncomingHttpHeaders): OutgoingHttpHeaders {
  const headers: OutgoingHttpHeaders = {};
  for (const [name, value] of Object.entries(upstream)) {
    if (value !== undefined && !DROPPED_RESPONSE_HEADERS.has(name)) headers[name] = value;
  }
  return headers;
}
