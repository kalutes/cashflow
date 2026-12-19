import type { Currency } from "./types";

export function formatMajor(val: number, currency: Currency, showSign = false): string {
  const abs = Math.abs(val);
  const sign = val < 0 ? "-" : showSign && val > 0 ? "+" : "";
  if (currency === "JPY") {
    return `${sign}¥${Math.round(abs).toLocaleString("en-US")}`;
  }
  return `${sign}$${abs.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

export function formatMinor(minor: number, currency: Currency, showSign = false): string {
  const major = currency === "USD" ? minor / 100 : minor;
  return formatMajor(major, currency, showSign);
}

export function parseDecimal(val: string | null | undefined): number {
  if (!val) return 0;
  const n = Number(val);
  return Number.isFinite(n) ? n : 0;
}

export function formatShortDateTime(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function monthLabel(yyyyMm: string): string {
  const [y, m] = yyyyMm.split("-");
  const idx = Number(m) - 1;
  return idx >= 0 && idx < 12 ? `${MONTH_NAMES[idx]} '${y.slice(2)}` : yyyyMm;
}

export function monthShort(yyyyMm: string, showYear = false): string {
  const [y, m] = yyyyMm.split("-");
  const idx = Number(m) - 1;
  if (idx < 0 || idx >= 12) return yyyyMm;
  return showYear ? `${MONTH_NAMES[idx]} '${y.slice(2)}` : MONTH_NAMES[idx];
}

export function monthDateBounds(yyyyMm: string): { start: string; end: string } {
  const [yStr, mStr] = yyyyMm.split("-");
  const y = Number(yStr);
  const m = Number(mStr);
  const lastDay = new Date(y, m, 0).getDate();
  return {
    start: `${yStr}-${mStr}-01`,
    end: `${yStr}-${mStr}-${String(lastDay).padStart(2, "0")}`,
  };
}
