import type { NextFunction, Request, Response } from "express";
import { sendError } from "../common/api-error.js";

export const CSRF_HEADER = "X-Portal-CSRF";
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

/**
 * Second CSRF layer next to SameSite=Strict: a state-changing request must carry a custom header.
 * A cross-site form cannot set one, and a cross-site fetch with it needs a CORS preflight that
 * this server never approves.
 */
export function requireCsrfHeader(req: Request, res: Response, next: NextFunction): void {
  if (SAFE_METHODS.has(req.method) || req.get(CSRF_HEADER) === "1") {
    next();
    return;
  }
  sendError(res, 403, "CSRF_HEADER_REQUIRED", `${CSRF_HEADER} header is required`);
}
