export type Currency = "USD" | "JPY";

export interface Account {
  id: string;
  institution_id: string;
  institution_name: string;
  institution_status: "ok" | "needs_reauth" | "error" | string;
  region: "US" | "JP" | string;
  provider: string;
  statement_key: string | null;
  account_number_last4: string | null;
  name: string;
  display_name: string;
  account_type: "checking" | "savings" | "credit_card" | "cash" | string;
  currency: Currency;
  default_spender: string | null;
  spender_aliases: Record<string, string>;
  observed_raw_spenders: string[];
  is_active: boolean;
  latest_balance_minor: number | null;
  latest_balance_as_of: string | null;
  latest_balance_usd: string | null;
  latest_balance_jpy: string | null;
}

export interface Transaction {
  id: string;
  account_id: string;
  account_name: string;
  provider: string;
  transacted_date: string;
  posted_date: string | null;
  amount_minor: number;
  currency: Currency;
  amount_usd: string | null;
  amount_jpy: string | null;
  raw_description: string;
  merchant: string;
  status: "pending" | "posted" | string;
  verification_status: "provisional" | "verified" | "superseded" | string;
  statement_id: string | null;
  statement_archived_name: string | null;
  statement_original_filename: string | null;
  statement_period_start: string | null;
  statement_period_end: string | null;
  kind: "income" | "expense" | "transfer" | "cc_payment" | string;
  transfer_pair_id: string | null;
  excluded_from_cashflow: boolean;
  spender: string | null;
  raw_spender: string | null;
  category_name: string | null;
  category_group: string | null;
  raw_payload: Record<string, unknown>;
}

export interface UnifiedMonthCashflow {
  month: string; // YYYY-MM
  income_usd: string;
  expense_usd: string;
  net_usd: string;
  income_jpy: string;
  expense_jpy: string;
  net_jpy: string;
}

export interface MonthlyCashflowResponse {
  months: Array<{
    month: string;
    currency: Currency;
    income_minor: number;
    expense_minor: number;
    net_minor: number;
    income_usd: string;
    expense_usd: string;
    net_usd: string;
    income_jpy: string;
    expense_jpy: string;
    net_jpy: string;
  }>;
  by_month_unified: UnifiedMonthCashflow[];
  latest_usd_jpy_rate: string | null;
}

export interface StatementRecord {
  id: string;
  account_id: string;
  account_name: string;
  file_sha256: string;
  original_filename: string;
  archived_path: string | null;
  archived_name: string | null;
  parser_name: string;
  statement_date: string;
  period_start: string;
  period_end: string;
  ending_balance_minor: number | null;
  tx_total: number;
  tx_matched: number;
  tx_inserted: number;
  tx_superseded: number;
  imported_at: string;
}

export interface StatementAccountImportResult {
  statement_id: string | null;
  account_id: string;
  account_name: string;
  statement_key: string;
  currency: Currency;
  statement_date: string;
  period_start: string;
  period_end: string;
  ending_balance_minor: number | null;
  already_imported: boolean;
  tx_total: number;
  tx_matched: number;
  tx_inserted: number;
  tx_superseded: number;
}

export interface StatementFileImportResult {
  filename: string;
  success: boolean;
  parser_name: string | null;
  archived_path: string | null;
  accounts: StatementAccountImportResult[];
  error: string | null;
}

export interface BulkStatementImportResponse {
  total_files: number;
  succeeded_files: number;
  failed_files: number;
  results: StatementFileImportResult[];
}

export interface SyncRun {
  id: string;
  provider: string;
  trigger: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  accounts_updated: number;
  tx_inserted: number;
  tx_updated: number;
  tx_skipped: number;
  error_summary: string | null;
}

export interface SyncStatus {
  simplefin_configured: boolean;
  moneyforward_collector: {
    reachable: boolean;
    has_session?: boolean;
    cookie_count?: number;
    updated_at?: string | null;
    error?: string;
  };
  institutions: Array<{
    id: string;
    provider: string;
    name: string;
    region: string;
    status: string;
    last_synced_at: string | null;
    last_error: string | null;
  }>;
  recent_runs: SyncRun[];
}

export interface UnverifiedMonthGap {
  account_id: string;
  account_name: string;
  institution_name: string;
  account_type: string;
  currency: Currency;
  month: string;
  earliest_date: string;
  latest_date: string;
  provisional_count: number;
  verified_count: number;
  is_current_month: boolean;
  status: "needs_statement" | "partial" | "in_progress";
}

export interface AccountCoverageSummary {
  account_id: string;
  account_name: string;
  institution_name: string;
  account_type: string;
  currency: Currency;
  statement_count: number;
  last_verified_date: string | null;
  months_needing_statements: number;
  provisional_tx_count: number;
  verified_tx_count: number;
  month_status: Record<string, string>;
}

export interface MissingStatementsResponse {
  current_month: string;
  all_months: string[];
  action_needed: UnverifiedMonthGap[];
  in_progress: UnverifiedMonthGap[];
  accounts: AccountCoverageSummary[];
}
