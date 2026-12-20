import { type MouseEvent, useCallback, useEffect, useState } from "react";
import { FileUp, LayoutDashboard, ListOrdered, LogOut, RefreshCw } from "lucide-react";
import {
  ApiError,
  fetchAccounts,
  fetchAuthStatus,
  fetchMissingStatements,
  fetchMonthlyCashflow,
  fetchStatements,
  fetchSyncStatus,
  fetchTransactions,
  logoutSession,
} from "./api";
import { LedgerView } from "./components/LedgerView";
import { LoginGate } from "./components/LoginGate";
import { OverviewView } from "./components/OverviewView";
import { StatementsSyncView } from "./components/StatementsSyncView";
import { TransactionDetailModal } from "./components/TransactionDetailModal";
import { buildPath, type LedgerFilters, navigateTo, parseLocation, type RouteState, type TabId } from "./router";
import type {
  Account,
  Currency,
  MissingStatementsResponse,
  MonthlyCashflowResponse,
  StatementRecord,
  SyncStatus,
  Transaction,
} from "./types";

export default function App() {
  const [route, setRoute] = useState<RouteState>(() => parseLocation());
  const [currency, setCurrency] = useState<Currency>(() => {
    const saved = localStorage.getItem("cashflow.currency");
    return saved === "USD" ? "USD" : "JPY";
  });
  const [selectedTx, setSelectedTx] = useState<Transaction | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const [authChecked, setAuthChecked] = useState(false);
  const [authEnabled, setAuthEnabled] = useState(false);
  const [authenticated, setAuthenticated] = useState(false);

  const [accounts, setAccounts] = useState<Account[]>([]);
  const [cashflow, setCashflow] = useState<MonthlyCashflowResponse | null>(null);
  const [statements, setStatements] = useState<StatementRecord[]>([]);
  const [missing, setMissing] = useState<MissingStatementsResponse | null>(null);
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [recentTransactions, setRecentTransactions] = useState<Transaction[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    const onPopState = () => {
      setSelectedTx(null);
      setRoute(parseLocation());
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const go = useCallback((nextTab: TabId, ledger?: Partial<LedgerFilters>, replace = false) => {
    const nextLedger: LedgerFilters = {
      account: ledger?.account ?? "",
      spender: ledger?.spender ?? "",
      month: ledger?.month ?? "",
      status: ledger?.status ?? "",
      hideTransfers: ledger?.hideTransfers ?? false,
      q: ledger?.q ?? "",
    };
    const url = buildPath(nextTab, nextTab === "ledger" ? nextLedger : undefined);
    navigateTo(url, replace);
    setRoute({ tab: nextTab, ledger: nextLedger });
  }, []);

  const handleLinkClick = (nextTab: TabId) => (e: MouseEvent<HTMLAnchorElement>) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    go(nextTab, nextTab === "ledger" ? route.ledger : undefined, false);
  };

  const handleChangeLedgerFilters = useCallback(
    (next: LedgerFilters, replaceHistory = true) => {
      go("ledger", next, replaceHistory);
    },
    [go]
  );

  useEffect(() => {
    fetchAuthStatus()
      .then((st) => {
        setAuthEnabled(st.auth_enabled);
        setAuthenticated(st.authenticated);
      })
      .catch(() => {
        setAuthEnabled(false);
        setAuthenticated(true);
      })
      .finally(() => setAuthChecked(true));
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [accts, cf, stmts, miss, status, recent] = await Promise.all([
        fetchAccounts(),
        fetchMonthlyCashflow(),
        fetchStatements(),
        fetchMissingStatements(),
        fetchSyncStatus(),
        fetchTransactions({ limit: 8 }),
      ]);
      setAccounts(accts);
      setCashflow(cf);
      setStatements(stmts);
      setMissing(miss);
      setSyncStatus(status);
      setRecentTransactions(recent);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAuthEnabled(true);
        setAuthenticated(false);
        return;
      }
      setLoadError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!authChecked || !authenticated) return;
    void loadAll();
  }, [authChecked, authenticated, loadAll, refreshKey]);

  async function handleLogout() {
    await logoutSession().catch(() => undefined);
    setAuthenticated(false);
    setSelectedTx(null);
  }

  function handleCurrency(c: Currency) {
    setCurrency(c);
    localStorage.setItem("cashflow.currency", c);
  }

  if (!authChecked) {
    return <div className="min-h-dvh bg-[#0B0D12]" />;
  }

  if (authEnabled && !authenticated) {
    return <LoginGate onUnlocked={() => setAuthenticated(true)} />;
  }

  const triggerReload = () => setRefreshKey((k) => k + 1);
  const missingCount = missing?.action_needed.length ?? 0;

  const navItems: Array<{
    id: TabId;
    href: string;
    label: string;
    icon: typeof LayoutDashboard;
    badge?: number;
  }> = [
    { id: "overview", href: "/", label: "Overview", icon: LayoutDashboard },
    { id: "ledger", href: "/ledger", label: "Ledger", icon: ListOrdered },
    { id: "statements", href: "/statements", label: "Statements", icon: FileUp, badge: missingCount },
  ];

  const mfOk = syncStatus?.moneyforward_collector.reachable && syncStatus?.moneyforward_collector.has_session;
  const sfOk = syncStatus?.simplefin_configured;

  return (
    <div className="min-h-dvh flex flex-col bg-[#0B0D12] text-[#F8FAFC]">
      {/* Top Bar */}
      <header className="sticky top-0 z-20 flex items-center justify-between gap-2 px-4 pt-safe pb-3 border-b border-[#1E2430] bg-[#0F1219]">
        <a href="/" onClick={handleLinkClick("overview")} className="flex items-center gap-2.5 min-w-0">
          <div className="w-7 h-7 rounded-lg flex items-center justify-center font-bold text-xs font-mono bg-emerald-500 text-[#04130D] shrink-0">
            ¥$
          </div>
          <span className="font-semibold text-sm tracking-tight text-slate-50">Cashflow</span>
        </a>

        <div className="flex items-center gap-2">
          <button
            onClick={triggerReload}
            title="Reload"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-[#181E2A] transition"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin text-emerald-400" : ""}`} />
          </button>

          {authEnabled && (
            <button
              onClick={() => void handleLogout()}
              title="Lock"
              className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-[#181E2A] transition"
            >
              <LogOut className="w-4 h-4" />
            </button>
          )}

          <div className="inline-flex rounded-lg p-0.5 text-xs font-mono bg-[#181E2A] border border-[#263042]">
            <button
              onClick={() => handleCurrency("JPY")}
              className={`px-2.5 py-1 rounded-md transition ${
                currency === "JPY" ? "bg-emerald-500 text-[#04130D] font-semibold" : "text-slate-400 hover:text-slate-200"
              }`}
            >
              JPY
            </button>
            <button
              onClick={() => handleCurrency("USD")}
              className={`px-2.5 py-1 rounded-md transition ${
                currency === "USD" ? "bg-emerald-500 text-[#04130D] font-semibold" : "text-slate-400 hover:text-slate-200"
              }`}
            >
              USD
            </button>
          </div>
        </div>
      </header>

      {/* Main Content Shell */}
      <div className="flex-1 flex min-h-0">
        {/* Desktop Left Rail */}
        <aside className="hidden md:flex w-52 shrink-0 border-r border-[#1E2430] bg-[#0D1017] p-3 flex-col justify-between">
          <nav className="space-y-1">
            {navItems.map((item) => {
              const Icon = item.icon;
              const active = route.tab === item.id;
              return (
                <a
                  key={item.id}
                  href={item.href}
                  onClick={handleLinkClick(item.id)}
                  className={`w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg text-xs font-medium transition ${
                    active
                      ? "bg-[#182030] text-slate-50 border border-[#2A3548]"
                      : "text-slate-400 hover:text-slate-200 hover:bg-white/[0.02] border border-transparent"
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Icon className={`w-4 h-4 ${active ? "text-emerald-400" : "text-slate-500"}`} />
                    {item.label}
                  </span>
                  {item.badge !== undefined && item.badge > 0 && (
                    <span className="font-mono text-xs px-1.5 py-0.5 rounded-md bg-amber-500/20 text-amber-300 border border-amber-500/30">
                      {item.badge}
                    </span>
                  )}
                </a>
              );
            })}
          </nav>

          {/* Sync Status */}
          <div className="p-3 rounded-xl bg-[#121722] border border-[#1E2430] text-xs space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="text-slate-400">Money Forward</span>
              <span className={mfOk ? "text-emerald-400" : "text-amber-400"}>{mfOk ? "●" : "○"}</span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-400">SimpleFIN</span>
              <span className={sfOk ? "text-emerald-400" : "text-amber-400"}>{sfOk ? "●" : "○"}</span>
            </div>
          </div>
        </aside>

        {/* Active View */}
        <main className="flex-1 min-w-0 p-4 pb-24 md:pb-8 max-w-6xl mx-auto w-full">
          {loadError && (
            <div className="mb-4 p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300">
              {loadError}
            </div>
          )}

          {route.tab === "overview" && (
            <OverviewView
              currency={currency}
              accounts={accounts}
              cashflow={cashflow}
              statements={statements}
              missing={missing}
              missingCount={missingCount}
              recentTransactions={recentTransactions}
              onSelectMonth={(yyyyMm) => go("ledger", { month: yyyyMm })}
              onSelectTransaction={setSelectedTx}
              onGoLedger={() => go("ledger")}
              onGoStatements={() => go("statements")}
            />
          )}

          {route.tab === "ledger" && (
            <LedgerView
              currency={currency}
              accounts={accounts}
              filters={route.ledger}
              onChangeFilters={handleChangeLedgerFilters}
              onSelectTransaction={setSelectedTx}
              refreshKey={refreshKey}
            />
          )}

          {route.tab === "statements" && (
            <StatementsSyncView
              accounts={accounts}
              syncStatus={syncStatus}
              missing={missing}
              onInspectSlice={(accountId, yyyyMm) => go("ledger", { account: accountId, month: yyyyMm })}
              onDataChanged={triggerReload}
            />
          )}
        </main>
      </div>

      {/* Transaction Detail Modal */}
      <TransactionDetailModal
        transaction={selectedTx}
        currency={currency}
        onClose={() => setSelectedTx(null)}
      />

      {/* Mobile PWA Bottom Tab Bar */}
      <nav className="md:hidden fixed bottom-0 inset-x-0 z-20 grid grid-cols-3 border-t border-[#1E2430] bg-[#0F1219]/95 backdrop-blur pb-safe">
        {navItems.map((item) => {
          const Icon = item.icon;
          const active = route.tab === item.id;
          return (
            <a
              key={item.id}
              href={item.href}
              onClick={handleLinkClick(item.id)}
              className={`relative flex flex-col items-center gap-1 pt-2.5 pb-1 text-xs font-medium ${
                active ? "text-emerald-400" : "text-slate-500"
              }`}
            >
              <span className="relative">
                <Icon className="w-4 h-4" />
                {item.badge !== undefined && item.badge > 0 && (
                  <span className="absolute -top-1.5 -right-2.5 min-w-[16px] h-4 px-1 rounded bg-amber-500 text-[#0B0D12] font-mono font-bold text-[10px] leading-4 text-center">
                    {item.badge}
                  </span>
                )}
              </span>
              <span>{item.label}</span>
            </a>
          );
        })}
      </nav>
    </div>
  );
}
