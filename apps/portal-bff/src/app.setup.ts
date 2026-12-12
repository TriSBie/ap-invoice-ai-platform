import { join, resolve } from "node:path";
import { NestFactory } from "@nestjs/core";
import type { NestExpressApplication } from "@nestjs/platform-express";
import express, { type NextFunction, type Request, type Response } from "express";
import { AppModule } from "./app.module.js";
import { EnvelopeExceptionFilter } from "./common/envelope-exception.filter.js";
import { requestIdMiddleware } from "./common/request-id.js";
import type { AppConfig } from "./config/app-config.js";
import { UpstreamProxy } from "./proxy/upstream-proxy.js";
import { requireCsrfHeader } from "./session/csrf.js";
import { REDIS_CLIENT, type RedisClient } from "./session/redis-client.js";
import { createSessionMiddleware, requireSessionStore } from "./session/session-middleware.js";

/** Paths the SPA fallback must leave to the BFF itself. */
const SERVER_PATHS = /^\/(api|auth|health)(\/|$)/;

/** Same function for the server and the e2e tests, so tests exercise the real middleware order. */
export async function createApp(config: AppConfig): Promise<NestExpressApplication> {
  // No global body parser: /api is streamed to FastAPI untouched; only /auth parses JSON.
  const app = await NestFactory.create<NestExpressApplication>(
    AppModule.register(config),
    // Nest types its options as a class but documents plain objects for them.
    // eslint-disable-next-line @typescript-eslint/no-unsafe-class-instance-assignment
    { bodyParser: false },
  );
  configureApp(app, config);
  return app;
}

function configureApp(app: NestExpressApplication, config: AppConfig): void {
  const redis = app.get<RedisClient>(REDIS_CLIENT);
  const proxy = app.get(UpstreamProxy);

  app.set("trust proxy", config.trustProxyHops);
  app.disable("x-powered-by");
  app.useGlobalFilters(new EnvelopeExceptionFilter());

  // Order is part of the security model: id first, then store check, session, CSRF.
  const sessionChain = [
    requireSessionStore(redis),
    createSessionMiddleware(config, redis),
    requireCsrfHeader,
  ];
  app.use(requestIdMiddleware);
  app.use("/api", ...sessionChain, proxy.handle);
  app.use("/auth", ...sessionChain, express.json({ limit: "16kb" }));
  if (config.staticDir) serveSpa(app, resolve(config.staticDir));
}

/** One origin for page and API in compose/production: the cookie stays first-party, no CORS. */
function serveSpa(app: NestExpressApplication, staticDir: string): void {
  const indexHtml = join(staticDir, "index.html");
  // Vite fingerprints everything under /assets, so those files never change.
  app.use("/assets", express.static(join(staticDir, "assets"), { immutable: true, maxAge: "1y" }));
  app.use(express.static(staticDir, { index: false }));
  // Client-side routes (/invoices/42) must load index.html on a hard refresh.
  app.use((req: Request, res: Response, next: NextFunction) => {
    if (req.method !== "GET" || SERVER_PATHS.test(req.path)) {
      next();
      return;
    }
    res.setHeader("Cache-Control", "no-cache");
    res.sendFile(indexHtml);
  });
}
