import http, { type IncomingMessage } from "node:http";
import https from "node:https";
import { Inject, Injectable, Logger } from "@nestjs/common";
import type { Request, RequestHandler, Response } from "express";
import type { PortalActor } from "../auth/portal-actor.js";
import { sendError } from "../common/api-error.js";
import { requestIdOf } from "../common/request-id.js";
import { APP_CONFIG, type AppConfig } from "../config/app-config.js";
import { buildDownstreamHeaders, buildUpstreamHeaders } from "./upstream-headers.js";

/** Only the versioned business API is reachable; /docs, /health or legacy pages are not. */
const UPSTREAM_PATH_PREFIX = "/api/v1/";

class UpstreamTimeoutError extends Error {}

/**
 * Streams /api/v1/* to FastAPI with the portal key and the session's actor.
 * Bodies are piped, never parsed, so JSON and multipart uploads arrive byte-for-byte.
 */
@Injectable()
export class UpstreamProxy {
  private readonly logger = new Logger(UpstreamProxy.name);

  constructor(@Inject(APP_CONFIG) private readonly config: AppConfig) {}

  readonly handle: RequestHandler = (req, res) => {
    const actor = req.session.actor;
    if (!actor) {
      sendError(res, 401, "UNAUTHENTICATED", "Sign in to continue");
      return;
    }
    this.forward(req, res, actor);
  };

  private forward(req: Request, res: Response, actor: PortalActor): void {
    // URL parsing also resolves "..", so the prefix check sees the path FastAPI would route.
    const target = new URL(req.originalUrl, this.config.upstreamApiUrl);
    if (!target.pathname.startsWith(UPSTREAM_PATH_PREFIX)) {
      sendError(res, 404, "NOT_FOUND", "Unknown API path");
      return;
    }
    const requestId = requestIdOf(res);
    const transport = target.protocol === "https:" ? https : http;
    const upstreamReq = transport.request(target, {
      method: req.method,
      headers: buildUpstreamHeaders(req.headers, actor, requestId, this.config.portalApiKey),
    });
    upstreamReq.setTimeout(this.config.upstreamTimeoutMs, () => {
      upstreamReq.destroy(new UpstreamTimeoutError());
    });
    upstreamReq.on("response", (upstreamRes) => {
      this.relay(upstreamRes, res, requestId);
    });
    upstreamReq.on("error", (error) => {
      this.fail(error, res, requestId);
    });
    // The browser went away: stop the upstream call instead of letting it run to the timeout.
    res.on("close", () => {
      if (!res.writableFinished) upstreamReq.destroy();
    });
    req.pipe(upstreamReq);
  }

  private relay(upstreamRes: IncomingMessage, res: Response, requestId: string): void {
    if (upstreamRes.statusCode === 401) {
      // The BFF always sends the portal key and a validated actor, so a 401 from FastAPI is a
      // server misconfiguration. Passing it on would sign the user out and loop them through login.
      upstreamRes.resume();
      this.logger.error(
        `FastAPI rejected the portal credentials request_id=${requestId}; check PORTAL_API_KEY`,
      );
      sendError(res, 502, "UPSTREAM_AUTH_FAILED", "The portal is misconfigured, contact support");
      return;
    }
    res.writeHead(upstreamRes.statusCode ?? 502, buildDownstreamHeaders(upstreamRes.headers));
    upstreamRes.pipe(res);
  }

  private fail(error: Error, res: Response, requestId: string): void {
    if (res.headersSent) {
      res.destroy(error);
      return;
    }
    if (res.destroyed) return;
    if (error instanceof UpstreamTimeoutError) {
      this.logger.error(`FastAPI timed out request_id=${requestId}`);
      sendError(res, 504, "UPSTREAM_TIMEOUT", "The backend did not answer in time");
      return;
    }
    this.logger.error(`FastAPI unreachable request_id=${requestId}: ${error.message}`);
    sendError(res, 502, "UPSTREAM_UNAVAILABLE", "The backend is unavailable, try again");
  }
}
