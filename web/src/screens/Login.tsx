import { useState } from "react";
import type { Role } from "../api/types";
import { errorMessage } from "../api/client";
import { ErrorBanner } from "../components/basics";
import { ROLE_LABEL, describeRole } from "../lib/format";

export function LoginScreen({
  roles,
  initialName,
  modelNotice,
  onLogin,
}: {
  roles: Record<string, string>;
  initialName: string | null;
  modelNotice: string | null;
  onLogin: (name: string, role: Role) => Promise<void>;
}) {
  const [name, setName] = useState(initialName ?? "");
  const [role, setRole] = useState<Role | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = name.trim().length > 0 && role !== null;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!ready || !role) return;
    setBusy(true);
    setError(null);
    try {
      await onLogin(name.trim(), role);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <form onSubmit={(e) => void submit(e)} className="login-card">
        <h1>Lumenkin Analyst</h1>
        <p className="lede">
          Ask business questions and get answers computed from the warehouse. Pick who you are for
          this demo: the role decides which data exists for you.
        </p>
        {modelNotice && (
          <p className="banner tone-info" role="note">
            {modelNotice}
          </p>
        )}
        <label htmlFor="name" className="field-label">
          Your name
        </label>
        <input
          id="name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={60}
          autoFocus
          autoComplete="off"
          placeholder="Dana"
        />
        <fieldset className="role-cards">
          <legend className="field-label">Role</legend>
          {(Object.keys(roles) as Role[]).map((r) => (
            <label key={r} className={`role-card role-${r} ${role === r ? "on" : ""}`}>
              <input
                type="radio"
                name="role"
                value={r}
                checked={role === r}
                onChange={() => setRole(r)}
              />
              <span className="role-card-title">{ROLE_LABEL[r] ?? r}</span>
              <span className="role-card-desc">{describeRole(roles[r] ?? "")}</span>
            </label>
          ))}
        </fieldset>
        {error && <ErrorBanner>{error}</ErrorBanner>}
        <button type="submit" className="btn btn-primary" disabled={!ready || busy}>
          {busy ? "Signing in" : "Continue"}
        </button>
      </form>
    </main>
  );
}
