import { isSession, type Session } from "./session";

// sessionStorage (not localStorage): the credentials die with the tab, like the legacy /hitl page.
const STORAGE_KEY = "finance-ap-portal.session.v1";

export function loadSession(): Session | null {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    return isSession(parsed) ? parsed : null;
  } catch {
    // Blocked storage or a corrupted value: start signed out instead of crashing.
    return null;
  }
}

export function saveSession(session: Session | null): void {
  try {
    if (session === null) window.sessionStorage.removeItem(STORAGE_KEY);
    else window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(session));
  } catch {
    // Storage is a convenience; the in-memory session keeps working without it.
  }
}
