import { useState } from "react";
import { login } from "../api";
import nhaLogo from "../assets/logos/nha.svg";
import abdmLogo from "../assets/logos/abdm.png";

export default function Login({
  onLogin,
}: {
  onLogin: (token: string, role: string, username: string) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await login(username, password);
      onLogin(res.access_token, res.role, res.username);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex h-full items-center justify-center bg-bg px-4">
      <div className="w-full max-w-sm animate-in">
        {/* Brand mark */}
        <div className="mb-6 text-center">
          <div className="mx-auto mb-4 flex w-fit items-center gap-3.5">
            <img src={nhaLogo} alt="National Health Authority" className="h-10 w-auto" />
            <span className="h-9 w-px bg-line" aria-hidden />
            <img src={abdmLogo} alt="Ayushman Bharat Digital Mission" className="h-11 w-auto" />
          </div>
          <h1 className="text-xl font-semibold text-ink">NHA Analytics Co-Pilot</h1>
          <p className="mt-1 text-sm text-ink-muted">
            Ask ABDM digital-adoption data in natural language.
          </p>
        </div>

        <form
          onSubmit={submit}
          className="rounded-xl border border-line bg-surface p-6 shadow-pop"
        >
          <label className="mb-1 block text-sm font-medium text-ink">Username</label>
          <input
            className="mb-4 w-full rounded-lg border border-line-strong bg-surface px-3 py-2.5 text-[15px] outline-none transition focus:border-brand focus:ring-2 focus:ring-brand/20"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoFocus
          />
          <label className="mb-1 block text-sm font-medium text-ink">Password</label>
          <input
            type="password"
            className="mb-5 w-full rounded-lg border border-line-strong bg-surface px-3 py-2.5 text-[15px] outline-none transition focus:border-brand focus:ring-2 focus:ring-brand/20"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {error && (
            <div className="mb-4 rounded border border-danger-border bg-danger-bg px-3 py-2 text-sm text-danger">
              {error}
            </div>
          )}
          <button
            type="submit"
            disabled={busy}
            className="w-full rounded bg-brand py-2.5 text-sm font-semibold text-white shadow-soft transition hover:bg-brand-dark disabled:opacity-60"
          >
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </div>
    </div>
  );
}
