import { RedisStore } from "connect-redis";
import type { CookieOptions, NextFunction, Request, RequestHandler, Response } from "express";
import session from "express-session";
import { sendError } from "../common/api-error.js";
import type { AppConfig } from "../config/app-config.js";
import type { RedisClient } from "./redis-client.js";

export const SESSION_COOKIE_NAME = "fap.sid";

/** Shared by the session middleware and logout, so clearCookie matches the cookie it set. */
export function sessionCookieOptions(config: AppConfig): CookieOptions {
  return {
    httpOnly: true,
    // Strict: a cross-site page can never make the browser send the session cookie.
    sameSite: "strict",
    secure: config.cookieSecure,
    path: "/",
  };
}

export function createSessionMiddleware(config: AppConfig, redis: RedisClient): RequestHandler {
  return session({
    name: SESSION_COOKIE_NAME,
    secret: config.sessionSecret,
    store: new RedisStore({ client: redis, prefix: "portal-bff:sess:" }),
    resave: false,
    saveUninitialized: false,
    // Sliding idle timeout: each request renews the cookie and the Redis TTL.
    rolling: true,
    unset: "destroy",
    cookie: { ...sessionCookieOptions(config), maxAge: config.sessionIdleMs },
  });
}

/** Answers 503 before touching the session when Redis is unavailable (never an in-memory fallback). */
export function requireSessionStore(redis: RedisClient): RequestHandler {
  return (_req: Request, res: Response, next: NextFunction) => {
    if (redis.isReady) {
      next();
      return;
    }
    sendError(res, 503, "SESSION_STORE_UNAVAILABLE", "Session store is unavailable, try again");
  };
}
