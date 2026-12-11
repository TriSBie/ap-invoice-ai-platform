import { NavLink, Outlet, useNavigation } from "react-router";
import { ERP_VIEWER_ROLES } from "@/features/erp";
import { useActor, useLogoutMutation } from "@/features/session";
import { PORTAL_ROLES, signedOut, type ActorRole } from "@/shared/session";
import { useAppDispatch } from "./hooks";
import styles from "./AppLayout.module.css";

interface NavItem {
  to: string;
  label: string;
  roles: readonly ActorRole[];
}

// Hiding a link is only UX: every endpoint is still authorized by the backend.
const NAV_ITEMS: NavItem[] = [
  { to: "/invoices", label: "Hóa đơn", roles: PORTAL_ROLES },
  { to: "/extraction", label: "Trích xuất AI", roles: PORTAL_ROLES },
  { to: "/erp", label: "Đồng bộ ERP", roles: ERP_VIEWER_ROLES },
];

export function AppLayout() {
  const actor = useActor();
  const dispatch = useAppDispatch();
  const isNavigating = useNavigation().state !== "idle";
  const [logout, { isLoading: isSigningOut, isError: signOutFailed }] = useLogoutMutation();

  async function handleSignOut() {
    try {
      // Server first: clearing only this tab would leave a valid session in Redis.
      await logout().unwrap();
      dispatch(signedOut());
    } catch {
      // Stay signed in and say so; the user can retry.
    }
  }

  return (
    <div className={styles.shell}>
      <header className={styles.header}>
        <span className={styles.brand}>Finance AP Portal</span>
        <nav aria-label="Chức năng chính" className={styles.nav}>
          {NAV_ITEMS.filter((item) => item.roles.includes(actor.role)).map((item) => (
            <NavLink key={item.to} to={item.to} className={styles.navLink}>
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className={styles.actor}>
          <span>
            {actor.displayName} <span className="mono muted">· {actor.role}</span>
          </span>
          {signOutFailed && <span role="alert">Đăng xuất thất bại, thử lại.</span>}
          <button type="button" onClick={() => void handleSignOut()} disabled={isSigningOut}>
            Đăng xuất
          </button>
        </div>
      </header>
      {isNavigating && <div className={styles.progress} role="progressbar" aria-label="Đang tải" />}
      <main className={styles.main}>
        <Outlet />
      </main>
    </div>
  );
}
