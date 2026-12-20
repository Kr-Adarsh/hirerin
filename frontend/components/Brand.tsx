import Link from "next/link";
import styles from "./public.module.css";

export function Brand({
  href = "/",
  label = "hireRin home",
}: {
  href?: string;
  label?: string;
}) {
  return (
    <Link className={styles.logo} href={href} aria-label={label} translate="no">
      <svg width="30" height="30" viewBox="0 0 30 30" aria-hidden="true">
        <circle cx="15" cy="15" r="15" fill="currentColor" />
        <path
          d="M8.5 13v4M11.75 10.5v9M15 8v14M18.25 10.5v9M21.5 13v4"
          stroke="#fff"
          strokeWidth="2"
          strokeLinecap="round"
        />
      </svg>
      <span>hireRin</span>
    </Link>
  );
}
