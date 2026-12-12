import type { SerializedError } from "@reduxjs/toolkit";
import type { FetchBaseQueryError } from "@reduxjs/toolkit/query";

export interface ApiFieldError {
  loc: string;
  msg: string;
}

/** One shape for every failure the UI shows, mirroring the backend error envelope. */
export interface ApiError {
  /** HTTP status, or null when the request never got an HTTP answer. */
  status: number | null;
  code: string;
  message: string;
  requestId: string | null;
  fields: ApiFieldError[];
}

/** Backend envelope: {"error": {"code", "message", "fields"?}, "request_id"} (core/exceptions.py). */
interface ErrorEnvelope {
  error: { code: string; message: string; fields?: ApiFieldError[] };
  request_id: string | null;
}

function isErrorEnvelope(data: unknown): data is ErrorEnvelope {
  if (typeof data !== "object" || data === null || !("error" in data)) return false;
  const { error } = data;
  return (
    typeof error === "object" &&
    error !== null &&
    "code" in error &&
    typeof error.code === "string" &&
    "message" in error &&
    typeof error.message === "string"
  );
}

export function toApiError(error: FetchBaseQueryError | SerializedError): ApiError {
  if (!("status" in error)) {
    return {
      status: null,
      code: error.code ?? "CLIENT_ERROR",
      message: error.message ?? "Lỗi không xác định ở trình duyệt.",
      requestId: null,
      fields: [],
    };
  }
  if (typeof error.status === "number") {
    if (isErrorEnvelope(error.data)) {
      return {
        status: error.status,
        code: error.data.error.code,
        message: error.data.error.message,
        requestId: error.data.request_id,
        fields: error.data.error.fields ?? [],
      };
    }
    return {
      status: error.status,
      code: "HTTP_ERROR",
      message: `Máy chủ trả về HTTP ${String(error.status)}.`,
      requestId: null,
      fields: [],
    };
  }
  return {
    status: null,
    code: error.status,
    message:
      error.status === "FETCH_ERROR"
        ? "Không kết nối được API. Kiểm tra FastAPI đang chạy và proxy /api."
        : error.error,
    requestId: null,
    fields: [],
  };
}
