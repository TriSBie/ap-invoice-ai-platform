import {
  createApi,
  fetchBaseQuery,
  type BaseQueryFn,
  type FetchArgs,
  type FetchBaseQueryError,
} from "@reduxjs/toolkit/query/react";
import { selectSession, sessionRejected, type SessionRootState } from "@/shared/session";
import { toApiError } from "./apiError";

// Absolute same-origin URL: identical to "/api/v1" in the browser, and also valid for Node's
// fetch in tests (a relative Request URL throws there).
const API_BASE_URL = `${window.location.origin}/api/v1`;

const rawBaseQuery = fetchBaseQuery({
  baseUrl: API_BASE_URL,
  prepareHeaders: (headers, { getState }) => {
    const session = selectSession(getState() as SessionRootState);
    if (session) {
      headers.set("X-API-Key", session.apiKey);
      headers.set("X-Actor-Id", session.actorId);
      headers.set("X-Actor-Role", session.role);
    }
    // Correlates a UI action with backend logs and the error envelope's request_id.
    headers.set("X-Request-ID", crypto.randomUUID());
    return headers;
  },
});

/** A 401 means the key or actor headers are no longer accepted: end the session once, here. */
const baseQueryWithSessionGuard: BaseQueryFn<
  string | FetchArgs,
  unknown,
  FetchBaseQueryError
> = async (args, api, extraOptions) => {
  const result = await rawBaseQuery(args, api, extraOptions);
  if (result.error?.status === 401) {
    api.dispatch(sessionRejected(toApiError(result.error).message));
  }
  return result;
};

/**
 * Single RTK Query root for the FastAPI backend. Features add endpoints with injectEndpoints,
 * so each bounded context owns its own calls while sharing one cache and one auth policy.
 */
export const baseApi = createApi({
  reducerPath: "api",
  baseQuery: baseQueryWithSessionGuard,
  tagTypes: ["Invoice", "Extraction", "Outbox", "Reconciliation"],
  // Approval queues go stale while the tab is hidden; refetching early avoids 409 surprises.
  refetchOnFocus: true,
  refetchOnReconnect: true,
  endpoints: () => ({}),
});
