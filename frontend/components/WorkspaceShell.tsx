import type { ReactNode } from "react";
import { WorkspaceHeader } from "./WorkspaceHeader";
import styles from "./workspace.module.css";

export function WorkspaceShell({
  children,
  section = "results",
}: {
  children: ReactNode;
  section?: "results" | "interviews";
}) {
  return (
    <div className={styles.shell}>
      <WorkspaceHeader section={section} />
      <main id="main" className={styles.main}>
        {children}
      </main>
    </div>
  );
}
