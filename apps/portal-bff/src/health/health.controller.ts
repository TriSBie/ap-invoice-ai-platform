import { Controller, Get, Inject, Res } from "@nestjs/common";
import type { Response } from "express";
import { APP_CONFIG, type AppConfig } from "../config/app-config.js";
import { REDIS_CLIENT, type RedisClient } from "../session/redis-client.js";

type ComponentStatus = "up" | "down";

export interface HealthReport {
  status: "ok" | "degraded";
  components: { redis: ComponentStatus; upstream: ComponentStatus };
}

const PROBE_TIMEOUT_MS = 2_000;

/**
 * 503 only when Redis is down: without sessions the BFF cannot serve anyone, and a restart may help.
 * A down FastAPI is reported but stays 200, because restarting the BFF would not fix it.
 */
@Controller("health")
export class HealthController {
  constructor(
    @Inject(REDIS_CLIENT) private readonly redis: RedisClient,
    @Inject(APP_CONFIG) private readonly config: AppConfig,
  ) {}

  @Get()
  async check(@Res({ passthrough: true }) res: Response): Promise<HealthReport> {
    const [redis, upstream] = await Promise.all([this.probeRedis(), this.probeUpstream()]);
    res.status(redis === "up" ? 200 : 503);
    return {
      status: redis === "up" && upstream === "up" ? "ok" : "degraded",
      components: { redis, upstream },
    };
  }

  private async probeRedis(): Promise<ComponentStatus> {
    if (!this.redis.isReady) return "down";
    try {
      return (await this.redis.ping()) === "PONG" ? "up" : "down";
    } catch {
      return "down";
    }
  }

  private async probeUpstream(): Promise<ComponentStatus> {
    try {
      const response = await fetch(new URL("/health", this.config.upstreamApiUrl), {
        signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
      });
      return response.ok ? "up" : "down";
    } catch {
      return "down";
    }
  }
}
