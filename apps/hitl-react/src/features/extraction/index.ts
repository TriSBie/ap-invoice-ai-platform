import type { RouteObject } from "react-router";

export const extractionRoutes: RouteObject[] = [
  {
    path: "extraction",
    lazy: async () => ({ Component: (await import("./ExtractionPage")).ExtractionPage }),
  },
];
