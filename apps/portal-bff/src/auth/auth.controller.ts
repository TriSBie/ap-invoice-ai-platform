import { Body, Controller, Get, HttpCode, Inject, Logger, Post, Req, Res } from "@nestjs/common";
import type { Request, Response } from "express";
import { z } from "zod";
import { ApiException } from "../common/api-error.js";
import { requestIdOf } from "../common/request-id.js";
import { ZodValidationPipe } from "../common/zod-validation.pipe.js";
import { APP_CONFIG, type AppConfig } from "../config/app-config.js";
import { destroySession, regenerateSession, saveSession } from "../session/session-lifecycle.js";
import { SESSION_COOKIE_NAME, sessionCookieOptions } from "../session/session-middleware.js";
import { AuthService } from "./auth.service.js";
import type { PortalActor } from "./portal-actor.js";
import { USERNAME_PATTERN } from "./user-directory.js";

const loginSchema = z.strictObject({
  username: z.string().trim().toLowerCase().regex(USERNAME_PATTERN),
  // Upper bound keeps a single request from costing an unbounded hash.
  password: z.string().min(1).max(256),
});
type LoginRequest = z.infer<typeof loginSchema>;

/** /api and /auth sit behind the session middleware (see app.setup.ts); this controller only decides. */
@Controller("auth")
export class AuthController {
  private readonly logger = new Logger(AuthController.name);

  constructor(
    private readonly auth: AuthService,
    @Inject(APP_CONFIG) private readonly config: AppConfig,
  ) {}

  @Post("login")
  @HttpCode(200)
  async login(
    @Body(new ZodValidationPipe(loginSchema)) body: LoginRequest,
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
  ): Promise<PortalActor> {
    const actor = await this.auth.authenticate(body.username, body.password);
    if (!actor) {
      this.logger.warn(`Login failed username=${body.username} request_id=${requestIdOf(res)}`);
      throw new ApiException(401, "INVALID_CREDENTIALS", "Invalid username or password");
    }
    await regenerateSession(req);
    req.session.actor = actor;
    await saveSession(req);
    this.logger.log(
      `Login actor_id=${actor.actorId} role=${actor.role} request_id=${requestIdOf(res)}`,
    );
    return actor;
  }

  @Post("logout")
  @HttpCode(204)
  async logout(@Req() req: Request, @Res({ passthrough: true }) res: Response): Promise<void> {
    const actorId = req.session.actor?.actorId;
    await destroySession(req);
    res.clearCookie(SESSION_COOKIE_NAME, sessionCookieOptions(this.config));
    if (actorId) this.logger.log(`Logout actor_id=${actorId} request_id=${requestIdOf(res)}`);
  }

  @Get("me")
  me(@Req() req: Request): PortalActor {
    const actor = req.session.actor;
    if (!actor) throw new ApiException(401, "UNAUTHENTICATED", "Sign in to continue");
    return actor;
  }
}
