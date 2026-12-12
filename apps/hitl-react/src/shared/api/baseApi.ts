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
/** BFF login/logout/me live next to /api, outside the versioned business API. */
export const AUTH_BASE_URL = `${window.location.origin}/auth`;

const rawBaseQuery = fetchBaseQuery({
  baseUrl: API_BASE_URL,
  // No credentials here: the BFF session cookie (httpOnly, same origin) is sent by the browser,
  // and the BFF adds the API key and actor headers on its side.
  prepareHeaders: (headers) => {
    // Correlates a UI action with BFF/backend logs and the error envelope's request_id.
    headers.set("X-Request-ID", crypto.randomUUID());
    // The BFF refuses state-changing requests without it (CSRF defence next to SameSite=Strict).
    headers.set("X-Portal-CSRF", "1");
    return headers;
  },
});

/** A 401 while signed in means the BFF session expired or was revoked: end it once, here. */
const baseQueryWithSessionGuard: BaseQueryFn<
  string | FetchArgs,
  unknown,
  FetchBaseQueryError
> = async (args, api, extraOptions) => {
  const result = await rawBaseQuery(args, api, extraOptions);
  // Signed out (e.g. a wrong password on the login form), a 401 is an ordinary error.
  if (result.error?.status === 401 && selectSession(api.getState() as SessionRootState)) {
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
