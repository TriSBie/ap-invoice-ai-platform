import { Module } from "@nestjs/common";
import { UpstreamProxy } from "./upstream-proxy.js";

@Module({
  providers: [UpstreamProxy],
  exports: [UpstreamProxy],
})
export class ProxyModule {}
