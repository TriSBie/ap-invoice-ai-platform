import type { SerializedError } from "@reduxjs/toolkit";
import type { FetchBaseQueryError } from "@reduxjs/toolkit/query";
import type { ReactNode } from "react";
import { toApiError } from "@/shared/api/apiError";
import { Alert } from "./Alert";

interface ApiErrorAlertProps {
  error: FetchBaseQueryError | SerializedError;
  action?: ReactNode;
}

/** Shows the backend code and request id so support can find the exact log line. */
export function ApiErrorAlert({ error, action }: ApiErrorAlertProps) {
  const { status, code, message, requestId, fields } = toApiError(error);
  return (
    <Alert tone="danger" title={message} action={action}>
      <span className="muted mono">
        {code}
        {status !== null && ` · HTTP ${String(status)}`}
        {requestId && ` · request ${requestId}`}
      </span>
      {fields.length > 0 && (
        <ul>
          {fields.map((field) => (
            <li key={field.loc}>
              <span className="mono">{field.loc}</span>: {field.msg}
            </li>
          ))}
        </ul>
      )}
    </Alert>
  );
}
