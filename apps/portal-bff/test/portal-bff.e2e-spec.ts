import type { NestExpressApplication } from "@nestjs/platform-express";
import request from "supertest";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import { REDIS_CLIENT, type RedisClient } from "../src/session/redis-client.js";
import { type FakeUpstream, sendJson, startFakeUpstream } from "./support/fake-upstream.js";
import { CHECKER, CHECKER_ACTOR, PORTAL_API_KEY, startTestApp } from "./support/test-app.js";

const CSRF = { "X-Portal-CSRF": "1" };

function sessionCookie(res: request.Response): string {
  const cookie = res.get("Set-Cookie")?.find((value) => value.startsWith("fap.sid="));
  if (!cookie) throw new Error("No session cookie in response");
  return cookie;
}

describe("portal-bff (real Redis, fake FastAPI)", () => {
  let upstream: FakeUpstream;
  let app: NestExpressApplication;

  beforeAll(async () => {
    upstream = await startFakeUpstream();
    app = await startTestApp(upstream.url, { upstreamTimeoutMs: 300 });
  });

  afterAll(async () => {
    await app.close();
    await upstream.close();
  });

  afterEach(() => {
    upstream.requests.length = 0;
    upstream.respondWith((_req, res) => {
      sendJson(res, 200, { ok: true });
    });
  });

  async function signedInAgent() {
    const agent = request.agent(app.getHttpServer());
    await agent.post("/auth/login").set(CSRF).send(CHECKER).expect(200);
    return agent;
  }

  describe("authentication", () => {
    it("rejects /api without a session and never reaches FastAPI", async () => {
      const res = await request(app.getHttpServer()).get("/api/v1/invoices").expect(401);

      expect(res.body).toMatchObject({ error: { code: "UNAUTHENTICATED" } });
      expect(res.body).toMatchObject({ request_id: res.get("X-Request-ID") });
      expect(upstream.requests).toHaveLength(0);
    });

    it("rejects a wrong password with a generic message", async () => {
      const res = await request(app.getHttpServer())
        .post("/auth/login")
        .set(CSRF)
        .send({ ...CHECKER, password: "wrong password" })
        .expect(401);

      expect(res.body).toMatchObject({
        error: { code: "INVALID_CREDENTIALS", message: "Invalid username or password" },
      });
      expect(res.headers["set-cookie"]).toBeUndefined();
    });

    it("requires the CSRF header on state-changing requests", async () => {
      const res = await request(app.getHttpServer()).post("/auth/login").send(CHECKER).expect(403);

      expect(res.body).toMatchObject({ error: { code: "CSRF_HEADER_REQUIRED" } });
    });

    it("sets an httpOnly SameSite=Strict cookie and issues a new id on every login", async () => {
      const agent = request.agent(app.getHttpServer());
      const first = await agent.post("/auth/login").set(CSRF).send(CHECKER).expect(200);
      const second = await agent.post("/auth/login").set(CSRF).send(CHECKER).expect(200);

      expect(first.body).toEqual(CHECKER_ACTOR);
      expect(sessionCookie(first)).toMatch(/HttpOnly/);
      expect(sessionCookie(first)).toMatch(/SameSite=Strict/);
      // Compare only name=value: attributes like Expires change on every response anyway.
      const sessionId = (res: request.Response) => sessionCookie(res).split(";")[0];
      expect(sessionId(second)).not.toEqual(sessionId(first));
      await agent.get("/auth/me").expect(200, CHECKER_ACTOR);
    });

    it("logout deletes the session in Redis, so a copied cookie stops working", async () => {
      const agent = request.agent(app.getHttpServer());
      const login = await agent.post("/auth/login").set(CSRF).send(CHECKER).expect(200);
      const copiedCookie = sessionCookie(login).split(";")[0] ?? "";

      await agent.post("/auth/logout").set(CSRF).expect(204);

      await request(app.getHttpServer()).get("/auth/me").set("Cookie", copiedCookie).expect(401);
    });
  });

  describe("proxy to FastAPI", () => {
    it("sends the portal key and the session actor, never what the browser claimed", async () => {
      const agent = await signedInAgent();

      const res = await agent
        .get("/api/v1/invoices?status=APPROVED&limit=50")
        .set("X-API-Key", "browser-guess")
        .set("X-Actor-Id", "admin.dung")
        .set("X-Actor-Role", "ADMIN")
        .set("X-Request-ID", "ui-click-42")
        .expect(200);

      const forwarded = upstream.requests[0];
      expect(forwarded?.url).toBe("/api/v1/invoices?status=APPROVED&limit=50");
      expect(forwarded?.headers).toMatchObject({
        "x-api-key": PORTAL_API_KEY,
        "x-actor-id": CHECKER_ACTOR.actorId,
        "x-actor-role": CHECKER_ACTOR.role,
        "x-request-id": "ui-click-42",
      });
      expect(forwarded?.headers.cookie).toBeUndefined();
      expect(res.body).toEqual({ ok: true });
    });

    it("streams JSON and multipart bodies to FastAPI byte-for-byte", async () => {
      const agent = await signedInAgent();
      const approval = { expected_version: 3, note: "Đã đối chiếu PO" };
      const pdfBytes = Buffer.from([0x25, 0x50, 0x44, 0x46, 0x00, 0xff, 0x0a]);

      await agent.post("/api/v1/invoices/7/approve").set(CSRF).send(approval).expect(200);
      await agent
        .post("/api/v1/ai-extraction/invoices?auto_submit=true")
        .set(CSRF)
        .attach("file", pdfBytes, { filename: "invoice.pdf", contentType: "application/pdf" })
        .expect(200);

      const [json, multipart] = upstream.requests;
      expect(JSON.parse(json?.body.toString("utf8") ?? "")).toEqual(approval);
      expect(multipart?.headers["content-type"]).toMatch(/^multipart\/form-data; boundary=/);
      expect(multipart?.body.includes(pdfBytes)).toBe(true);
    });

    it("passes FastAPI business errors through unchanged", async () => {
      const agent = await signedInAgent();
      const conflict = { error: { code: "VERSION_CONFLICT", message: "stale" }, request_id: "r" };
      upstream.respondWith((_req, res) => {
        sendJson(res, 409, conflict);
      });

      const res = await agent.post("/api/v1/invoices/7/approve").set(CSRF).send({}).expect(409);

      expect(res.body).toEqual(conflict);
    });

    it("turns a FastAPI 401 into 502 and keeps the user signed in", async () => {
      const agent = await signedInAgent();
      upstream.respondWith((_req, res) => {
        sendJson(res, 401, { error: { code: "INVALID_API_KEY", message: "bad key" } });
      });

      const res = await agent.get("/api/v1/invoices").expect(502);

      expect(res.body).toMatchObject({ error: { code: "UPSTREAM_AUTH_FAILED" } });
      await agent.get("/auth/me").expect(200);
    });

    it("answers 502 when FastAPI drops the connection and 504 when it is too slow", async () => {
      const agent = await signedInAgent();
      upstream.respondWith((req) => {
        req.socket.destroy();
      });
      const dropped = await agent.get("/api/v1/invoices").expect(502);
      upstream.respondWith(() => undefined);
      const slow = await agent.get("/api/v1/invoices").expect(504);

      expect(dropped.body).toMatchObject({ error: { code: "UPSTREAM_UNAVAILABLE" } });
      expect(slow.body).toMatchObject({ error: { code: "UPSTREAM_TIMEOUT" } });
    });

    it("refuses paths outside /api/v1", async () => {
      const agent = await signedInAgent();

      await agent.get("/api/v1/../../hitl").expect(404);
      await agent.get("/api/v2/invoices").expect(404);

      expect(upstream.requests).toHaveLength(0);
    });
  });

  it("renders BFF errors with FastAPI's envelope", async () => {
    const server = app.getHttpServer();

    const notFound = await request(server).get("/nope").expect(404);
    const badJson = await request(server)
      .post("/auth/login")
      .set(CSRF)
      .set("Content-Type", "application/json")
      .send("{not json")
      .expect(400);

    expect(notFound.body).toMatchObject({ error: { code: "NOT_FOUND" } });
    expect(badJson.body).toMatchObject({ error: { code: "BAD_REQUEST" } });
    expect(badJson.body).toMatchObject({ request_id: badJson.get("X-Request-ID") });
  });
});

describe("portal-bff when Redis is unavailable", () => {
  let upstream: FakeUpstream;
  let app: NestExpressApplication;

  beforeAll(async () => {
    upstream = await startFakeUpstream();
    app = await startTestApp(upstream.url);
    await app.get<RedisClient>(REDIS_CLIENT).close();
  });

  afterAll(async () => {
    await app.close();
    await upstream.close();
  });

  it("fails closed with 503 instead of hanging or falling back to memory", async () => {
    const server = app.getHttpServer();

    const login = await request(server).post("/auth/login").set(CSRF).send(CHECKER).expect(503);
    const health = await request(server).get("/health").expect(503);

    expect(login.body).toMatchObject({ error: { code: "SESSION_STORE_UNAVAILABLE" } });
    expect(health.body).toMatchObject({ components: { redis: "down" } });
    // Only the health probe reached FastAPI; no business call slipped through.
    expect(upstream.requests.map((req) => req.url)).toEqual(["/health"]);
  });
});
