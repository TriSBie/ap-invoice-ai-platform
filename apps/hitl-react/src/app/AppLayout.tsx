import { NavLink, Outlet, useNavigation } from "react-router";
import { ERP_VIEWER_ROLES } from "@/features/erp";
import { useActor } from "@/features/session";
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
          <span className="mono">
            {actor.actorId} · {actor.role}
          </span>
          <button type="button" onClick={() => dispatch(signedOut())}>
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
