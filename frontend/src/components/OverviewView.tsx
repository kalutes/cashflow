import { ArrowRight, CheckCircle2 } from "lucide-react";
import { formatMajor, formatMinor, formatShortDateTime, monthLabel, parseDecimal } from "../format";
import type {
  Account,
  Currency,
  MissingStatementsResponse,
  MonthlyCashflowResponse,
  StatementRecord,
  Transaction,
} from "../types";

interface OverviewViewProps {
  currency: Currency;
  accounts: Account[];
  cashflow: MonthlyCashflowResponse | null;
  statements: StatementRecord[];
  missing: MissingStatementsResponse | null;
  missingCount: number;
  recentTransactions: Transaction[];
  onSelectMonth: (yyyyMm: string) => void;
  onSelectTransaction: (tx: Transaction) => void;
  onGoLedger: () => void;
  onGoStatements: () => void;
}

export function OverviewView({
  currency,
  accounts,
  cashflow,
  statements,
  missing,
  missingCount,
  recentTransactions,
  onSelectMonth,
  onSelectTransaction,
  onGoLedger,
  onGoStatements,
}: OverviewViewProps) {
  const bankAccounts = accounts.filter((a) => a.account_type !== "credit_card");

  const totalBankDisplay = bankAccounts.reduce((sum, acct) => {
    const converted = currency === "JPY" ? acct.latest_balance_jpy : acct.latest_balance_usd;
    if (converted !== null) return sum + parseDecimal(converted);
    if (acct.latest_balance_minor !== null && acct.currency === currency) {
      return sum + (currency === "USD" ? acct.latest_balance_minor / 100 : acct.latest_balance_minor);
    }
    return sum;
  }, 0);

  const unifiedMonths = cashflow?.by_month_unified ?? [];
  const chartMonths = unifiedMonths.slice(-12).reverse();
  const latestMonth = unifiedMonths.length > 0 ? unifiedMonths[unifiedMonths.length - 1] : null;

  const latestInc = latestMonth ? parseDecimal(currency === "JPY" ? latestMonth.income_jpy : latestMonth.income_usd) : 0;
  const latestExp = latestMonth ? parseDecimal(currency === "JPY" ? latestMonth.expense_jpy : latestMonth.expense_usd) : 0;
  const latestNet = latestMonth ? parseDecimal(currency === "JPY" ? latestMonth.net_jpy : latestMonth.net_usd) : 0;

  // A month is fully verified only when every active account with status in that month is verified
  // and it is not the current open month.
  const verifiedMonthSet = new Set<string>();
  if (missing && missing.accounts.length > 0) {
    for (const m of missing.all_months) {
      if (m === missing.current_month) continue;
      const statuses = missing.accounts.map((a) => a.month_status[m]).filter(Boolean);
      if (statuses.length > 0 && statuses.every((st) => st === "verified")) {
        verifiedMonthSet.add(m);
      }
    }
  }

  const maxBarMagnitude = Math.max(
    1,
    ...chartMonths.map((m) => {
      const inc = Math.abs(parseDecimal(currency === "JPY" ? m.income_jpy : m.income_usd));
      const exp = Math.abs(parseDecimal(currency === "JPY" ? m.expense_jpy : m.expense_usd));
      return Math.max(inc, exp);
    })
  );

  return (
    <div className="space-y-4">
      {/* KPI Row */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div className="p-4 rounded-xl bg-[#121621] border border-[#1E2534]">
          <div className="text-xs text-slate-400">Total Cash</div>
          <div className="text-2xl font-semibold font-mono tabular-nums text-slate-50 mt-1">
            {formatMajor(totalBankDisplay, currency)}
          </div>
        </div>

        <div className="p-4 rounded-xl bg-[#121621] border border-[#1E2534]">
          <div className="text-xs text-slate-400">
            {latestMonth ? `${monthLabel(latestMonth.month)} Net` : "Monthly Net"}
          </div>
          <div
            className={`text-2xl font-semibold font-mono tabular-nums mt-1 ${
              latestNet >= 0 ? "text-emerald-400" : "text-rose-400"
            }`}
          >
            {formatMajor(latestNet, currency, true)}
          </div>
          <div className="text-xs font-mono tabular-nums text-slate-500 mt-1">
            {formatMajor(latestInc, currency, true)} / {formatMajor(latestExp, currency)}
          </div>
        </div>

        <button
          onClick={onGoStatements}
          className="text-left p-4 rounded-xl bg-[#121621] border border-[#1E2534] hover:border-[#2A3548] transition"
        >
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Statements</span>
            {missingCount > 0 && (
              <span className="font-mono px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-300 border border-amber-500/30">
                {missingCount} needed
              </span>
            )}
          </div>
          <div className="text-2xl font-semibold font-mono tabular-nums text-slate-50 mt-1">{statements.length}</div>
        </button>
      </div>

      {/* Balances */}
      <div className="p-4 rounded-xl bg-[#121621] border border-[#1E2534]">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-3">Balances</h2>
        {bankAccounts.length === 0 ? (
          <div className="text-xs text-slate-500 py-3 text-center">No accounts yet</div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {bankAccounts.map((b) => {
              const converted = currency === "JPY" ? b.latest_balance_jpy : b.latest_balance_usd;
              return (
                <div
                  key={b.id}
                  className="flex items-center justify-between gap-3 p-3 rounded-lg bg-[#0C0F17] border border-[#1C2333]"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span
                        className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                          b.institution_status === "ok"
                            ? "bg-emerald-400"
                            : b.institution_status === "needs_reauth"
                              ? "bg-amber-400"
                              : "bg-rose-400"
                        }`}
                      />
                      <span className="text-xs font-medium text-slate-100 truncate">{b.display_name}</span>
                    </div>
                    <div className="text-xs text-slate-500 mt-0.5 pl-3.5 font-mono">
                      {formatShortDateTime(b.latest_balance_as_of)}
                    </div>
                  </div>
                  <div className="text-right font-mono tabular-nums shrink-0">
                    <div className="text-sm font-semibold text-slate-50">
                      {b.latest_balance_minor !== null ? formatMinor(b.latest_balance_minor, b.currency) : "—"}
                    </div>
                    {b.currency !== currency && converted !== null && (
                      <div className="text-xs text-slate-500">{formatMajor(parseDecimal(converted), currency)}</div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Monthly Cashflow */}
      <div className="p-4 rounded-xl bg-[#121621] border border-[#1E2534]">
        <div className="flex items-center justify-between gap-2 mb-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Monthly Cashflow</h2>
          <div className="flex items-center gap-3 text-xs text-slate-500">
            <span className="inline-flex items-center gap-1">
              <span className="w-2 h-2 rounded-xs bg-emerald-500" /> In
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-2 h-2 rounded-xs bg-rose-500" /> Out
            </span>
          </div>
        </div>

        {chartMonths.length === 0 ? (
          <div className="text-xs text-slate-500 py-8 text-center">No cashflow data</div>
        ) : (
          <div className="overflow-x-auto pb-1">
            <div className="flex items-end gap-3 min-w-max h-48 pt-6 px-1">
              {chartMonths.map((m) => {
                const inc = parseDecimal(currency === "JPY" ? m.income_jpy : m.income_usd);
                const exp = Math.abs(parseDecimal(currency === "JPY" ? m.expense_jpy : m.expense_usd));
                const net = parseDecimal(currency === "JPY" ? m.net_jpy : m.net_usd);
                const incPx = Math.max(4, Math.round((inc / maxBarMagnitude) * 116));
                const expPx = Math.max(4, Math.round((exp / maxBarMagnitude) * 116));
                const isVerified = verifiedMonthSet.has(m.month);

                return (
                  <button
                    key={m.month}
                    onClick={() => onSelectMonth(m.month)}
                    title={`${m.month}\nIn: ${formatMajor(inc, currency)}\nOut: ${formatMajor(-exp, currency)}\nNet: ${formatMajor(net, currency, true)}`}
                    className="group flex flex-col items-center gap-1.5 px-2 py-1.5 rounded-lg hover:bg-white/[0.04] transition min-w-[68px]"
                  >
                    <span
                      className={`text-xs font-mono tabular-nums ${
                        net >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {formatMajor(net, currency, true)}
                    </span>
                    <div className="flex items-end gap-1.5 h-[120px]">
                      <div
                        style={{ height: `${incPx}px` }}
                        className="w-4 rounded-t bg-emerald-500/90 group-hover:bg-emerald-400 transition-all"
                      />
                      <div
                        style={{ height: `${expPx}px` }}
                        className="w-4 rounded-t bg-rose-500/85 group-hover:bg-rose-400 transition-all"
                      />
                    </div>
                    <div className="flex items-center gap-1 text-xs text-slate-400">
                      <span>{monthLabel(m.month)}</span>
                      <span className={isVerified ? "text-emerald-400" : "text-amber-400"}>
                        {isVerified ? "●" : "○"}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* Recent */}
      <div className="p-4 rounded-xl bg-[#121621] border border-[#1E2534]">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Recent</h2>
          <button
            onClick={onGoLedger}
            className="inline-flex items-center gap-1 text-xs text-slate-400 hover:text-emerald-400 transition"
          >
            All <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
        {recentTransactions.length === 0 ? (
          <div className="text-xs text-slate-500 py-4 text-center">No transactions</div>
        ) : (
          <div className="divide-y divide-[#1C2333]">
            {recentTransactions.slice(0, 8).map((t) => {
              const converted = currency === "JPY" ? t.amount_jpy : t.amount_usd;
              const isExcluded = t.excluded_from_cashflow;
              return (
                <button
                  key={t.id}
                  onClick={() => onSelectTransaction(t)}
                  className="w-full text-left flex items-center justify-between gap-3 py-2.5 px-1.5 -mx-1.5 rounded-lg hover:bg-white/[0.03] transition"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      {t.verification_status === "verified" ? (
                        <CheckCircle2 className="w-3 h-3 text-emerald-400 shrink-0" />
                      ) : (
                        <span className="w-1.5 h-1.5 rounded-full bg-amber-400 shrink-0 mx-[3px]" />
                      )}
                      <span className="text-xs font-medium text-slate-100 truncate">{t.merchant}</span>
                      {t.category_name && (
                        <span className="text-xs px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-300 border border-sky-500/20 shrink-0">
                          {t.category_name}
                        </span>
                      )}
                      {(t.kind === "cc_payment" || t.kind === "transfer") && (
                        <span className="text-xs px-1.5 py-0.5 rounded bg-[#1E293B] text-slate-400 shrink-0">
                          {t.kind === "cc_payment" ? "CC" : "Transfer"}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2 text-xs text-slate-500 mt-0.5 pl-5">
                      <span className="font-mono">{t.transacted_date}</span>
                      <span>·</span>
                      <span className="truncate">{t.account_name}</span>
                    </div>
                  </div>
                  <div className="text-right font-mono tabular-nums shrink-0">
                    <div
                      className={`text-xs font-semibold ${
                        isExcluded ? "text-slate-500" : t.amount_minor > 0 ? "text-emerald-400" : "text-slate-100"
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
    </div>
  );
}
