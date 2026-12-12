import type { RouteObject } from "react-router";

export { useLogoutMutation } from "./authApi";
export { fetchCurrentSession } from "./fetchCurrentSession";
export { RequireRole, RequireSession } from "./RequireSession";
export { useActor } from "./useActor";

export const sessionRoutes: RouteObject[] = [
  {
    path: "session",
    lazy: async () => ({ Component: (await import("./SessionPage")).SessionPage }),
  },
];
