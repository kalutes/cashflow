import { useEffect, useMemo, useState } from "react";
import { Code2, Download, Table2, X } from "lucide-react";
import { downloadStatementFile, fetchStatementText } from "../api";

interface StatementPreviewModalProps {
  statementId: string;
  filename: string;
  highlightDate?: string;
  highlightAmount?: number;
  onClose: () => void;
}

function parseCsvRows(text: string): string[][] {
  const cleaned = text.replace(/^\uFEFF/, "");
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let inQuotes = false;

  for (let i = 0; i < cleaned.length; i++) {
    const ch = cleaned[i];
    if (inQuotes) {
      if (ch === '"') {
        if (cleaned[i + 1] === '"') {
          cell += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
      continue;
    }

    if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      row.push(cell);
      cell = "";
    } else if (ch === "\r") {
      if (cleaned[i + 1] === "\n") i++;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else if (ch === "\n") {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += ch;
    }
  }

  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }

  return rows.filter((r) => r.some((c) => c.trim() !== ""));
}

export function StatementPreviewModal({
  statementId,
  filename,
  highlightDate,
  highlightAmount,
  onClose,
}: StatementPreviewModalProps) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<"table" | "raw">("table");
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setText(null);
    setError(null);
    fetchStatementText(statementId)
      .then((content) => {
        if (!cancelled) setText(content);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [statementId]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const rows = useMemo(() => (text ? parseCsvRows(text) : []), [text]);
  const maxCols = useMemo(() => rows.reduce((m, r) => Math.max(m, r.length), 0), [rows]);

  const dateVariants = useMemo(() => {
    if (!highlightDate) return [];
    const [y, m, d] = highlightDate.split("-");
    if (!y || !m || !d) return [highlightDate];
    const mi = String(Number(m));
    const di = String(Number(d));
    return [
      `${y}/${m}/${d}`,
      `${y}/${mi}/${di}`,
      `${y}-${m}-${d}`,
      `${y}${m}${d}`,
    ];
  }, [highlightDate]);

  const amountToken = useMemo(() => {
    if (highlightAmount === undefined) return null;
    return String(Math.abs(highlightAmount));
  }, [highlightAmount]);

  function rowMatchesTransaction(row: string[]): boolean {
    if (dateVariants.length === 0 && !amountToken) return false;
    const joined = row.join(" ");
    const dateHit = dateVariants.length > 0 && dateVariants.some((v) => joined.includes(v));
    if (!dateHit) return false;
    if (!amountToken) return true;
    const compact = joined.replace(/,/g, "");
    return compact.includes(amountToken);
  }

  async function handleDownload() {
    setDownloading(true);
    try {
      const baseName = filename.split("/").pop() || "statement.csv";
      await downloadStatementFile(statementId, baseName);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div
      onClick={onClose}
      className="fixed inset-0 z-[60] flex flex-col bg-[#0B0D12] sm:bg-black/75 sm:backdrop-blur-xs sm:items-center sm:justify-center sm:p-4"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full h-full sm:h-[85dvh] sm:max-w-4xl sm:rounded-2xl bg-[#0F1219] sm:border sm:border-[#263042] shadow-2xl flex flex-col overflow-hidden"
      >
        {/* Header */}
        <div className="flex items-center justify-between gap-2 px-4 pt-safe pb-3 sm:py-3 border-b border-[#1E2534] bg-[#0F1219] shrink-0">
          <div className="min-w-0">
            <div className="text-xs font-mono text-slate-100 truncate">{filename}</div>
            {text !== null && (
              <div className="text-[11px] font-mono text-slate-500 mt-0.5">{rows.length} rows</div>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <div className="inline-flex rounded-lg p-0.5 bg-[#181E2A] border border-[#263042] text-xs">
              <button
                onClick={() => setMode("table")}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-md transition ${
                  mode === "table" ? "bg-[#263042] text-slate-100 font-medium" : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <Table2 className="w-3.5 h-3.5" />
                Table
              </button>
              <button
                onClick={() => setMode("raw")}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-md transition ${
                  mode === "raw" ? "bg-[#263042] text-slate-100 font-medium" : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <Code2 className="w-3.5 h-3.5" />
                Raw
              </button>
            </div>

            <button
              onClick={() => void handleDownload()}
              disabled={downloading}
              title="Download"
              className="p-1.5 rounded-lg bg-[#182030] border border-[#2A3548] text-slate-200 hover:bg-[#1E293B] disabled:opacity-40 transition"
            >
              <Download className="w-4 h-4" />
            </button>

            <button
              onClick={onClose}
              aria-label="Close"
              className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-[#1E2534] transition"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-auto bg-[#0B0D12] pb-safe">
          {error ? (
            <div className="p-6 text-xs text-rose-300">{error}</div>
          ) : text === null ? (
            <div className="p-6 text-xs text-slate-500">Loading statement...</div>
          ) : mode === "raw" ? (
            <pre className="p-4 text-xs font-mono text-slate-200 whitespace-pre overflow-x-auto leading-relaxed">
              {text}
            </pre>
          ) : (
            <table className="w-full text-xs font-mono border-collapse">
              <tbody className="divide-y divide-[#181E2A]">
                {rows.map((r, idx) => {
                  const isMatch = rowMatchesTransaction(r);
                  const isHeaderLike = idx === 0 && r.length >= Math.max(2, maxCols - 1);
                  return (
                    <tr
                      key={idx}
                      className={
                        isMatch
                          ? "bg-emerald-500/15 text-emerald-100"
                          : isHeaderLike
                            ? "bg-[#121621] text-slate-300 font-semibold"
                            : "text-slate-300 hover:bg-white/[0.02]"
                      }
                    >
                      <td className="px-2.5 py-1.5 text-right text-slate-600 select-none border-r border-[#181E2A] w-8">
                        {idx + 1}
                      </td>
                      {r.map((cell, ci) => (
                        <td key={ci} className="px-2.5 py-1.5 whitespace-nowrap">
                          {cell}
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
