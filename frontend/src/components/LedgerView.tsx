import { useEffect, useMemo, useState } from "react";
import { CheckCircle2, Search, X } from "lucide-react";
import { fetchTransactions } from "../api";
import { formatMajor, formatMinor, monthDateBounds, monthLabel, parseDecimal } from "../format";
import type { LedgerFilters } from "../router";
import type { Account, Currency, Transaction } from "../types";

interface LedgerViewProps {
  currency: Currency;
  accounts: Account[];
  filters: LedgerFilters;
  onChangeFilters: (next: LedgerFilters, replaceHistory?: boolean) => void;
  onSelectTransaction: (tx: Transaction) => void;
  refreshKey: number;
}

const PAGE_SIZE = 100;

export function LedgerView({
  currency,
  accounts,
  filters,
  onChangeFilters,
  onSelectTransaction,
  refreshKey,
}: LedgerViewProps) {
  const [searchInput, setSearchInput] = useState(filters.q);

  const [rows, setRows] = useState<Transaction[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setSearchInput(filters.q);
  }, [filters.q]);

  useEffect(() => {
    const trimmed = searchInput.trim();
    if (trimmed === filters.q) return;
    const id = window.setTimeout(() => {
      onChangeFilters({ ...filters, q: trimmed }, true);
    }, 250);
    return () => window.clearTimeout(id);
  }, [searchInput, filters, onChangeFilters]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    const bounds = filters.month ? monthDateBounds(filters.month) : null;
    fetchTransactions({
      account_id: filters.account || undefined,
      spender: filters.spender || undefined,
      verification_status: filters.status || undefined,
      include_excluded: !filters.hideTransfers,
      start_date: bounds?.start,
      end_date: bounds?.end,
      search: filters.q || undefined,
      limit: PAGE_SIZE,
      offset: 0,
    })
      .then((data) => {
        if (cancelled) return;
        setRows(data);
        setHasMore(data.length === PAGE_SIZE);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [filters.account, filters.spender, filters.status, filters.hideTransfers, filters.month, filters.q, refreshKey]);

  const spenderOptions = useMemo(() => {
    const names = new Set<string>();
    for (const a of accounts) {
      if (a.default_spender) names.add(a.default_spender);
      for (const raw of a.observed_raw_spenders || []) {
        const mapped = a.spender_aliases?.[raw]?.trim();
        names.add(mapped || raw);
      }
      for (const mapped of Object.values(a.spender_aliases || {})) {
        if (mapped.trim()) names.add(mapped.trim());
      }
    }
    return Array.from(names).sort((a, b) => a.localeCompare(b));
  }, [accounts]);

  async function loadMore() {
    setLoadingMore(true);
    try {
      const bounds = filters.month ? monthDateBounds(filters.month) : null;
      const more = await fetchTransactions({
        account_id: filters.account || undefined,
        spender: filters.spender || undefined,
        verification_status: filters.status || undefined,
        include_excluded: !filters.hideTransfers,
        start_date: bounds?.start,
        end_date: bounds?.end,
        search: filters.q || undefined,
        limit: PAGE_SIZE,
        offset: rows.length,
      });
      setRows((prev) => [...prev, ...more]);
      setHasMore(more.length === PAGE_SIZE);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <div className="space-y-3">
      {/* Filter Bar */}
      <div className="p-3 rounded-xl bg-[#121621] border border-[#1E2534] space-y-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[180px]">
            <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search..."
              className="w-full pl-8 pr-3 py-1.5 rounded-lg text-xs bg-[#0C0F17] border border-[#263042] text-slate-100 placeholder:text-slate-500 outline-none focus:border-emerald-500/70"
            />
          </div>

          <select
            value={filters.account}
            onChange={(e) => onChangeFilters({ ...filters, account: e.target.value }, true)}
            className="px-2.5 py-1.5 rounded-lg text-xs bg-[#0C0F17] border border-[#263042] text-slate-200 outline-none focus:border-emerald-500/70"
          >
            <option value="">All Accounts</option>
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.display_name}
              </option>
            ))}
          </select>

          {spenderOptions.length > 0 && (
            <select
              value={filters.spender}
              onChange={(e) => onChangeFilters({ ...filters, spender: e.target.value }, true)}
              className="px-2.5 py-1.5 rounded-lg text-xs bg-[#0C0F17] border border-[#263042] text-slate-200 outline-none focus:border-emerald-500/70"
            >
              <option value="">All Spenders</option>
              {spenderOptions.map((sp) => (
                <option key={sp} value={sp}>
                  {sp}
                </option>
              ))}
              <option value="__untagged__">Untagged</option>
            </select>
          )}

          <div className="inline-flex rounded-lg p-0.5 bg-[#0C0F17] border border-[#263042] text-xs">
            {(
              [
                ["", "All"],
                ["verified", "Verified"],
                ["provisional", "Provisional"],
              ] as const
            ).map(([val, label]) => (
              <button
                key={label}
                onClick={() => onChangeFilters({ ...filters, status: val }, true)}
                className={`px-2.5 py-1 rounded-md font-medium transition ${
                  filters.status === val ? "bg-[#1E293B] text-slate-50" : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-2">
            <label className="inline-flex items-center gap-1.5 text-slate-400 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={filters.hideTransfers}
                onChange={(e) => onChangeFilters({ ...filters, hideTransfers: e.target.checked }, true)}
                className="accent-emerald-500 rounded"
              />
              Hide transfers
            </label>
            {filters.month && (
              <button
                onClick={() => onChangeFilters({ ...filters, month: "" }, true)}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
              >
                {monthLabel(filters.month)}
                <X className="w-3 h-3" />
              </button>
            )}
          </div>
          <span className="font-mono text-slate-500">
            {loading ? "..." : `${rows.length}${hasMore ? "+" : ""}`}
          </span>
        </div>
      </div>

      {error && (
        <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Ledger List */}
      <div className="rounded-xl overflow-hidden bg-[#121621] border border-[#1E2534]">
        {loading ? (
          <div className="p-8 text-center text-xs text-slate-500">Loading...</div>
        ) : rows.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">No matches</div>
        ) : (
          <div className="divide-y divide-[#1C2333]">
            {rows.map((t) => {
              const converted = currency === "JPY" ? t.amount_jpy : t.amount_usd;
              const isExcluded = t.excluded_from_cashflow;
              return (
                <button
                  key={t.id}
                  onClick={() => onSelectTransaction(t)}
                  className="w-full text-left flex items-center justify-between gap-3 px-4 py-2.5 hover:bg-white/[0.03] transition"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      {t.verification_status === "verified" ? (
                        <CheckCircle2 className="w-3 h-3 text-emerald-400 shrink-0" />
                      ) : (
                        <span className="w-1.5 h-1.5 rounded-full bg-amber-400 shrink-0 mx-[3px]" />
                      )}
                      <span className="text-xs font-medium text-slate-100 truncate">{t.merchant}</span>
                      {t.spender && (
                        <span className="text-xs px-1.5 py-0.5 rounded-md bg-violet-500/10 text-violet-300 border border-violet-500/20 shrink-0">
                          {t.spender}
                        </span>
                      )}
                      {t.category_name && (
                        <span className="text-xs px-1.5 py-0.5 rounded-md bg-sky-500/10 text-sky-300 border border-sky-500/20 shrink-0">
                          {t.category_name}
                        </span>
                      )}
                      {t.status === "pending" && (
                        <span className="text-xs px-1.5 py-0.5 rounded-md bg-amber-500/15 text-amber-300 shrink-0">
                          Pending
                        </span>
                      )}
                      {(t.kind === "cc_payment" || t.kind === "transfer") && (
                        <span className="text-xs px-1.5 py-0.5 rounded-md bg-[#1E293B] text-slate-400 shrink-0">
                          {t.kind === "cc_payment" ? "CC" : "Transfer"}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2 text-xs text-slate-500 mt-0.5 pl-5">
                      <span className="font-mono text-slate-400">{t.transacted_date}</span>
                      <span>·</span>
                      <span className="truncate">{t.account_name}</span>
                    </div>
                  </div>
                  <div className="text-right font-mono tabular-nums shrink-0">
                    <div
                      className={`text-xs font-semibold ${
                        isExcluded ? "text-slate-500" : t.amount_minor > 0 ? "text-emerald-400" : "text-slate-50"
                      }`}
                    >
                      {formatMinor(t.amount_minor, t.currency, true)}
                    </div>
                    {t.currency !== currency && converted !== null && (
                      <div className="text-xs text-slate-500">
                        {formatMajor(parseDecimal(converted), currency, true)}
                      </div>
                    )}
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {hasMore && (
        <div className="flex justify-center pt-1">
          <button
            onClick={loadMore}
            disabled={loadingMore}
            className="px-4 py-2 rounded-lg text-xs font-medium bg-[#121621] border border-[#263042] text-slate-200 hover:bg-[#182030] disabled:opacity-50"
          >
            {loadingMore ? "Loading..." : "Load more"}
          </button>
        </div>
      )}
    </div>
  );
}
