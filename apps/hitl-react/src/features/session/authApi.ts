import { AUTH_BASE_URL, baseApi } from "@/shared/api/baseApi";
import type { Session } from "@/shared/session";

export interface LoginRequest {
  username: string;
  password: string;
}

const authApi = baseApi.injectEndpoints({
  endpoints: (build) => ({
    login: build.mutation<Session, LoginRequest>({
      query: (body) => ({ url: `${AUTH_BASE_URL}/login`, method: "POST", body }),
    }),
    // Ends the session in Redis, not just in this tab: a copied cookie stops working too.
    logout: build.mutation<void, void>({
      query: () => ({ url: `${AUTH_BASE_URL}/logout`, method: "POST" }),
    }),
  }),
});

export const { useLoginMutation, useLogoutMutation } = authApi;
