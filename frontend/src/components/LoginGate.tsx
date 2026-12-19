import { type FormEvent, useState } from "react";
import { Lock } from "lucide-react";
import { loginWithPassword } from "../api";

interface LoginGateProps {
  onUnlocked: () => void;
}

export function LoginGate({ onUnlocked }: LoginGateProps) {
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!password || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await loginWithPassword(password);
      setPassword("");
      onUnlocked();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Invalid password");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="min-h-dvh flex items-center justify-center bg-[#0B0D12] text-[#F8FAFC] p-4">
      <form
        onSubmit={handleSubmit}
        className="w-full max-w-xs p-6 rounded-2xl bg-[#121621] border border-[#1E2534] shadow-2xl space-y-4"
      >
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-lg flex items-center justify-center font-bold text-xs font-mono bg-emerald-500 text-[#04130D]">
            ¥$
          </div>
          <span className="font-semibold text-base tracking-tight text-slate-50">Cashflow</span>
        </div>

        <div className="space-y-2">
          <div className="relative">
            <Lock className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="password"
              autoFocus
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Password"
              className="w-full pl-9 pr-3 py-2 rounded-lg text-sm bg-[#0C0F17] border border-[#263042] text-slate-100 placeholder:text-slate-500 outline-none focus:border-emerald-500/70"
            />
          </div>

          {error && <div className="text-xs text-rose-400">{error}</div>}
        </div>

        <button
          type="submit"
          disabled={submitting || !password}
          className="w-full py-2 rounded-lg text-xs font-semibold bg-emerald-500 text-[#04130D] hover:bg-emerald-400 disabled:opacity-40 transition"
        >
          {submitting ? "Unlocking..." : "Unlock"}
        </button>
      </form>
    </div>
  );
}
