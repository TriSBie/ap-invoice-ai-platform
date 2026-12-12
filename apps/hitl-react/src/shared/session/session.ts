/** Roles a human may hold in the portal (backend: core/security.py PORTAL_ROLES). */
export const PORTAL_ROLES = ["MAKER", "CHECKER", "ADMIN"] as const;
export type ActorRole = (typeof PORTAL_ROLES)[number];

/**
 * The signed-in person as the BFF reports it (POST /auth/login, GET /auth/me).
 * The session itself is an httpOnly cookie: page scripts never see a secret.
 */
export interface Session {
  actorId: string;
  role: ActorRole;
  displayName: string;
}

export function isActorRole(value: unknown): value is ActorRole {
  return PORTAL_ROLES.some((role) => role === value);
}

export function isSession(value: unknown): value is Session {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.actorId === "string" &&
    typeof candidate.displayName === "string" &&
    isActorRole(candidate.role)
  );
}
