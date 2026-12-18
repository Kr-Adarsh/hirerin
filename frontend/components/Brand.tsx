import Link from "next/link";

export function Brand({
  href = "/",
  label = "HireRin home",
}: {
  href?: string;
  label?: string;
}) {
  return (
    <Link className="wordmark" href={href} aria-label={label} translate="no">
      <span className="brand-icon" aria-hidden>
        R
      </span>
      <span>
        hire<strong>Rin</strong>
      </span>
    </Link>
  );
}
