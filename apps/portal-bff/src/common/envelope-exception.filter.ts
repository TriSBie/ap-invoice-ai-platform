import {
  type ArgumentsHost,
  Catch,
  type ExceptionFilter,
  HttpException,
  Logger,
} from "@nestjs/common";
import type { Response } from "express";
import { ApiException, sendError } from "./api-error.js";
import { requestIdOf } from "./request-id.js";

const CODE_BY_STATUS: Readonly<Record<number, string>> = {
  400: "BAD_REQUEST",
  401: "UNAUTHENTICATED",
  403: "FORBIDDEN",
  404: "NOT_FOUND",
  405: "METHOD_NOT_ALLOWED",
  413: "PAYLOAD_TOO_LARGE",
  415: "UNSUPPORTED_MEDIA_TYPE",
};

/** body-parser and http-errors mark safe-to-show client errors with `expose`. */
interface ExposedClientError {
  status: number;
  message: string;
  expose: true;
}

function isExposedClientError(error: unknown): error is ExposedClientError {
  if (typeof error !== "object" || error === null) return false;
  const candidate = error as Record<string, unknown>;
  return (
    candidate.expose === true &&
    typeof candidate.status === "number" &&
    candidate.status >= 400 &&
    candidate.status < 500 &&
    typeof candidate.message === "string"
  );
}

/** Renders every error, including Nest's own 404 and body-parser failures, as FastAPI's envelope. */
@Catch()
export class EnvelopeExceptionFilter implements ExceptionFilter {
  private readonly logger = new Logger(EnvelopeExceptionFilter.name);

  catch(exception: unknown, host: ArgumentsHost): void {
    const res = host.switchToHttp().getResponse<Response>();
    if (res.headersSent) {
      res.destroy();
      return;
    }
    if (exception instanceof ApiException) {
      sendError(res, exception.getStatus(), exception.code, exception.message);
      return;
    }
    if (exception instanceof HttpException) {
      const status = exception.getStatus();
      sendError(res, status, CODE_BY_STATUS[status] ?? "HTTP_ERROR", exception.message);
      return;
    }
    if (isExposedClientError(exception)) {
      const code = CODE_BY_STATUS[exception.status] ?? "BAD_REQUEST";
      sendError(res, exception.status, code, exception.message);
      return;
    }
    this.logger.error(
      `Unhandled error request_id=${requestIdOf(res)}`,
      exception instanceof Error ? exception.stack : String(exception),
    );
    sendError(res, 500, "INTERNAL_ERROR", "Unexpected error");
  }
}
