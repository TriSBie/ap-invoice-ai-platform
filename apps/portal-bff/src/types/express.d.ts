import type { PortalActor } from "../auth/portal-actor.js";

declare module "express-session" {
  interface SessionData {
    actor: PortalActor;
  }
}

declare global {
  namespace Express {
    interface Locals {
      requestId: string;
    }
  }
}
