import type { ReactNode } from "react";
import styles from "./Alert.module.css";

export type AlertTone = "info" | "success" | "warning" | "danger";

interface AlertProps {
  tone?: AlertTone;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}

export function Alert({ tone = "info", title, children, action }: AlertProps) {
  // Errors and warnings interrupt screen readers; confirmations are announced politely.
  const role = tone === "danger" || tone === "warning" ? "alert" : "status";
  return (
    <div role={role} className={[styles.alert, styles[tone]].join(" ")}>
      <div className={styles.body}>
        <strong>{title}</strong>
        {children}
      </div>
      {action}
    </div>
  );
}
