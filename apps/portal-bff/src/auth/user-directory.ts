import { readFile } from "node:fs/promises";
import { z } from "zod";
import { isPasswordHash } from "./password.js";
import { ACTOR_ID_PATTERN, type PortalActor, PORTAL_ROLES } from "./portal-actor.js";

export const USERNAME_PATTERN = /^[a-z0-9._-]{3,64}$/;

export interface PortalUser extends PortalActor {
  readonly username: string;
  readonly passwordHash: string;
}

const userFileSchema = z.strictObject({
  users: z
    .array(
      z.strictObject({
        username: z.string().regex(USERNAME_PATTERN),
        actorId: z.string().regex(ACTOR_ID_PATTERN),
        role: z.enum(PORTAL_ROLES),
        displayName: z.string().trim().min(1).max(100),
        passwordHash: z.string().refine(isPasswordHash, "must come from `npm run hash-password`"),
      }),
    )
    .min(1),
});

/**
 * Lab identity source: a JSON file of users with scrypt hashes.
 * Production replaces this class with an OIDC login (see ADR-002); nothing else changes,
 * because the rest of the BFF only sees a PortalActor.
 */
export class UserDirectory {
  private readonly byUsername: ReadonlyMap<string, PortalUser>;

  constructor(users: readonly PortalUser[]) {
    const actorIds = new Set(users.map((user) => user.actorId));
    const byUsername = new Map(users.map((user) => [user.username, user] as const));
    if (byUsername.size !== users.length || actorIds.size !== users.length) {
      throw new Error("Portal users file has duplicate usernames or actor ids");
    }
    this.byUsername = byUsername;
  }

  static async fromFile(path: string): Promise<UserDirectory> {
    const parsed = userFileSchema.safeParse(JSON.parse(await readFile(path, "utf8")));
    if (!parsed.success) {
      const problems = parsed.error.issues
        .map((issue) => `${issue.path.join(".")}: ${issue.message}`)
        .join("; ");
      throw new Error(`Invalid portal users file ${path}: ${problems}`);
    }
    return new UserDirectory(parsed.data.users);
  }

  find(username: string): PortalUser | undefined {
    return this.byUsername.get(username);
  }
}
