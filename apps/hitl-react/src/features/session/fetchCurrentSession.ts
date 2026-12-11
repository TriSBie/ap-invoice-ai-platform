import { isSession, type Session } from "@/shared/session";

/**
 * Asks the BFF who is signed in before the first render. Page scripts cannot read the httpOnly
 * cookie, so this is how a reload keeps the session. 401 means signed out; anything else unusual
 * is an outage and must not be mistaken for "signed out".
 */
export async function fetchCurrentSession(): Promise<Session | null> {
  const response = await fetch("/auth/me", { headers: { Accept: "application/json" } });
  if (response.status === 401) return null;
  if (!response.ok) throw new Error(`GET /auth/me answered HTTP ${String(response.status)}`);
  const body: unknown = await response.json();
  if (!isSession(body)) throw new Error("GET /auth/me returned an unexpected body");
  return body;
}
