import Link from "next/link";
import styles from "./public.module.css";

export function PublicFooter() {
  return (
    <footer className={`wrap ${styles.footer}`}>
      <div className={styles.footerInner}>
        <span>hirerin. Built to listen.</span>
        <nav aria-label="Footer">
          <Link href="/architecture">Architecture</Link>
          <Link href="/sample">Sample report</Link>
          <Link href="/privacy">Privacy and retention</Link>
        </nav>
      </div>
    </footer>
  );
}
