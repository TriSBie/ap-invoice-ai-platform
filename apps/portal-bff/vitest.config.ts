import swc from "unplugin-swc";
import { defineConfig } from "vitest/config";

export default defineConfig({
  // Nest resolves constructor dependencies from decorator metadata, which only SWC emits here.
  plugins: [swc.vite({ module: { type: "es6" } })],
  test: {
    include: ["src/**/*.spec.ts", "test/**/*.e2e-spec.ts"],
    restoreMocks: true,
  },
});
