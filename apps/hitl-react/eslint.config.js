import js from "@eslint/js";
import { defineConfig, globalIgnores } from "eslint/config";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

export default defineConfig([
  globalIgnores(["dist", "coverage", "src/shared/api/schema.gen.ts"]),
  {
    files: ["**/*.{ts,tsx}"],
    extends: [
      js.configs.recommended,
      tseslint.configs.strictTypeChecked,
      tseslint.configs.stylisticTypeChecked,
      reactHooks.configs.flat["recommended-latest"],
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      globals: globals.browser,
      parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname },
    },
  },
  // RTK Query declares argument-less endpoints as build.query<Result, void> (documented idiom).
  {
    files: ["src/features/*/*Api.ts"],
    rules: { "@typescript-eslint/no-invalid-void-type": "off" },
  },
  // Module boundaries (same idea as the backend's test_architecture_boundaries.py):
  // shared/ is infrastructure and never depends on app/ or features/.
  {
    files: ["src/shared/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: ["@/app/*", "@/features/*"],
              message: "shared/ must not depend on app/ or features/.",
            },
          ],
        },
      ],
    },
  },
  // A feature reaches another feature only through that feature's public index.ts.
  {
    files: ["src/features/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: ["@/features/*/*"],
              message: "Import another feature through its public entry: @/features/<name>.",
            },
          ],
        },
      ],
    },
  },
]);
