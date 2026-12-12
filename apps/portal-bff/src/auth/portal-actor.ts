/** Roles a human may hold through the portal (FastAPI: core/security.py PORTAL_ROLES). */
export const PORTAL_ROLES = ["MAKER", "CHECKER", "ADMIN"] as const;
export type PortalRole = (typeof PORTAL_ROLES)[number];

/** Same rule FastAPI enforces on X-Actor-Id (core/security.py ACTOR_ID_PATTERN). */
export const ACTOR_ID_PATTERN = /^[A-Za-z0-9._:@-]{1,64}$/;

/** The authenticated person behind a session; the only source of X-Actor-* headers. */
export interface PortalActor {
  readonly actorId: string;
  readonly role: PortalRole;
  readonly displayName: string;
}
