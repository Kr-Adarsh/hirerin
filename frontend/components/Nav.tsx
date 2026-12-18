import Link from "next/link";
import { Brand } from "./Brand";
import styles from "./public.module.css";

export function Nav() {
  return (
    <header className="wrap">
      <div className={styles.topnav}>
        <Brand />
        <nav aria-label="Main navigation">
          <Link className={styles.navLink} href="/#how">
            How it works
          </Link>
          <Link className={styles.navLink} href="/sample">
            Sample report
          </Link>
          <Link className={styles.navLink} href="/architecture">
            Architecture
          </Link>
          <Link className={styles.navLink} href="/privacy">
            Privacy
          </Link>
          <Link className="button quiet small" href="/signin">
            Sign in
          </Link>
          <Link className={`button small ${styles.navCreate}`} href="/signin">
            Create an interview
          </Link>
        </nav>
      </div>
    </header>
  );
}
