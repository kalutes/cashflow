from __future__ import annotations

import calendar
import hashlib
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.models import (
    Account,
    BalanceSnapshot,
    Institution,
    Statement,
    SyncRun,
    Transaction,
    utcnow,
)
from app.parsers import parse_statement_bytes
from app.parsers.base import ParsedStatement, ParsedStatementTx
from app.schemas import (
    AccountCoverageSummary,
    BulkStatementImportResponse,
    MissingStatementsResponse,
    StatementAccountImportResult,
    StatementFileImportResult,
    UnverifiedMonthGap,
)
from app.services.money import compute_dedup_hash, normalize_description
from app.services.transfers import looks_like_cc_payment, pair_transfers

_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")

# Keywords used to automatically match statement_key to existing aggregator accounts
_STATEMENT_KEY_MATCHERS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # statement_key: (currency, account_type, name_substrings)
    "jp-post": ("JPY", "checking", ("ゆうちょ", "jp post", "yucho")),
    "mufg-bank": ("JPY", "checking", ("mufg bank", "三菱ufj銀行", "三菱東京ufj")),
    "mufg-card": ("JPY", "credit_card", ("mufgカード", "三菱ufjカード", "三菱ufjニコス", "mufg card")),
    "rakuten-card": ("JPY", "credit_card", ("楽天カード", "rakuten card", "rakuten")),
    "capital-one-venture-x": ("USD", "credit_card", ("venture x", "venturex")),
    "capital-one-venture-one": ("USD", "credit_card", ("ventureone", "venture one")),
    "first-tech-checking": ("USD", "checking", ("first tech", "dividend rewards", "rewards checking", "carefree checking")),
    "first-tech-savings": ("USD", "savings", ("first tech", "membership savings")),
}


def infer_statement_key(
    inst_name: str,
    acct_name: str,
    currency: str,
    account_type: str,
) -> str | None:
    """Infer a canonical statement_key from an aggregator's institution & account name."""
    haystack = f"{normalize_description(inst_name)} {normalize_description(acct_name)}"
    for key, (req_cur, req_type, hints) in _STATEMENT_KEY_MATCHERS.items():
        if currency != req_cur or account_type != req_type:
            continue
        if any(h in haystack for h in hints):
            # Disambiguate First Tech checking vs savings strictly by account_type (already checked above)
            # Disambiguate Capital One Venture X vs VentureOne explicitly
            return key
    return None


def resolve_or_create_account(db: Session, parsed: ParsedStatement) -> Account:
    """Bind a parsed statement to its matching existing Account (SimpleFIN / MF / statement) or create it."""
    # 1. Exact statement_key match
    acct = db.execute(
        select(Account).where(Account.statement_key == parsed.statement_key)
    ).scalar_one_or_none()
    if acct is not None:
        if parsed.account_number_last4 and not acct.account_number_last4:
            acct.account_number_last4 = parsed.account_number_last4
        return acct

    # 2. Match by account_number_last4 + currency + account_type
    if parsed.account_number_last4:
        acct = db.execute(
            select(Account).where(
                Account.account_number_last4 == parsed.account_number_last4,
                Account.currency == parsed.currency,
                Account.account_type == parsed.account_type,
                Account.statement_key.is_(None),
            )
        ).scalars().first()
        if acct is not None:
            acct.statement_key = parsed.statement_key
            return acct

    # 3. Match unbound aggregator account by canonical hints
    candidates = db.execute(
        select(Account).where(
            Account.currency == parsed.currency,
            Account.account_type == parsed.account_type,
            Account.statement_key.is_(None),
        )
    ).scalars().all()
    for cand in candidates:
        inst = db.get(Institution, cand.institution_id)
        inferred = infer_statement_key(
            inst.name if inst else "",
            cand.name,
            cand.currency,
            cand.account_type,
        )
        if inferred == parsed.statement_key:
            cand.statement_key = parsed.statement_key
            if parsed.account_number_last4 and not cand.account_number_last4:
                cand.account_number_last4 = parsed.account_number_last4
            return cand

    # 4. Create new institution + account (order-independent: aggregators will bind onto it later)
    inst_ext = f"stmt-inst-{parsed.statement_key}"
    inst = db.execute(
        select(Institution).where(
            Institution.provider == "statement",
            Institution.external_id == inst_ext,
        )
    ).scalar_one_or_none()
    if inst is None:
        inst = Institution(
            provider="statement",
            external_id=inst_ext,
            name=parsed.institution_name,
            region=parsed.region,
            status="ok",
            last_synced_at=utcnow(),
        )
        db.add(inst)
        db.flush()

    distinct_raw_spenders = {t.raw_spender for t in parsed.transactions if t.raw_spender}
    acct = Account(
        institution_id=inst.id,
        provider="statement",
        external_id=parsed.statement_key,
        statement_key=parsed.statement_key,
        account_number_last4=parsed.account_number_last4,
        name=parsed.account_name,
        display_name=parsed.account_name,
        account_type=parsed.account_type,
        currency=parsed.currency,
        default_spender=None if len(distinct_raw_spenders) >= 2 else "Me",
    )
    db.add(acct)
    db.flush()
    return acct


