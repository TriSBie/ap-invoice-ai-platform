import type { Request } from "express";

type SessionCallback = (callback: (error: unknown) => void) => void;

function toPromise(operation: SessionCallback): Promise<void> {
  return new Promise((resolve, reject) => {
    operation((error) => {
      if (error)
        reject(error instanceof Error ? error : new Error("Session store operation failed"));
      else resolve();
    });
  });
}

/** New session id at login: a cookie planted before login can never become an authenticated one. */
export function regenerateSession(req: Request): Promise<void> {
  return toPromise((callback) => req.session.regenerate(callback));
}

export function saveSession(req: Request): Promise<void> {
  return toPromise((callback) => req.session.save(callback));
}

/** Deletes the session in Redis, so the old cookie is worthless even if it was copied. */
export function destroySession(req: Request): Promise<void> {
  return toPromise((callback) => req.session.destroy(callback));
}
