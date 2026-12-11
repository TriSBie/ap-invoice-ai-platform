import { Logger } from "@nestjs/common";
import { createApp } from "./app.setup.js";
import { loadConfig } from "./config/app-config.js";

const config = loadConfig(process.env);
const app = await createApp(config);
app.enableShutdownHooks();
await app.listen(config.port);
new Logger("Bootstrap").log(
  `portal-bff listening on :${String(config.port)}, upstream ${config.upstreamApiUrl.origin}`,
);
