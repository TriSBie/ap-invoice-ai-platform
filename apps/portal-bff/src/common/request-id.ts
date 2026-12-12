import { randomUUID } from "node:crypto";
import type { NextFunction, Request, Response } from "express";

/** Same rule as FastAPI (core/middleware.py), so an id accepted here is kept end to end. */
const REQUEST_ID_PATTERN = /^[A-Za-z0-9._-]{1,64}$/;

export function resolveRequestId(raw: string | undefined): string {
  return raw !== undefined && REQUEST_ID_PATTERN.test(raw) ? raw : randomUUID();
}

/** Keeps the browser's X-Request-ID (or creates one) so UI errors, BFF logs and FastAPI logs match. */
export function requestIdMiddleware(req: Request, res: Response, next: NextFunction): void {
  const requestId = resolveRequestId(req.get("x-request-id"));
  res.locals.requestId = requestId;
  res.setHeader("X-Request-ID", requestId);
  next();
}

export function requestIdOf(res: Response): string {
  return res.locals.requestId;
}
