import { randomBytes } from "node:crypto";
import { Injectable } from "@nestjs/common";
import { hashPassword, verifyPassword } from "./password.js";
import type { PortalActor } from "./portal-actor.js";
import { UserDirectory } from "./user-directory.js";

@Injectable()
export class AuthService {
  // Unknown usernames still pay for one scrypt run, so response time does not reveal
  // which usernames exist.
  private readonly decoyHash = hashPassword(randomBytes(16).toString("hex"));

  constructor(private readonly users: UserDirectory) {}

  async authenticate(username: string, password: string): Promise<PortalActor | null> {
    const user = this.users.find(username);
    const matches = await verifyPassword(password, user?.passwordHash ?? (await this.decoyHash));
    if (!user || !matches) return null;
    return { actorId: user.actorId, role: user.role, displayName: user.displayName };
  }
}
