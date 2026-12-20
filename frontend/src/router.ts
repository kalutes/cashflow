export type TabId = "overview" | "ledger" | "statements";

export interface LedgerFilters {
  account: string;
  spender: string;
  month: string;
  status: "" | "verified" | "provisional";
  hideTransfers: boolean;
  q: string;
}

export interface RouteState {
  tab: TabId;
  ledger: LedgerFilters;
}

export function parseLocation(loc: Location = window.location): RouteState {
  const path = loc.pathname.replace(/\/+$/, "") || "/";
  let tab: TabId = "overview";
  if (path === "/ledger") tab = "ledger";
  else if (path === "/statements") tab = "statements";

  const params = new URLSearchParams(loc.search);
  const rawStatus = params.get("status");
  const status: LedgerFilters["status"] =
    rawStatus === "verified" || rawStatus === "provisional" ? rawStatus : "";

  return {
    tab,
    ledger: {
      account: params.get("account") || "",
      spender: params.get("spender") || "",
      month: params.get("month") || "",
      status,
      hideTransfers: params.get("hideTransfers") === "1",
      q: params.get("q") || "",
    },
  };
}

export function buildPath(tab: TabId, ledger?: Partial<LedgerFilters>): string {
  if (tab === "overview") return "/";
  if (tab === "statements") return "/statements";

  const params = new URLSearchParams();
  if (ledger?.account) params.set("account", ledger.account);
  if (ledger?.spender) params.set("spender", ledger.spender);
  if (ledger?.month) params.set("month", ledger.month);
  if (ledger?.status) params.set("status", ledger.status);
  if (ledger?.hideTransfers) params.set("hideTransfers", "1");
  if (ledger?.q) params.set("q", ledger.q);
  const qs = params.toString();
  return qs ? `/ledger?${qs}` : "/ledger";
}

export function navigateTo(url: string, replace = false): void {
  if (window.location.pathname + window.location.search === url) return;
  if (replace) {
    window.history.replaceState(null, "", url);
  } else {
    window.history.pushState(null, "", url);
  }
}
