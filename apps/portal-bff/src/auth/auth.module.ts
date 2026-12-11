import { Module } from "@nestjs/common";
import { APP_CONFIG, type AppConfig } from "../config/app-config.js";
import { AuthController } from "./auth.controller.js";
import { AuthService } from "./auth.service.js";
import { UserDirectory } from "./user-directory.js";

@Module({
  controllers: [AuthController],
  providers: [
    AuthService,
    {
      provide: UserDirectory,
      inject: [APP_CONFIG],
      // An unreadable or invalid users file stops startup instead of failing every login.
      useFactory: (config: AppConfig) => UserDirectory.fromFile(config.portalUsersFile),
    },
  ],
})
export class AuthModule {}
