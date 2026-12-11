/** Roles a human may assert through the portal key (backend: core/security.py PORTAL_ROLES). */
export const PORTAL_ROLES = ["MAKER", "CHECKER", "ADMIN"] as const;
export type ActorRole = (typeof PORTAL_ROLES)[number];

/** Same rule the backend enforces on X-Actor-Id (core/security.py ACTOR_ID_PATTERN). */
export const ACTOR_ID_PATTERN = /^[A-Za-z0-9._:@-]{1,64}$/;
export const MIN_API_KEY_LENGTH = 32;

/**
 * Lab-only credentials: the portal forwards a shared key plus the actor headers.
 * Production replaces this with an OIDC session held by a BFF (httpOnly cookie), so no
 * secret is readable by page scripts.
 */
export interface Session {
  apiKey: string;
  actorId: string;
  role: ActorRole;
}

export function isActorRole(value: unknown): value is ActorRole {
  return PORTAL_ROLES.some((role) => role === value);
}

export function isSession(value: unknown): value is Session {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.apiKey === "string" &&
    candidate.apiKey.length >= MIN_API_KEY_LENGTH &&
    typeof candidate.actorId === "string" &&
    ACTOR_ID_PATTERN.test(candidate.actorId) &&
    isActorRole(candidate.role)
  );
}