def archive_statement_file(
    raw_bytes: bytes,
    parsed_list: list[ParsedStatement],
    original_filename: str,
    base_dir: Path | None = None,
) -> str:
    """Persist an uploaded statement cleanly under <statements_dir>/<account-dir>/<date>.<ext>."""
    root = base_dir or Path(settings.statements_dir)
    first = parsed_list[0]
    dir_name = "first-tech" if first.statement_key.startswith("first-tech") else first.statement_key
    target_dir = root / dir_name
    target_dir.mkdir(parents=True, exist_ok=True)

    ext = Path(original_filename).suffix.lower() or (".pdf" if first.parser_name.endswith("_pdf") else ".csv")
    # Multi-month range exports (e.g. JP Post or multi-month MUFG CSV) get <start>_to_<end>;
    # regular monthly statements get <statement_date> (e.g. 2026-08-18.pdf).
    span_days = (first.period_end - first.period_start).days
    if ext == ".csv" and span_days > 45:
        base_stem = f"{first.period_start.isoformat()}_to_{first.period_end.isoformat()}"
    else:
        base_stem = first.statement_date.isoformat()

    safe_filename = _SAFE_NAME_RE.sub("_", f"{base_stem}{ext}")
    candidate = target_dir / safe_filename

    if candidate.exists():
        if candidate.read_bytes() == raw_bytes:
            return str(candidate)
        counter = 1
        while True:
            alt = target_dir / f"{base_stem}_{counter}{ext}"
            if not alt.exists():
                candidate = alt
                break
            if alt.read_bytes() == raw_bytes:
                return str(alt)
            counter += 1

    candidate.write_bytes(raw_bytes)
    return str(candidate)


