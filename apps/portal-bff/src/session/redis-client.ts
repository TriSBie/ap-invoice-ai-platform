import { Logger } from "@nestjs/common";
import { createClient } from "redis";

export const REDIS_CLIENT = Symbol("REDIS_CLIENT");

const logger = new Logger("Redis");

/**
 * Fail closed: with the offline queue disabled, a command sent while Redis is down rejects at
 * once instead of waiting in memory, so a login or API call answers 503 rather than hanging.
 */
function createRedisClient(url: string) {
  const client = createClient({
    url,
    disableOfflineQueue: true,
    socket: {
      connectTimeout: 2_000,
      reconnectStrategy: (retries: number) => Math.min(250 * 2 ** retries, 5_000),
    },
  });
  // node-redis exits the process on an "error" event nobody listens to.
  client.on("error", (error: Error) => {
    logger.warn(`Redis error: ${error.message}`);
  });
  return client;
}

export type RedisClient = ReturnType<typeof createRedisClient>;

export async function connectRedis(url: string): Promise<RedisClient> {
  const client = createRedisClient(url);
  await client.connect();
  return client;
}
