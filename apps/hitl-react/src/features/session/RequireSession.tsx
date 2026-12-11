import { Navigate, Outlet, useLocation } from "react-router";
import { useAppSelector } from "@/app/hooks";
import { selectSession, type ActorRole } from "@/shared/session";
import { Alert } from "@/shared/ui/Alert";
import { useActor } from "./useActor";

/** Layout route guard: without a session, go to /session and come back afterwards. */
export function RequireSession() {
  const session = useAppSelector(selectSession);
  const location = useLocation();
  if (!session) {
    return (
      <Navigate to="/session" replace state={{ from: `${location.pathname}${location.search}` }} />
    );
  }
  return <Outlet />;
}

/** Role guard for a route subtree. UX only: the API enforces the same roles server-side. */
export function RequireRole({ roles }: { roles: readonly ActorRole[] }) {
  const { role } = useActor();
  if (!roles.includes(role)) {
    return (
      <Alert tone="warning" title="Không đủ quyền truy cập">
        Vai trò {role} không được dùng chức năng này. Cần một trong: {roles.join(", ")}.
      </Alert>
    );
  }
  return <Outlet />;
}
