import { useEffect, useRef, useState } from "react";
import { CheckCircle2, FileUp, KeyRound, RefreshCw, ShieldAlert, UploadCloud } from "lucide-react";
import {
  claimSimpleFin,
  refreshMoneyForward,
  syncFx,
  syncMoneyForward,
  syncSimpleFin,
  updateAccountSettings,
  uploadMoneyForwardSession,
  uploadStatements,
} from "../api";
import { formatShortDateTime, monthLabel, monthShort } from "../format";
import type { Account, BulkStatementImportResponse, MissingStatementsResponse, SyncStatus } from "../types";

interface StatementsSyncViewProps {
  accounts: Account[];
  syncStatus: SyncStatus | null;
  missing: MissingStatementsResponse | null;
  onInspectSlice: (accountId: string, yyyyMm: string) => void;
  onDataChanged: () => void;
}

interface AccountDraft {
  defaultSpender: string;
  aliases: Record<string, string>;
}

export function StatementsSyncView({
  accounts,
  syncStatus,
  missing,
  onInspectSlice,
  onDataChanged,
}: StatementsSyncViewProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadResult, setUploadResult] = useState<BulkStatementImportResponse | null>(null);
  const [actionBanner, setActionBanner] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);

  const [openDrawer, setOpenDrawer] = useState<"mf" | "sf" | null>(null);
  const [sfToken, setSfToken] = useState("");
  const [mfCookieText, setMfCookieText] = useState("");
  const [accountDrafts, setAccountDrafts] = useState<Record<string, AccountDraft>>({});

  useEffect(() => {
    setAccountDrafts((prev) => {
      const next: Record<string, AccountDraft> = {};
      for (const a of accounts) {
        next[a.id] = {
          defaultSpender: a.default_spender ?? "",
          aliases: { ...(a.spender_aliases || {}) },
        };
      }
      // Keep clean reference replacement synced with latest server accounts
      void prev;
      return next;
    });
  }, [accounts]);

  function isAccountDirty(a: Account): boolean {
    const draft = accountDrafts[a.id];
    if (!draft) return false;
    if ((draft.defaultSpender.trim() || "") !== (a.default_spender ?? "")) return true;
    const rawKeys = new Set([
      ...(a.observed_raw_spenders || []),
      ...Object.keys(a.spender_aliases || {}),
      ...Object.keys(draft.aliases || {}),
    ]);
    for (const k of rawKeys) {
      const cur = (draft.aliases[k] || "").trim();
      const orig = (a.spender_aliases?.[k] || "").trim();
      if (cur !== orig) return true;
    }
    return false;
  }

  async function handleSaveAccount(a: Account) {
    const draft = accountDrafts[a.id];
    if (!draft) return;
    await runAction(`acct-${a.id}`, async () => {
      await updateAccountSettings(a.id, {
        default_spender: draft.defaultSpender.trim() || null,
        spender_aliases: draft.aliases,
      });
      return `Saved ${a.display_name}.`;
    });
  }

  async function handleFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    const files = Array.from(fileList).filter((f) => !f.name.includes(":Zone.Identifier"));
    if (files.length === 0) return;

    setUploading(true);
    setActionBanner(null);
    setUploadResult(null);
    try {
      const res = await uploadStatements(files, false);
      setUploadResult(res);
      onDataChanged();
    } catch (err) {
      setActionBanner({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  }

  async function runAction(id: string, fn: () => Promise<string>) {
    setBusyAction(id);
    setActionBanner(null);
    try {
      const msg = await fn();
      setActionBanner({ kind: "ok", text: msg });
      onDataChanged();
    } catch (err) {
      setActionBanner({ kind: "err", text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusyAction(null);
    }
  }

  async function handleClaimSimpleFin() {
    if (!sfToken.trim()) return;
    await runAction("sf-claim", async () => {
      await claimSimpleFin(sfToken.trim());
      setSfToken("");
      setOpenDrawer(null);
      return "SimpleFIN connected.";
    });
  }

  async function handleUploadMfCookies() {
    if (!mfCookieText.trim()) return;
    await runAction("mf-cookies", async () => {
      const parsed = JSON.parse(mfCookieText);
      const res = await uploadMoneyForwardSession(parsed);
      setMfCookieText("");
      setOpenDrawer(null);
      return `Saved ${res.cookie_count} cookies.`;
    });
  }

  const mf = syncStatus?.moneyforward_collector;
  const mfReady = Boolean(mf?.reachable && mf?.has_session);
  const sfReady = syncStatus?.simplefin_configured ?? false;

  const coverageAccounts = missing?.accounts ?? [];
  const matrixMonths = (missing?.all_months ?? []).slice(0, 12);
  const primaryYear = matrixMonths[0]?.split("-")[0] ?? "";

  function coverageBadge(st: string) {
    if (st === "verified") {
      return { symbol: "✓", cls: "bg-emerald-500/15 text-emerald-400 border-emerald-500/30" };
    }
    if (st === "needs_statement") {
      return { symbol: "!", cls: "bg-amber-500/15 text-amber-300 border-amber-500/35" };
    }
    if (st === "partial") {
      return { symbol: "◐", cls: "bg-sky-500/15 text-sky-300 border-sky-500/35" };
    }
    return { symbol: "◔", cls: "bg-slate-700/40 text-slate-300 border-slate-600/50" };
  }

  return (
    <div className="space-y-4">
      {actionBanner && (
        <div
          className={`p-3 rounded-xl text-xs border ${
            actionBanner.kind === "ok"
              ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
              : "bg-rose-500/10 border-rose-500/30 text-rose-300"
          }`}
        >
          {actionBanner.text}
        </div>
      )}

      {/* Compact Bulk Statement Drop Bar */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          void handleFiles(e.dataTransfer.files);
        }}
        className={`px-5 py-4 rounded-xl border-2 border-dashed flex flex-wrap items-center justify-between gap-3 transition ${
          dragging ? "border-emerald-400 bg-emerald-500/5" : "border-[#2A3548] bg-[#121621]"
        }`}
      >
        <div className="flex items-center gap-3">
          <UploadCloud className="w-5 h-5 text-emerald-400 shrink-0" />
          <span className="text-xs font-medium text-slate-200">
            {uploading ? "Importing..." : "Drop PDF / CSV statements"}
          </span>
        </div>
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept=".pdf,.csv"
          onChange={(e) => void handleFiles(e.target.files)}
          className="hidden"
        />
        <button
          disabled={uploading}
          onClick={() => fileInputRef.current?.click()}
          className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500 text-[#04130D] hover:bg-emerald-400 disabled:opacity-50 transition"
        >
          <FileUp className="w-3.5 h-3.5" />
          {uploading ? "Uploading..." : "Select Files"}
        </button>
      </div>

      {/* Upload Batch Results */}
      {uploadResult && (
        <div className="p-4 rounded-xl bg-[#121621] border border-[#1E2534] space-y-2">
          <div className="flex items-center justify-between text-xs font-medium">
            <span className="text-slate-200">
              {uploadResult.succeeded_files}/{uploadResult.total_files} imported
            </span>
            {uploadResult.failed_files > 0 && (
              <span className="text-rose-400">{uploadResult.failed_files} failed</span>
            )}
          </div>
          <div className="space-y-1.5 max-h-60 overflow-y-auto">
            {uploadResult.results.map((r) => (
              <div
                key={r.filename}
                className="flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-lg text-xs bg-[#0C0F17] border border-[#1C2333]"
              >
                <div className="min-w-0">
                  <div className="font-mono text-slate-100 truncate">{r.filename}</div>
                  {r.success ? (
                    <div className="text-slate-400 mt-0.5">
                      {r.accounts.map((a) => (
                        <span key={a.account_id} className="mr-3">
                          {a.account_name} ({a.period_start} → {a.period_end}):{" "}
                          {a.already_imported ? (
                            <span className="text-slate-500">already imported</span>
                          ) : (
                            <span className="text-emerald-400">
                              {a.tx_inserted + a.tx_matched} verified
                              {(a.tx_matched > 0 || a.tx_superseded > 0) && (
                                <span className="text-slate-400">
                                  {" "}
                                  ({a.tx_matched} matched
                                  {a.tx_inserted > 0 ? `, ${a.tx_inserted} new` : ""}
                                  {a.tx_superseded > 0 ? `, ${a.tx_superseded} replaced` : ""})
                                </span>
                              )}
                            </span>
                          )}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <div className="text-rose-400 mt-0.5">{r.error}</div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Coverage Matrix */}
      {coverageAccounts.length > 0 && matrixMonths.length > 0 && (
        <div className="p-4 rounded-xl bg-[#121621] border border-[#1E2534] space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Coverage</h2>
            <div className="flex items-center gap-3 text-xs text-slate-500">
              <span>
                <span className="text-emerald-400 font-bold">✓</span> Verified
              </span>
              <span>
                <span className="text-amber-400 font-bold">!</span> Missing
              </span>
              <span>
                <span className="text-sky-400 font-bold">◐</span> Partial
              </span>
              <span>
                <span className="text-slate-400 font-bold">◔</span> Open
              </span>
            </div>
          </div>

          {/* Mobile: Stacked per-account cards with 6-col month grid (all 12 months visible, no horizontal scroll) */}
          <div className="md:hidden space-y-2.5">
            {coverageAccounts.map((a) => (
              <div
                key={a.account_id}
                className="p-3 rounded-lg bg-[#0C0F17] border border-[#1C2333] space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-slate-100 truncate">{a.account_name}</span>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {a.months_needing_statements > 0 && (
                      <span className="text-[11px] font-mono px-1.5 py-0.5 rounded-md bg-amber-500/15 text-amber-300 border border-amber-500/30">
                        {a.months_needing_statements}
                      </span>
                    )}
                    <span className="text-[11px] font-mono text-slate-500">
                      {a.last_verified_date ?? "—"}
                    </span>
                  </div>
                </div>

                <div className="grid grid-cols-6 gap-1.5">
                  {matrixMonths.map((m) => {
                    const st = a.month_status[m];
                    const yr = m.split("-")[0];
                    const label = monthShort(m, yr !== primaryYear);
                    if (!st) {
                      return (
                        <div
                          key={m}
                          className="flex flex-col items-center justify-center py-1.5 rounded-md border border-[#181E2A] bg-[#0F1219]/60 text-slate-700"
                        >
                          <span className="text-[10px] font-mono leading-tight">{label}</span>
                          <span className="text-xs font-mono leading-tight mt-0.5">—</span>
                        </div>
                      );
                    }
                    const badge = coverageBadge(st);
                    return (
                      <button
                        key={m}
                        onClick={() => onInspectSlice(a.account_id, m)}
                        className={`flex flex-col items-center justify-center py-1.5 rounded-md border hover:brightness-125 active:scale-95 transition ${badge.cls}`}
                      >
                        <span className="text-[10px] font-mono leading-tight opacity-85">{label}</span>
                        <span className="text-xs font-bold leading-tight mt-0.5">{badge.symbol}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>

          {/* Desktop: Compact horizontal matrix table */}
          <div className="hidden md:block overflow-x-auto">
            <table className="w-full text-xs border-collapse">
              <thead>
                <tr className="border-b border-[#1E2534] text-slate-500">
                  <th className="text-left py-2 pr-4 font-medium sticky left-0 bg-[#121621]">Account</th>
                  {matrixMonths.map((m) => (
                    <th key={m} className="px-2 py-2 font-mono font-medium text-center whitespace-nowrap">
                      {monthLabel(m)}
                    </th>
                  ))}
                  <th className="text-right py-2 pl-4 font-medium whitespace-nowrap">Last</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1C2333]">
                {coverageAccounts.map((a) => (
                  <tr key={a.account_id} className="hover:bg-white/[0.02]">
                    <td className="py-2 pr-4 font-medium text-slate-200 whitespace-nowrap sticky left-0 bg-[#121621]">
                      {a.account_name}
                    </td>
                    {matrixMonths.map((m) => {
                      const st = a.month_status[m];
                      if (!st) {
                        return (
                          <td key={m} className="px-2 py-2 text-center text-slate-700 font-mono">
                            —
                          </td>
                        );
                      }
                      const badge = coverageBadge(st);

                      return (
                        <td key={m} className="px-2 py-2 text-center">
                          <button
                            onClick={() => onInspectSlice(a.account_id, m)}
                            className={`w-7 h-7 rounded-md border font-bold inline-flex items-center justify-center hover:brightness-125 transition ${badge.cls}`}
                          >
                            {badge.symbol}
                          </button>
                        </td>
                      );
                    })}
                    <td className="py-2 pl-4 text-right font-mono text-slate-500 whitespace-nowrap">
                      {a.last_verified_date ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Unified Sources Panel */}
      <div className="rounded-xl bg-[#121621] border border-[#1E2534] overflow-hidden">
        <div className="px-4 py-3 border-b border-[#1E2534] flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Sources</h2>
        </div>

        <div className="divide-y divide-[#1C2333]">
          {/* Money Forward Row */}
          <div className="px-4 py-3 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2.5 text-xs">
                <span className={`w-2 h-2 rounded-full ${mfReady ? "bg-emerald-400" : "bg-amber-400"}`} />
                <span className="font-medium text-slate-100">Money Forward</span>
                <span className="font-mono text-slate-500">JP</span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  onClick={() => setOpenDrawer(openDrawer === "mf" ? null : "mf")}
                  className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs border transition ${
                    openDrawer === "mf"
                      ? "bg-[#182030] border-[#334155] text-slate-100"
                      : "bg-[#0C0F17] border-[#263042] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  <KeyRound className="w-3 h-3" /> Cookies
                </button>
                <button
                  disabled={busyAction !== null || !mfReady}
                  onClick={() =>
                    void runAction("mf-refresh", async () => {
                      const res = await refreshMoneyForward();
                      return `Refresh triggered (${res.triggered})`;
                    })
                  }
                  className="px-2.5 py-1.5 rounded-lg text-xs bg-[#0C0F17] border border-[#263042] text-slate-300 hover:border-slate-500 disabled:opacity-40 transition"
                >
                  Refresh
                </button>
                <button
                  disabled={busyAction !== null || !mfReady}
                  onClick={() =>
                    void runAction("mf-sync", async () => {
                      const run = await syncMoneyForward(2);
                      return `Money Forward: +${run.tx_inserted}, skip ${run.tx_skipped}`;
                    })
                  }
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1E293B] border border-[#334155] text-slate-100 hover:bg-[#273549] disabled:opacity-40 transition"
                >
                  <RefreshCw className={`w-3 h-3 ${busyAction === "mf-sync" ? "animate-spin" : ""}`} />
                  Sync
                </button>
              </div>
            </div>

            {openDrawer === "mf" && (
              <div className="flex flex-col sm:flex-row gap-2 pt-1">
                <textarea
                  rows={2}
                  value={mfCookieText}
                  onChange={(e) => setMfCookieText(e.target.value)}
                  placeholder="Paste cookies JSON..."
                  className="flex-1 p-2 rounded-lg text-xs font-mono bg-[#0C0F17] border border-[#263042] text-slate-200 outline-none focus:border-emerald-500/70"
                />
                <button
                  disabled={busyAction !== null}
                  onClick={() => void handleUploadMfCookies()}
                  className="px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500 text-[#04130D] hover:bg-emerald-400 self-end sm:self-stretch shrink-0"
                >
                  Save
                </button>
              </div>
            )}
          </div>

          {/* SimpleFIN Row */}
          <div className="px-4 py-3 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2.5 text-xs">
                <span className={`w-2 h-2 rounded-full ${sfReady ? "bg-emerald-400" : "bg-amber-400"}`} />
                <span className="font-medium text-slate-100">SimpleFIN</span>
                <span className="font-mono text-slate-500">US</span>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  onClick={() => setOpenDrawer(openDrawer === "sf" ? null : "sf")}
                  className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs border transition ${
                    openDrawer === "sf"
                      ? "bg-[#182030] border-[#334155] text-slate-100"
                      : "bg-[#0C0F17] border-[#263042] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  <KeyRound className="w-3 h-3" /> Token
                </button>
                <button
                  disabled={busyAction !== null || !sfReady}
                  onClick={() =>
                    void runAction("sf-sync", async () => {
                      const run = await syncSimpleFin(45);
                      return `SimpleFIN: +${run.tx_inserted}, ~${run.tx_updated}`;
                    })
                  }
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1E293B] border border-[#334155] text-slate-100 hover:bg-[#273549] disabled:opacity-40 transition"
                >
                  <RefreshCw className={`w-3 h-3 ${busyAction === "sf-sync" ? "animate-spin" : ""}`} />
                  Sync
                </button>
              </div>
            </div>

            {openDrawer === "sf" && (
              <div className="flex flex-col sm:flex-row gap-2 pt-1">
                <input
                  value={sfToken}
                  onChange={(e) => setSfToken(e.target.value)}
                  placeholder="Paste setup token..."
                  className="flex-1 px-2.5 py-1.5 rounded-lg text-xs font-mono bg-[#0C0F17] border border-[#263042] text-slate-200 outline-none focus:border-emerald-500/70"
                />
                <button
                  disabled={busyAction !== null}
                  onClick={() => void handleClaimSimpleFin()}
                  className="px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500 text-[#04130D] hover:bg-emerald-400 shrink-0"
                >
                  Claim
                </button>
              </div>
            )}
          </div>

          {/* FX Rates Row */}
          <div className="px-4 py-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5 text-xs">
              <span className="w-2 h-2 rounded-full bg-emerald-400" />
              <span className="font-medium text-slate-100">FX Rates</span>
              <span className="font-mono text-slate-500">USD/JPY</span>
            </div>
            <button
              disabled={busyAction !== null}
              onClick={() =>
                void runAction("fx-sync", async () => {
                  const run = await syncFx();
                  return `FX: +${run.tx_inserted}, ~${run.tx_updated}`;
                })
              }
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1E293B] border border-[#334155] text-slate-100 hover:bg-[#273549] disabled:opacity-40 transition"
            >
              <RefreshCw className={`w-3 h-3 ${busyAction === "fx-sync" ? "animate-spin" : ""}`} />
              Sync
            </button>
          </div>
        </div>
      </div>

      {/* Collapsible Account Settings */}
      {accounts.length > 0 && (
        <details className="p-4 rounded-xl bg-[#121621] border border-[#1E2534] text-xs">
          <summary className="cursor-pointer font-semibold uppercase tracking-wider text-slate-400 select-none">
            Account Settings
          </summary>
          <div className="space-y-2.5 mt-3">
            {accounts.map((a) => {
              const draft = accountDrafts[a.id] ?? {
                defaultSpender: a.default_spender ?? "",
                aliases: { ...(a.spender_aliases || {}) },
              };
              const rawKeys = Array.from(
                new Set([...(a.observed_raw_spenders || []), ...Object.keys(a.spender_aliases || {})])
              ).sort();
              const dirty = isAccountDirty(a);
              const saving = busyAction === `acct-${a.id}`;

              return (
                <div
                  key={a.id}
                  className="p-3 rounded-lg bg-[#0C0F17] border border-[#1C2333] space-y-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="font-medium text-slate-100 truncate">{a.display_name}</span>
                      <span className="font-mono text-slate-500 shrink-0">{a.currency}</span>
                    </div>
                    <button
                      disabled={!dirty || busyAction !== null}
                      onClick={() => void handleSaveAccount(a)}
                      className={`px-2.5 py-1 rounded-md text-xs font-semibold transition shrink-0 ${
                        dirty
                          ? "bg-emerald-500 text-[#04130D] hover:bg-emerald-400"
                          : "bg-[#182030] text-slate-500 border border-[#263042]"
                      } disabled:opacity-50`}
                    >
                      {saving ? "Saving..." : "Save"}
                    </button>
                  </div>

                  <div className="flex flex-col sm:flex-row sm:items-center gap-1.5 sm:gap-3">
                    <label className="text-slate-400 sm:w-32 shrink-0">Default spender</label>
                    <input
                      value={draft.defaultSpender}
                      onChange={(e) =>
                        setAccountDrafts((prev) => ({
                          ...prev,
                          [a.id]: { ...draft, defaultSpender: e.target.value },
                        }))
                      }
                      placeholder="None (untagged)"
                      className="flex-1 px-2.5 py-1.5 rounded-lg text-xs bg-[#121621] border border-[#263042] text-slate-100 placeholder:text-slate-600 outline-none focus:border-emerald-500/70"
                    />
                  </div>

                  {rawKeys.length > 0 && (
                    <div className="space-y-1.5 pt-1 border-t border-[#181E2A]">
                      <div className="text-slate-500">Statement users</div>
                      {rawKeys.map((rawKey) => (
                        <div key={rawKey} className="flex items-center gap-2">
                          <span className="font-mono px-2 py-1 rounded-md bg-[#182030] border border-[#263042] text-slate-300 shrink-0">
                            {rawKey}
                          </span>
                          <span className="text-slate-600 shrink-0">→</span>
                          <input
                            value={draft.aliases[rawKey] ?? ""}
                            onChange={(e) =>
                              setAccountDrafts((prev) => ({
                                ...prev,
                                [a.id]: {
                                  ...draft,
                                  aliases: { ...draft.aliases, [rawKey]: e.target.value },
                                },
                              }))
                            }
                            placeholder={rawKey}
                            className="flex-1 min-w-0 px-2.5 py-1 rounded-lg text-xs bg-[#121621] border border-[#263042] text-slate-100 placeholder:text-slate-500 outline-none focus:border-emerald-500/70"
                          />
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </details>
      )}

      {/* Collapsible Sync Log */}
      {syncStatus && syncStatus.recent_runs.length > 0 && (
        <details className="p-4 rounded-xl bg-[#121621] border border-[#1E2534] text-xs">
          <summary className="cursor-pointer font-semibold uppercase tracking-wider text-slate-400 select-none">
            Sync Log
          </summary>
          <div className="divide-y divide-[#1C2333] mt-3">
            {syncStatus.recent_runs.slice(0, 8).map((r) => (
              <div key={r.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <div className="flex items-center gap-2">
                  {r.status === "success" ? (
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" />
                  ) : (
                    <ShieldAlert className="w-3.5 h-3.5 text-amber-400" />
                  )}
                  <span className="font-mono text-slate-200">{r.provider}</span>
                  <span className="text-slate-500 font-mono">{formatShortDateTime(r.started_at)}</span>
                </div>
                <div className="font-mono text-slate-500">
                  +{r.tx_inserted} · ~{r.tx_updated} · skip {r.tx_skipped}
                  {r.error_summary && <span className="text-rose-400 ml-2">{r.error_summary}</span>}
                </div>
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}
