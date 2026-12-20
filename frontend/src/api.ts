import type {
  Account,
  BulkStatementImportResponse,
  MissingStatementsResponse,
  MonthlyCashflowResponse,
  StatementRecord,
  SyncRun,
  SyncStatus,
  Transaction,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export interface AuthStatus {
  auth_enabled: boolean;
  authenticated: boolean;
}

async function apiFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, { credentials: "same-origin", ...init });
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const body = await resp.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      // ignore non-json error body
    }
    throw new ApiError(resp.status, detail);
  }
  return resp.json() as Promise<T>;
}

export function fetchAuthStatus(): Promise<AuthStatus> {
  return apiFetch<AuthStatus>("/api/auth/status");
}

export function loginWithPassword(password: string): Promise<AuthStatus> {
  return apiFetch<AuthStatus>("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
}

export function logoutSession(): Promise<AuthStatus> {
  return apiFetch<AuthStatus>("/api/auth/logout", { method: "POST" });
}

export function fetchAccounts(): Promise<Account[]> {
  return apiFetch<Account[]>("/api/accounts");
}

export interface AccountSettingsPatch {
  default_spender: string | null;
  spender_aliases: Record<string, string>;
}

export function updateAccountSettings(accountId: string, patch: AccountSettingsPatch): Promise<Account> {
  return apiFetch<Account>(`/api/accounts/${accountId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
}

export function fetchMonthlyCashflow(): Promise<MonthlyCashflowResponse> {
  return apiFetch<MonthlyCashflowResponse>("/api/cashflow/monthly");
}

export function fetchSyncStatus(): Promise<SyncStatus> {
  return apiFetch<SyncStatus>("/api/sync/status");
}

export function fetchStatements(): Promise<StatementRecord[]> {
  return apiFetch<StatementRecord[]>("/api/statements?limit=200");
}

export function fetchMissingStatements(): Promise<MissingStatementsResponse> {
  return apiFetch<MissingStatementsResponse>("/api/statements/missing");
}

export interface TransactionQuery {
  account_id?: string;
  spender?: string;
  verification_status?: string;
  include_excluded?: boolean;
  start_date?: string;
  end_date?: string;
  search?: string;
  limit?: number;
  offset?: number;
}

export function fetchTransactions(q: TransactionQuery = {}): Promise<Transaction[]> {
  const params = new URLSearchParams();
  if (q.account_id) params.set("account_id", q.account_id);
  if (q.spender) params.set("spender", q.spender);
  if (q.verification_status) params.set("verification_status", q.verification_status);
  if (q.include_excluded !== undefined) params.set("include_excluded", String(q.include_excluded));
  if (q.start_date) params.set("start_date", q.start_date);
  if (q.end_date) params.set("end_date", q.end_date);
  if (q.search) params.set("search", q.search);
  if (q.limit !== undefined) params.set("limit", String(q.limit));
  if (q.offset !== undefined) params.set("offset", String(q.offset));
  return apiFetch<Transaction[]>(`/api/transactions?${params.toString()}`);
}

export function syncFx(): Promise<SyncRun> {
  return apiFetch<SyncRun>("/api/sync/fx", { method: "POST" });
}

export function claimSimpleFin(setupToken: string): Promise<{ status: string }> {
  return apiFetch<{ status: string }>("/api/sync/simplefin/claim", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ setup_token: setupToken }),
  });
}

export function syncSimpleFin(lookbackDays = 45): Promise<SyncRun> {
  return apiFetch<SyncRun>("/api/sync/simplefin", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lookback_days: lookbackDays, include_pending: true }),
  });
}

export function uploadMoneyForwardSession(rawJson: unknown): Promise<{ saved: boolean; cookie_count: number }> {
  const body = Array.isArray(rawJson) ? { cookies: rawJson } : { storage_state: rawJson };
  return apiFetch<{ saved: boolean; cookie_count: number }>("/api/sync/moneyforward/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function refreshMoneyForward(): Promise<{ status: string; triggered: number; error?: string }> {
  return apiFetch("/api/sync/moneyforward/refresh", { method: "POST" });
}

export function syncMoneyForward(monthsBack = 2): Promise<SyncRun> {
  return apiFetch<SyncRun>("/api/sync/moneyforward", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ months_back: monthsBack, trigger_refresh: false }),
  });
}

export function uploadStatements(files: File[], force = false): Promise<BulkStatementImportResponse> {
  const form = new FormData();
  for (const f of files) {
    form.append("files", f, f.name);
  }
  form.append("force", String(force));
  return apiFetch<BulkStatementImportResponse>("/api/statements/import", {
    method: "POST",
    body: form,
  });
}

export async function fetchStatementText(statementId: string): Promise<string> {
  const resp = await fetch(`/api/statements/${statementId}/file`, { credentials: "same-origin" });
  if (!resp.ok) {
    throw new ApiError(resp.status, `${resp.status} ${resp.statusText}`);
  }
  return resp.text();
}

export async function downloadStatementFile(statementId: string, fallbackName: string): Promise<void> {
  const resp = await fetch(`/api/statements/${statementId}/file?download=1`, { credentials: "same-origin" });
  if (!resp.ok) {
    throw new ApiError(resp.status, `${resp.status} ${resp.statusText}`);
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
