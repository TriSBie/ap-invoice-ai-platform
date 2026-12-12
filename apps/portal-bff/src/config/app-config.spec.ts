import { describe, expect, it } from "vitest";
import { loadConfig } from "./app-config.js";

const validEnv = {
  UPSTREAM_API_URL: "http://127.0.0.1:8000",
  PORTAL_API_KEY: "k".repeat(32),
  REDIS_URL: "redis://127.0.0.1:6380/0",
  SESSION_SECRET: "s".repeat(32),
  PORTAL_USERS_FILE: "config/dev-users.json",
};

describe("loadConfig", () => {
  it("parses a valid environment with safe defaults", () => {
    const config = loadConfig(validEnv);

    expect(config.cookieSecure).toBe(true);
    expect(config.sessionIdleMs).toBe(30 * 60_000);
    expect(config.upstreamTimeoutMs).toBeGreaterThan(120_000);
  });

  it("names the invalid variables without echoing their values", () => {
    const weakKey = "short-secret-value";

    const load = () => loadConfig({ ...validEnv, PORTAL_API_KEY: weakKey, REDIS_URL: undefined });

    expect(load).toThrow(/PORTAL_API_KEY/);
    expect(load).toThrow(/REDIS_URL/);
    expect(load).not.toThrow(new RegExp(weakKey));
  });

  it("refuses an insecure cookie in production", () => {
    expect(() =>
      loadConfig({ ...validEnv, NODE_ENV: "production", COOKIE_SECURE: "false" }),
    ).toThrow(/COOKIE_SECURE/);
  });
});
