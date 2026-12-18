import Link from "next/link";
import { WorkspaceHeader } from "./WorkspaceHeader";
import { Brand } from "./Brand";

export function Nav({
  recruiter = false,
  section,
}: {
  recruiter?: boolean;
  section?: "results" | "interviews";
}) {
  if (recruiter) return <WorkspaceHeader section={section} />;
  return (
    <header className="nav">
      <Brand />
      <nav aria-label="Main navigation">
        <Link href="/architecture">Architecture</Link>
        <Link href="/sample">Sample assessment</Link>
        <Link
          className="button small"
          href={recruiter ? "/dashboard" : "/signin"}
        >
          {recruiter ? "Workspace" : "Get started"} <span aria-hidden>↗</span>
        </Link>
      </nav>
    </header>
  );
}
