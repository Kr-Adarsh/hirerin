"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  type FormEvent,
  type KeyboardEvent,
  useEffect,
  useRef,
  useState,
} from "react";
import { api } from "@/lib/api";
import styles from "./workspace.module.css";
import { Brand } from "./Brand";

type Account = {
  id?: string;
  name: string;
  email: string;
};

export function WorkspaceHeader({
  section,
}: {
  section?: "results" | "interviews";
}) {
  const pathname = usePathname();
  const active =
    section ||
    (pathname.startsWith("/interviews/")
      ? "interviews"
      : pathname.startsWith("/architecture")
        ? "architecture"
        : "results");
  const [account, setAccount] = useState<Account | null>(null);
  const [error, setError] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const [editingProfile, setEditingProfile] = useState(false);
  const [nameInput, setNameInput] = useState("");
  const [profileError, setProfileError] = useState("");
  const [saving, setSaving] = useState(false);
  const detailsRef = useRef<HTMLDetailsElement>(null);
  const nameInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    api<Account>("/auth/me", "GET", undefined, undefined, controller.signal)
      .then(setAccount)
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (editingProfile) {
      nameInputRef.current?.focus();
    }
  }, [editingProfile]);

  useEffect(() => {
    if (!menuOpen) return;
    function handleOutsideClick(e: MouseEvent) {
      if (
        !saving &&
        detailsRef.current &&
        !detailsRef.current.contains(e.target as Node)
      ) {
        detailsRef.current.open = false;
      }
    }
    document.addEventListener("mousedown", handleOutsideClick);
    return () => document.removeEventListener("mousedown", handleOutsideClick);
  }, [menuOpen, saving]);

  function openProfileEdit() {
    if (!account) return;
    setNameInput(account.name);
    setProfileError("");
    setEditingProfile(true);
  }

  function cancelProfileEdit() {
    if (saving) return;
    setEditingProfile(false);
    setProfileError("");
    setNameInput(account?.name ?? "");
  }

  function handleKeyDown(e: KeyboardEvent<HTMLDetailsElement>) {
    if (e.key !== "Escape" || saving) return;
    e.preventDefault();
    if (editingProfile) {
      cancelProfileEdit();
      return;
    }
    if (detailsRef.current) {
      detailsRef.current.open = false;
    }
  }

  async function saveProfile(e: FormEvent) {
    e.preventDefault();
    const trimmed = nameInput.trim();
    if (!trimmed) {
      setProfileError("Name is required.");
      return;
    }
    setSaving(true);
    setProfileError("");
    try {
      const updated = await api<Account>("/auth/me", "PATCH", {
        name: trimmed,
      });
      setAccount(updated);
      setEditingProfile(false);
    } catch (err) {
      setProfileError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function logout() {
    try {
      await api("/auth/logout", "POST");
      location.assign("/signin");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <aside className={styles.header} aria-label="Recruiter workspace">
      <div className={styles.headerInner}>
        <Brand href="/dashboard" label="hireRin workspace" />
        <nav className={styles.tabs} aria-label="Workspace">
          <Link
            href="/dashboard"
            aria-current={active === "results" ? "page" : undefined}
          >
            <svg viewBox="0 0 24 24" aria-hidden>
              <circle cx="9" cy="8" r="3" />
              <path d="M3 20c0-7 12-7 12 0M17 5a3 3 0 0 1 0 6M18 14c2 1 3 3 3 6" />
            </svg>
            Results
          </Link>
          <Link
            href="/dashboard?view=interviews"
            aria-current={active === "interviews" ? "page" : undefined}
          >
            <svg viewBox="0 0 24 24" aria-hidden>
              <path d="M5 5h14M5 12h14M5 19h9" />
            </svg>
            Interviews
          </Link>
          <Link
            href="/architecture"
            aria-current={active === "architecture" ? "page" : undefined}
          >
            <svg viewBox="0 0 24 24" aria-hidden>
              <rect x="3" y="4" width="7" height="6" rx="1.5" />
              <rect x="14" y="4" width="7" height="6" rx="1.5" />
              <rect x="8.5" y="14" width="7" height="6" rx="1.5" />
              <path d="M6.5 10v2h11v-2M12 12v2" />
            </svg>
            Architecture
          </Link>
        </nav>
        <details
          ref={detailsRef}
          className={styles.account}
          onToggle={(e) => {
            const isOpen = e.currentTarget.open;
            setMenuOpen(isOpen);
            if (!isOpen) {
              setEditingProfile(false);
              setProfileError("");
            }
          }}
          onKeyDown={handleKeyDown}
        >
          <summary aria-label="Account menu">
            <span className={styles.accountAvatar} aria-hidden>
              {account?.name.slice(0, 1) || "A"}
            </span>
            <span>Account</span>
            <span aria-hidden>⌄</span>
          </summary>
          <div className={styles.menu}>
            {account && (
              <div className={styles.accountInfo}>
                <strong>{account.name}</strong>
                <small>{account.email}</small>
              </div>
            )}
            {editingProfile ? (
              <form className={styles.profileForm} onSubmit={saveProfile}>
                <div className={styles.profileField}>
                  <label htmlFor="account-email">Email</label>
                  <input
                    id="account-email"
                    type="email"
                    value={account?.email ?? ""}
                    disabled
                    readOnly
                  />
                </div>
                <div className={styles.profileField}>
                  <label htmlFor="account-name">Name</label>
                  <input
                    id="account-name"
                    ref={nameInputRef}
                    type="text"
                    value={nameInput}
                    onChange={(e) => setNameInput(e.target.value)}
                    disabled={saving}
                    required
                    autoComplete="name"
                    maxLength={120}
                  />
                </div>
                {profileError && (
                  <p className={styles.profileError} role="alert">
                    {profileError}
                  </p>
                )}
                <div className={styles.profileActions}>
                  <button
                    type="submit"
                    className={styles.profileSave}
                    disabled={saving}
                  >
                    {saving ? "Saving…" : "Save"}
                  </button>
                  <button
                    type="button"
                    className={styles.profileCancel}
                    onClick={cancelProfileEdit}
                    disabled={saving}
                  >
                    Cancel
                  </button>
                </div>
              </form>
            ) : (
              <>
                <button
                  type="button"
                  onClick={openProfileEdit}
                  disabled={!account}
                >
                  Profile
                </button>
                <Link href="/sample">Example assessment</Link>
                <Link href="/architecture">How hireRin works</Link>
                <button type="button" onClick={logout}>
                  Sign out
                </button>
                {error && (
                  <p className={styles.profileError} role="alert">
                    {error}
                  </p>
                )}
              </>
            )}
          </div>
        </details>
      </div>
    </aside>
  );
}
