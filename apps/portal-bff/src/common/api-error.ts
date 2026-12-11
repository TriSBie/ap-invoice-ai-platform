import { HttpException } from "@nestjs/common";
import type { Response } from "express";
import { requestIdOf } from "./request-id.js";

/** Error raised by BFF code; rendered with the same envelope FastAPI uses. */
export class ApiException extends HttpException {
  constructor(
    status: number,
    readonly code: string,
    message: string,
  ) {
    super({ code, message }, status);
  }
}

/**
 * Writes FastAPI's error envelope: {"error": {"code", "message"}, "request_id"}.
 * The React client parses one shape whether the error came from the BFF or from FastAPI.
 */
export function sendError(res: Response, status: number, code: string, message: string): void {
  res.status(status).json({ error: { code, message }, request_id: requestIdOf(res) });
}
