import { z } from "zod";

/** Injection token for the validated configuration (an interface has no runtime value). */
export const APP_CONFIG = Symbol("APP_CONFIG");

export interface AppConfig {
  readonly nodeEnv: "development" | "test" | "production";
  readonly port: number;
  /** FastAPI origin; only /api/v1/* paths are ever forwarded to it. */
  readonly upstreamApiUrl: URL;
  /** The PORTAL key FastAPI expects. It lives only in this process, never in the browser. */
  readonly portalApiKey: string;
  readonly redisUrl: string;
  readonly sessionSecret: string;
  /** Sliding idle timeout: every authenticated request pushes the expiry forward. */
  readonly sessionIdleMs: number;
  readonly cookieSecure: boolean;
  readonly trustProxyHops: number;
  /** Must exceed FastAPI's AI timeout (max 120 s), or an upload fails while the backend still works. */
  readonly upstreamTimeoutMs: number;
  readonly portalUsersFile: string;
  /** Built React app to serve from the same origin (compose/production); unset in dev (Vite serves it). */
  readonly staticDir: string | undefined;
}

const envSchema = z
  .object({
    NODE_ENV: z.enum(["development", "test", "production"]).default("development"),
    PORT: z.coerce.number().int().min(1).max(65_535).default(3000),
    UPSTREAM_API_URL: z.url({ protocol: /^https?$/ }),
    PORTAL_API_KEY: z.string().min(32),
    REDIS_URL: z.url({ protocol: /^rediss?$/ }),
    SESSION_SECRET: z.string().min(32),
    SESSION_IDLE_MINUTES: z.coerce.number().int().min(5).max(480).default(30),
    COOKIE_SECURE: z.stringbool().default(true),
    TRUST_PROXY_HOPS: z.coerce.number().int().min(0).max(5).default(0),
    UPSTREAM_TIMEOUT_MS: z.coerce.number().int().min(1_000).max(300_000).default(150_000),
    PORTAL_USERS_FILE: z.string().min(1),
    STATIC_DIR: z.string().min(1).optional(),
  })
  .refine((env) => env.NODE_ENV !== "production" || env.COOKIE_SECURE, {
    error: "must be true in production",
    path: ["COOKIE_SECURE"],
  });

/** Parses the environment once at startup; a missing or weak value stops the process. */
export function loadConfig(env: NodeJS.ProcessEnv): AppConfig {
  const parsed = envSchema.safeParse(env);
  if (!parsed.success) {
    // Report variable names and rules only: the values may be secrets.
    const problems = parsed.error.issues
      .map((issue) => `${issue.path.join(".")}: ${issue.message}`)
      .join("; ");
    throw new Error(`Invalid portal-bff configuration: ${problems}`);
  }
  const values = parsed.data;
  return {
    nodeEnv: values.NODE_ENV,
    port: values.PORT,
    upstreamApiUrl: new URL(values.UPSTREAM_API_URL),
    portalApiKey: values.PORTAL_API_KEY,
    redisUrl: values.REDIS_URL,
    sessionSecret: values.SESSION_SECRET,
    sessionIdleMs: values.SESSION_IDLE_MINUTES * 60_000,
    cookieSecure: values.COOKIE_SECURE,
    trustProxyHops: values.TRUST_PROXY_HOPS,
    upstreamTimeoutMs: values.UPSTREAM_TIMEOUT_MS,
    portalUsersFile: values.PORTAL_USERS_FILE,
    staticDir: values.STATIC_DIR,
  };
}
