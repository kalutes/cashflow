import { useEffect } from "react";
import { CheckCircle2, Clock, Download, ExternalLink, FileText, X } from "lucide-react";
import { formatMajor, formatMinor, parseDecimal } from "../format";
import type { Currency, Transaction } from "../types";

interface TransactionDetailModalProps {
  transaction: Transaction | null;
  currency: Currency;
  onClose: () => void;
}

export function TransactionDetailModal({ transaction, currency, onClose }: TransactionDetailModalProps) {
  useEffect(() => {
    if (!transaction) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [transaction, onClose]);

  if (!transaction) return null;

  const converted = currency === "JPY" ? transaction.amount_jpy : transaction.amount_usd;
  const statementOpenUrl = transaction.statement_id ? `/api/statements/${transaction.statement_id}/file` : null;
  const statementDownloadUrl = transaction.statement_id
    ? `/api/statements/${transaction.statement_id}/file?download=1`
    : null;

  const extraEntries = Object.entries(transaction.raw_payload || {}).filter(
    ([, v]) => v !== null && v !== undefined && v !== "" && typeof v !== "object"
  );

  return (
    <div
      onClick={onClose}
      className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/70 backdrop-blur-xs p-0 sm:p-4"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full sm:max-w-lg rounded-t-2xl sm:rounded-2xl bg-[#121621] border border-[#263042] shadow-2xl overflow-hidden max-h-[90dvh] flex flex-col"
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-3 px-5 py-4 border-b border-[#1E2534] bg-[#0F1219]">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              {transaction.verification_status === "verified" ? (
                <span className="inline-flex items-center gap-1 text-xs font-medium px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                  <CheckCircle2 className="w-3 h-3" /> Verified
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 text-xs font-medium px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-300 border border-amber-500/30">
                  <Clock className="w-3 h-3" /> Provisional
                </span>
              )}
              {(transaction.kind === "cc_payment" || transaction.kind === "transfer") && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-[#1E293B] text-slate-400">
                  {transaction.kind === "cc_payment" ? "CC Payment" : "Transfer"}
                </span>
              )}
              {transaction.category_name && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-sky-500/10 text-sky-300 border border-sky-500/20">
                  {transaction.category_group
                    ? `${transaction.category_group} · ${transaction.category_name}`
                    : transaction.category_name}
                </span>
              )}
            </div>
            <h3 className="text-sm font-semibold text-slate-50 mt-2 break-words">{transaction.merchant}</h3>
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-[#1E2534] shrink-0"
            aria-label="Close"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-5 space-y-4 overflow-y-auto">
          {/* Amount */}
          <div className="p-3.5 rounded-xl bg-[#0C0F17] border border-[#1C2333] flex items-baseline justify-between gap-3">
            <div
              className={`text-2xl font-semibold font-mono tabular-nums ${
                transaction.excluded_from_cashflow
                  ? "text-slate-400"
                  : transaction.amount_minor > 0
                    ? "text-emerald-400"
                    : "text-slate-50"
              }`}
            >
              {formatMinor(transaction.amount_minor, transaction.currency, true)}
            </div>
            {transaction.currency !== currency && converted !== null && (
              <div className="text-sm font-mono tabular-nums text-slate-400">
                {formatMajor(parseDecimal(converted), currency, true)}
              </div>
            )}
          </div>

          {/* Origin Statement */}
          {statementOpenUrl && (
            <div className="p-3.5 rounded-xl bg-emerald-500/[0.06] border border-emerald-500/25 flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-start gap-2.5 min-w-0">
                <FileText className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
                <div className="min-w-0">
                  <div className="text-xs font-mono text-slate-100 break-all">
                    {transaction.statement_archived_name || transaction.statement_original_filename}
                  </div>
                  {transaction.statement_period_start && transaction.statement_period_end && (
                    <div className="text-xs font-mono text-slate-400 mt-0.5">
                      {transaction.statement_period_start} → {transaction.statement_period_end}
                    </div>
                  )}
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <a
                  href={statementOpenUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold bg-emerald-500 text-[#04130D] hover:bg-emerald-400 transition"
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                  Open
                </a>
                {statementDownloadUrl && (
                  <a
                    href={statementDownloadUrl}
                    className="p-1.5 rounded-lg bg-[#182030] border border-[#2A3548] text-slate-200 hover:bg-[#1E293B] transition"
                    title="Download"
                  >
                    <Download className="w-3.5 h-3.5" />
                  </a>
                )}
              </div>
            </div>
          )}

          {/* Core Details */}
          <div className="grid grid-cols-2 gap-2.5 text-xs">
            <div className="p-2.5 rounded-lg bg-[#0C0F17] border border-[#1C2333]">
              <div className="text-slate-500">Account</div>
              <div className="text-slate-200 font-medium mt-0.5">{transaction.account_name}</div>
            </div>
            <div className="p-2.5 rounded-lg bg-[#0C0F17] border border-[#1C2333]">
              <div className="text-slate-500">Date</div>
              <div className="text-slate-200 font-mono mt-0.5">
                {transaction.transacted_date}
                {transaction.posted_date && transaction.posted_date !== transaction.transacted_date
                  ? ` (posted ${transaction.posted_date})`
                  : ""}
              </div>
            </div>
          </div>

          {transaction.raw_description !== transaction.merchant && (
            <div className="p-3 rounded-lg bg-[#0C0F17] border border-[#1C2333] text-xs">
              <div className="text-slate-500">Original</div>
              <div className="font-mono text-slate-300 mt-1 break-words">{transaction.raw_description}</div>
            </div>
          )}

          {extraEntries.length > 0 && (
            <details className="p-3 rounded-lg bg-[#0C0F17] border border-[#1C2333] text-xs">
              <summary className="cursor-pointer text-slate-500 select-none">Metadata</summary>
              <div className="divide-y divide-[#181E2A] mt-2">
                {extraEntries.map(([k, v]) => (
                  <div key={k} className="flex items-center justify-between gap-3 py-1">
                    <span className="font-mono text-slate-500">{k}</span>
                    <span className="font-mono text-slate-300 text-right break-all">{String(v)}</span>
                  </div>
                ))}
              </div>
            </details>
          )}
        </div>
      </div>
    </div>
  );
}
