import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Logger } from "@nestjs/common";
import type { NestExpressApplication } from "@nestjs/platform-express";
import { createApp } from "../../src/app.setup.js";
import { hashPassword } from "../../src/auth/password.js";
import type { AppConfig } from "../../src/config/app-config.js";

export const CHECKER = { username: "checker.test", password: "correct horse battery" };
export const CHECKER_ACTOR = {
  actorId: "checker.test",
  role: "CHECKER",
  displayName: "Test Checker",
};
export const PORTAL_API_KEY = "test-portal-key-0123456789abcdef";

/** Dedicated Redis database for tests (compose publishes Redis on 6380). */
const REDIS_URL = process.env.TEST_REDIS_URL ?? "redis://127.0.0.1:6380/15";

async function writeUsersFile(): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), "portal-bff-"));
  const file = join(dir, "users.json");
  const user = {
    username: CHECKER.username,
    ...CHECKER_ACTOR,
    passwordHash: await hashPassword(CHECKER.password),
  };
  await writeFile(file, JSON.stringify({ users: [user] }));
  return file;
}

export async function startTestApp(
  upstreamApiUrl: URL,
  overrides: Partial<AppConfig> = {},
): Promise<NestExpressApplication> {
  const config: AppConfig = {
    nodeEnv: "test",
    port: 0,
    upstreamApiUrl,
    portalApiKey: PORTAL_API_KEY,
    redisUrl: REDIS_URL,
    sessionSecret: "test-session-secret-0123456789abcdef",
    sessionIdleMs: 60_000,
    cookieSecure: false,
    trustProxyHops: 0,
    upstreamTimeoutMs: 5_000,
    portalUsersFile: await writeUsersFile(),
    staticDir: undefined,
    ...overrides,
  };
  Logger.overrideLogger(false);
  const app = await createApp(config);
  await app.init();
  return app;
}