def _merchant_similarity(a: str, b: str) -> float:
    na = normalize_description(a)
    nb = normalize_description(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.85
    return SequenceMatcher(None, na, nb).ratio()


def _infer_statement_tx_kind(tx: ParsedStatementTx, acct: Account) -> tuple[str, bool]:
    if tx.kind is not None:
        return tx.kind, tx.kind in ("transfer", "cc_payment")
    if tx.amount_minor > 0:
        if acct.account_type == "credit_card" and looks_like_cc_payment(tx.raw_description):
            return "cc_payment", True
        return "income", False
    return "expense", False


def reconcile_parsed_statement(
    db: Session,
    parsed: ParsedStatement,
    file_sha256: str,
    original_filename: str,
    archived_path: str | None,
    force: bool = False,
) -> StatementAccountImportResult:
    """Reconcile one ParsedStatement against provisional aggregator rows in PostgreSQL."""
    acct = resolve_or_create_account(db, parsed)

    existing_stmt = db.execute(
        select(Statement).where(
            Statement.account_id == acct.id,
            Statement.file_sha256 == file_sha256,
        )
    ).scalar_one_or_none()
    if existing_stmt is not None and not force:
        return StatementAccountImportResult(
            statement_id=existing_stmt.id,
            account_id=acct.id,
            account_name=acct.display_name,
            statement_key=parsed.statement_key,
            currency=acct.currency,
            statement_date=existing_stmt.statement_date,
            period_start=existing_stmt.period_start,
            period_end=existing_stmt.period_end,
            ending_balance_minor=existing_stmt.ending_balance_minor,
            already_imported=True,
            tx_total=existing_stmt.tx_total,
            tx_matched=existing_stmt.tx_matched,
            tx_inserted=0,
            tx_superseded=0,
        )

    ending_bal = parsed.ending_balance_minor if acct.account_type in ("checking", "savings") else None
    if existing_stmt is None:
        stmt = Statement(
            account_id=acct.id,
            file_sha256=file_sha256,
            original_filename=original_filename,
            archived_path=archived_path,
            parser_name=parsed.parser_name,
            statement_date=parsed.statement_date,
            period_start=parsed.period_start,
            period_end=parsed.period_end,
            ending_balance_minor=ending_bal,
            tx_total=len(parsed.transactions),
        )
        db.add(stmt)
        db.flush()
    else:
        stmt = existing_stmt
        stmt.archived_path = archived_path or stmt.archived_path
        stmt.ending_balance_minor = ending_bal
        stmt.tx_total = len(parsed.transactions)

    # Fetch candidate provisional rows around the statement period (±5 days)
    win_start = parsed.period_start - timedelta(days=5)
    win_end = parsed.period_end + timedelta(days=5)

    provisional_rows = db.execute(
        select(Transaction).where(
            Transaction.account_id == acct.id,
            Transaction.verification_status == "provisional",
            Transaction.transacted_date >= win_start,
            Transaction.transacted_date <= win_end,
        )
    ).scalars().all()

    # Also fetch existing verified rows in range so overlapping statements (e.g. two MUFG CSVs) stay idempotent
    verified_rows = db.execute(
        select(Transaction).where(
            Transaction.account_id == acct.id,
            Transaction.verification_status == "verified",
            Transaction.transacted_date >= parsed.period_start,
            Transaction.transacted_date <= parsed.period_end,
        )
    ).scalars().all()

    used_provisional_ids: set[object] = set()
    used_verified_ids: set[object] = set()
    matched_count = 0
    inserted_count = 0
    now = utcnow()

    for ptx in parsed.transactions:
        dedup_hash = compute_dedup_hash(
            str(acct.id),
            ptx.posted_date or ptx.transacted_date,
            ptx.amount_minor,
            ptx.raw_description,
        )

        # 1. Check if already present as a verified row (e.g., overlapping MUFG Bank CSV downloads)
        dup_verified = next(
            (
                v
                for v in verified_rows
                if v.id not in used_verified_ids
                and (
                    v.dedup_hash == dedup_hash
                    or (
                        v.transacted_date == ptx.transacted_date
                        and v.amount_minor == ptx.amount_minor
                        and _merchant_similarity(v.merchant, ptx.merchant) >= 0.9
                    )
                )
            ),
            None,
        )
        if dup_verified is not None:
            used_verified_ids.add(dup_verified.id)
            if ptx.raw_spender and not dup_verified.raw_spender:
                dup_verified.raw_spender = ptx.raw_spender
            continue

        # 2. Match against provisional aggregator rows (exact amount within ±3 days)
        best_prov: Transaction | None = None
        best_score: tuple[int, float] | None = None
        for prov in provisional_rows:
            if prov.id in used_provisional_ids:
                continue
            if prov.amount_minor != ptx.amount_minor:
                continue
            day_diff = abs((prov.transacted_date - ptx.transacted_date).days)
            if day_diff > 3:
                continue
            sim = _merchant_similarity(prov.merchant, ptx.merchant)
            # Lower tuple is better: prioritize exact date + high merchant similarity
            score = (day_diff, -sim)
            if best_score is None or score < best_score:
                best_score = score
                best_prov = prov

        kind, excluded = _infer_statement_tx_kind(ptx, acct)

        if best_prov is not None:
            used_provisional_ids.add(best_prov.id)
            # Promote provisional row in place: preserves original aggregator `provider` & `external_id`
            # so future SimpleFIN/Money Forward re-syncs recognize and skip this row cleanly.
            best_prov.transacted_date = ptx.transacted_date
            best_prov.posted_date = ptx.posted_date or ptx.transacted_date
            best_prov.amount_minor = ptx.amount_minor
            best_prov.raw_description = ptx.raw_description
            best_prov.merchant = ptx.merchant
            best_prov.dedup_hash = dedup_hash
            best_prov.status = "posted"
            best_prov.verification_status = "verified"
            best_prov.statement_id = stmt.id
            if best_prov.kind not in ("transfer", "cc_payment") or kind in ("transfer", "cc_payment"):
                best_prov.kind = kind
                best_prov.excluded_from_cashflow = excluded
            best_prov.raw_spender = ptx.raw_spender
            best_prov.raw_payload = ptx.raw_payload
            best_prov.updated_at = now
            matched_count += 1
        else:
            db.add(
                Transaction(
                    account_id=acct.id,
                    provider="statement",
                    external_id=ptx.external_id,
                    dedup_hash=dedup_hash,
                    transacted_date=ptx.transacted_date,
                    posted_date=ptx.posted_date or ptx.transacted_date,
                    amount_minor=ptx.amount_minor,
                    currency=ptx.currency,
                    raw_description=ptx.raw_description,
                    merchant=ptx.merchant,
                    status="posted",
                    verification_status="verified",
                    statement_id=stmt.id,
                    kind=kind,
                    excluded_from_cashflow=excluded,
                    raw_spender=ptx.raw_spender,
                    raw_payload=ptx.raw_payload,
                )
            )
            inserted_count += 1

    # 3. Supersede any leftover provisional rows inside the statement's authoritative period
    superseded_count = 0
    for prov in provisional_rows:
        if prov.id in used_provisional_ids:
            continue
        if parsed.period_start <= prov.transacted_date <= parsed.period_end:
            prov.verification_status = "superseded"
            prov.statement_id = stmt.id
            prov.excluded_from_cashflow = True
            prov.updated_at = now
            superseded_count += 1

    # 4. Update authoritative bank balance snapshot (checking / savings only)
    if ending_bal is not None and acct.account_type in ("checking", "savings"):
        as_of_dt = datetime(
            parsed.statement_date.year,
            parsed.statement_date.month,
            parsed.statement_date.day,
            tzinfo=timezone.utc,
        )
        snap = db.execute(
            select(BalanceSnapshot).where(
                BalanceSnapshot.account_id == acct.id,
                BalanceSnapshot.as_of_date == parsed.statement_date,
            )
        ).scalar_one_or_none()
        if snap is None:
            db.add(
                BalanceSnapshot(
                    account_id=acct.id,
                    as_of_date=parsed.statement_date,
                    as_of_at=as_of_dt,
                    balance_minor=ending_bal,
                    available_minor=None,
                    currency=acct.currency,
                    source="statement",
                )
            )
        else:
            snap.as_of_at = as_of_dt
            snap.balance_minor = ending_bal
            snap.source = "statement"

    stmt.tx_matched = matched_count
    stmt.tx_inserted = inserted_count
    stmt.tx_superseded = superseded_count
    db.flush()

    return StatementAccountImportResult(
        statement_id=stmt.id,
        account_id=acct.id,
        account_name=acct.display_name,
        statement_key=parsed.statement_key,
        currency=acct.currency,
        statement_date=parsed.statement_date,
        period_start=parsed.period_start,
        period_end=parsed.period_end,
        ending_balance_minor=ending_bal,
        already_imported=False,
        tx_total=len(parsed.transactions),
        tx_matched=matched_count,
        tx_inserted=inserted_count,
        tx_superseded=superseded_count,
    )


def import_statement_files(
    db: Session,
    files: list[tuple[str, bytes]],
    archive: bool = True,
    force: bool = False,
    statements_dir: Path | None = None,
) -> BulkStatementImportResponse:
    """Parse, archive, and reconcile one or many PDF/CSV statement files in a single batch."""
    run = SyncRun(provider="statement", trigger="statement_upload", status="running")
    db.add(run)
    db.flush()

    results: list[StatementFileImportResult] = []
    succeeded = 0
    failed = 0

    for filename, raw_bytes in files:
        try:
            file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            parser_name, parsed_list = parse_statement_bytes(raw_bytes, filename)
            archived_path = (
                archive_statement_file(raw_bytes, parsed_list, filename, base_dir=statements_dir)
                if archive
                else None
            )

            acct_results: list[StatementAccountImportResult] = []
            for parsed in parsed_list:
                res = reconcile_parsed_statement(
                    db=db,
                    parsed=parsed,
                    file_sha256=file_sha256,
                    original_filename=filename,
                    archived_path=archived_path,
                    force=force,
                )
                acct_results.append(res)
                if not res.already_imported:
                    run.accounts_updated += 1
                    run.tx_inserted += res.tx_inserted
                    run.tx_updated += res.tx_matched
                    run.tx_skipped += res.tx_superseded

            results.append(
                StatementFileImportResult(
                    filename=filename,
                    success=True,
                    parser_name=parser_name,
                    archived_path=archived_path,
                    accounts=acct_results,
                )
            )
            succeeded += 1
        except Exception as exc:
            results.append(
                StatementFileImportResult(
                    filename=filename,
                    success=False,
                    error=str(exc),
                )
            )
            failed += 1

    pair_transfers(db)

    run.status = "success" if failed == 0 else ("partial" if succeeded > 0 else "failed")
    if failed > 0:
        run.error_summary = "; ".join(f"{r.filename}: {r.error}" for r in results if not r.success)[:1000]
    run.finished_at = utcnow()
    db.commit()

    return BulkStatementImportResponse(
        total_files=len(files),
        succeeded_files=succeeded,
        failed_files=failed,
        results=results,
    )


def _iter_covered_months(start: date, end: date) -> list[str]:
    """Return every YYYY-MM overlapped by [start, end] inclusive."""
    months: list[str] = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append(f"{y:04d}-{m:02d}")
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1
    return months


# Parsers whose period_end comes from an official closing-date header rather than max(tx_date).
_EXPLICIT_PERIOD_PARSERS = {
    "capital_one_pdf",
    "first_tech_pdf",
    "jp_post_csv",
}


def _month_bounds(yyyy_mm: str) -> tuple[date, date]:
    yr, mo = (int(p) for p in yyyy_mm.split("-"))
    return date(yr, mo, 1), date(yr, mo, calendar.monthrange(yr, mo)[1])


def compute_missing_statements(
    db: Session,
    reference_today: date | None = None,
) -> MissingStatementsResponse:
    """Identify account/month coverage status and missing statements.

    Rules per (account, calendar month m):
    - Current month (m == current_month): never complete; marked `in_progress` if any activity/statement touches it.
    - Past month (m < current_month):
      - Any provisional transaction -> `partial` (if also verified/covered) or `needs_statement`.
      - Verified/covered with no provisional transactions -> `verified` ONLY IF:
        1. An explicit-period statement covers through the last day of `m` (`max_explicit_end >= m_end`), OR
        2. A verified transaction or statement extends into a strictly following month (`max_verified_end > m_end`).
        Otherwise (mid-month billing cutoff or tx-derived CSV ending inside `m`) -> `partial`.
      - No transactions and no statement overlap -> `needs_statement` for completed months after the account's
        latest statement (`last_verified_month < m < current_month`).
    """
    today = reference_today or datetime.now(ZoneInfo(settings.sync_timezone)).date()
    current_month = today.strftime("%Y-%m")

    accounts = db.execute(
        select(Account)
        .options(joinedload(Account.institution))
        .where(Account.is_active.is_(True))
        .order_by(Account.currency, Account.display_name)
    ).scalars().all()

    statements = db.execute(select(Statement)).scalars().all()
    stmts_by_acct: dict[object, list[Statement]] = defaultdict(list)
    covered_months_by_acct: dict[object, set[str]] = defaultdict(set)
    all_months_set: set[str] = set()
    for s in statements:
        stmts_by_acct[s.account_id].append(s)
        for ym in _iter_covered_months(s.period_start, s.period_end):
            covered_months_by_acct[s.account_id].add(ym)
            all_months_set.add(ym)

    # Ensure every month between any account's latest statement and today is present in the matrix
    for acct_stmts in stmts_by_acct.values():
        latest_end = max(s.period_end for s in acct_stmts)
        if latest_end <= today:
            all_months_set.update(_iter_covered_months(latest_end, today))

    txs = db.execute(
        select(Transaction).where(
            Transaction.verification_status != "superseded",
            Transaction.status == "posted",
        )
    ).scalars().all()

    # Bucket transactions by (account_id, YYYY-MM)
    per_acct_month: dict[tuple[object, str], list[Transaction]] = defaultdict(list)
    max_verified_tx_by_acct: dict[object, date] = {}
    for tx in txs:
        m = tx.transacted_date.strftime("%Y-%m")
        per_acct_month[(tx.account_id, m)].append(tx)
        all_months_set.add(m)
        if tx.verification_status == "verified":
            prev = max_verified_tx_by_acct.get(tx.account_id)
            if prev is None or tx.transacted_date > prev:
                max_verified_tx_by_acct[tx.account_id] = tx.transacted_date

    all_months = sorted(all_months_set, reverse=True)
    action_needed: list[UnverifiedMonthGap] = []
    in_progress: list[UnverifiedMonthGap] = []
    summaries: list[AccountCoverageSummary] = []

    for acct in accounts:
        acct_stmts = stmts_by_acct.get(acct.id, [])
        acct_covered = covered_months_by_acct.get(acct.id, set())
        last_verified_date = max((s.period_end for s in acct_stmts), default=None)
        last_verified_month = last_verified_date.strftime("%Y-%m") if last_verified_date else None

        max_explicit_end = max(
            (s.period_end for s in acct_stmts if s.parser_name in _EXPLICIT_PERIOD_PARSERS),
            default=None,
        )
        max_verif_tx = max_verified_tx_by_acct.get(acct.id)
        verified_candidates = [d for d in (last_verified_date, max_verif_tx) if d is not None]
        max_verified_end = max(verified_candidates) if verified_candidates else None

        month_status: dict[str, str] = {}
        prov_total = 0
        verif_total = 0
        months_needing = 0

        for m in all_months:
            bucket = per_acct_month.get((acct.id, m)) or []
            prov_txs = [t for t in bucket if t.verification_status == "provisional"]
            verif_txs = [t for t in bucket if t.verification_status == "verified"]
            prov_total += len(prov_txs)
            verif_total += len(verif_txs)

            is_cur = m == current_month
            m_start, m_end = _month_bounds(m)
            has_stmt_overlap = m in acct_covered or bool(verif_txs)

            # Current calendar month is always open (never fully verified)
            if is_cur:
                if prov_txs or has_stmt_overlap:
                    month_status[m] = "in_progress"
                    dates = [t.transacted_date for t in (prov_txs or verif_txs)]
                    in_progress.append(
                        UnverifiedMonthGap(
                            account_id=acct.id,
                            account_name=acct.display_name,
                            institution_name=acct.institution.name,
                            account_type=acct.account_type,
                            currency=acct.currency,
                            month=m,
                            earliest_date=min(dates) if dates else m_start,
                            latest_date=max(dates) if dates else today,
                            provisional_count=len(prov_txs),
                            verified_count=len(verif_txs),
                            is_current_month=True,
                            status="in_progress",
                        )
                    )
                continue

            # Past month with provisional transactions -> never verified
            if prov_txs:
                status = "partial" if has_stmt_overlap else "needs_statement"
                months_needing += 1
                month_status[m] = status
                action_needed.append(
                    UnverifiedMonthGap(
                        account_id=acct.id,
                        account_name=acct.display_name,
                        institution_name=acct.institution.name,
                        account_type=acct.account_type,
                        currency=acct.currency,
                        month=m,
                        earliest_date=min(t.transacted_date for t in prov_txs),
                        latest_date=max(t.transacted_date for t in prov_txs),
                        provisional_count=len(prov_txs),
                        verified_count=len(verif_txs),
                        is_current_month=False,
                        status=status,  # type: ignore[arg-type]
                    )
                )
                continue

            # Past month with verified transactions or statement overlap (no provisional txs)
            if has_stmt_overlap:
                explicitly_closed = max_explicit_end is not None and max_explicit_end >= m_end
                closed_by_following_month = max_verified_end is not None and max_verified_end > m_end
                if explicitly_closed or closed_by_following_month:
                    month_status[m] = "verified"
                else:
                    # Mid-month cutoff (e.g., Capital One ending Nov 23) or tx-derived CSV with no
                    # verified activity in a following month -> month is only partially verified.
                    month_status[m] = "partial"
                    months_needing += 1
                    action_needed.append(
                        UnverifiedMonthGap(
                            account_id=acct.id,
                            account_name=acct.display_name,
                            institution_name=acct.institution.name,
                            account_type=acct.account_type,
                            currency=acct.currency,
                            month=m,
                            earliest_date=m_start,
                            latest_date=m_end,
                            provisional_count=0,
                            verified_count=len(verif_txs),
                            is_current_month=False,
                            status="partial",
                        )
                    )
                continue

            # Past month with zero transactions and no statement overlap:
            # mark missing if it falls after the account's latest uploaded statement
            if last_verified_month is not None and last_verified_month < m < current_month:
                month_status[m] = "needs_statement"
                months_needing += 1
                action_needed.append(
                    UnverifiedMonthGap(
                        account_id=acct.id,
                        account_name=acct.display_name,
                        institution_name=acct.institution.name,
                        account_type=acct.account_type,
                        currency=acct.currency,
                        month=m,
                        earliest_date=m_start,
                        latest_date=m_end,
                        provisional_count=0,
                        verified_count=0,
                        is_current_month=False,
                        status="needs_statement",
                    )
                )

        summaries.append(
            AccountCoverageSummary(
                account_id=acct.id,
                account_name=acct.display_name,
                institution_name=acct.institution.name,
                account_type=acct.account_type,
                currency=acct.currency,
                statement_count=len(acct_stmts),
                last_verified_date=last_verified_date,
                months_needing_statements=months_needing,
                provisional_tx_count=prov_total,
                verified_tx_count=verif_total,
                month_status=month_status,
            )
        )

    # Sort action_needed most-recent month first, then by account name
    action_needed.sort(key=lambda g: (g.month, g.account_name), reverse=True)
    in_progress.sort(key=lambda g: g.account_name)

    return MissingStatementsResponse(
        current_month=current_month,
        all_months=all_months,
        action_needed=action_needed,
        in_progress=in_progress,
        accounts=summaries,
    )
