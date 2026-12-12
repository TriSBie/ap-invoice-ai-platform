import { type DynamicModule, Module } from "@nestjs/common";
import { AuthModule } from "./auth/auth.module.js";
import type { AppConfig } from "./config/app-config.js";
import { AppConfigModule } from "./config/app-config.module.js";
import { HealthModule } from "./health/health.module.js";
import { ProxyModule } from "./proxy/proxy.module.js";
import { SessionModule } from "./session/session.module.js";

/** Takes the config as an argument so tests build the same module graph with their own values. */
@Module({})
export class AppModule {
  static register(config: AppConfig): DynamicModule {
    return {
      module: AppModule,
      imports: [
        AppConfigModule.register(config),
        SessionModule,
        AuthModule,
        ProxyModule,
        HealthModule,
      ],
    };
  }
}
