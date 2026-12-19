from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.models import (
    Account,
    Category,
    CategoryRule,
    Transaction,
    TransactionCategoryOverride,
    utcnow,
)
from app.services.fx import FxLookupCache
from app.services.money import convert_minor_to_usd_and_jpy, normalize_description

MatchType = Literal["exact", "substring", "regex"]
Direction = Literal["inflow", "outflow"]

_MATCH_SPECIFICITY = {"exact": 0, "regex": 1, "substring": 2}


@dataclass(frozen=True)
class ResolvedCategory:
    category_id: uuid.UUID
    name: str
    group_name: str | None
    source: Literal["override", "rule"]
    rule_id: uuid.UUID | None = None
    reason: str | None = None


@dataclass
class _CompiledRule:
    rule: CategoryRule
    category: Category
    norm_pattern: str
    regex: re.Pattern[str] | None


def _compile_rule(rule: CategoryRule, category: Category) -> _CompiledRule:
    norm_pat = normalize_description(rule.pattern)
    compiled: re.Pattern[str] | None = None
    if rule.match_type == "regex":
        try:
            compiled = re.compile(rule.pattern, re.IGNORECASE)
        except re.error:
            compiled = None
    return _CompiledRule(rule=rule, category=category, norm_pattern=norm_pat, regex=compiled)


def _rule_matches_transaction(
    cr: _CompiledRule,
    tx: Transaction,
    norm_merchant: str | None = None,
    norm_desc: str | None = None,
) -> bool:
    rule = cr.rule
    if rule.account_id is not None and tx.account_id != rule.account_id:
        return False
    if rule.direction == "inflow" and tx.amount_minor <= 0:
        return False
    if rule.direction == "outflow" and tx.amount_minor >= 0:
        return False
    abs_amt = abs(tx.amount_minor)
    if rule.min_amount_minor is not None and abs_amt < rule.min_amount_minor:
        return False
    if rule.max_amount_minor is not None and abs_amt > rule.max_amount_minor:
        return False

    nm = normalize_description(tx.merchant) if norm_merchant is None else norm_merchant
    nd = normalize_description(tx.raw_description) if norm_desc is None else norm_desc

    if rule.match_type == "exact":
        return bool(cr.norm_pattern) and (cr.norm_pattern == nm or cr.norm_pattern == nd)
    if rule.match_type == "substring":
        return bool(cr.norm_pattern) and (cr.norm_pattern in nm or cr.norm_pattern in nd)
    if rule.match_type == "regex" and cr.regex is not None:
        return bool(
            cr.regex.search(tx.merchant)
            or cr.regex.search(tx.raw_description)
            or cr.regex.search(nm)
            or cr.regex.search(nd)
        )
    return False


class CategoryResolver:
    """In-memory batch resolver: override -> first matching rule -> None (uncategorized)."""

    def __init__(self, db: Session) -> None:
        categories = db.execute(select(Category)).scalars().all()
        self._cats_by_id: dict[uuid.UUID, Category] = {c.id: c for c in categories}

        rules = db.execute(
            select(CategoryRule).order_by(CategoryRule.priority.asc(), CategoryRule.created_at.asc())
        ).scalars().all()
        # Tie-break equal priorities by specificity (exact -> regex -> substring)
        rules.sort(key=lambda r: (r.priority, _MATCH_SPECIFICITY.get(r.match_type, 9), r.created_at))
        self._compiled_rules: list[_CompiledRule] = [
            _compile_rule(r, self._cats_by_id[r.category_id])
            for r in rules
            if r.category_id in self._cats_by_id
        ]

        overrides = db.execute(select(TransactionCategoryOverride)).scalars().all()
        self._overrides: dict[uuid.UUID, TransactionCategoryOverride] = {
            o.transaction_id: o for o in overrides if o.category_id in self._cats_by_id
        }

    def resolve(
        self,
        tx: Transaction,
        norm_merchant: str | None = None,
        norm_desc: str | None = None,
    ) -> ResolvedCategory | None:
        ov = self._overrides.get(tx.id)
        if ov is not None:
            cat = self._cats_by_id[ov.category_id]
            return ResolvedCategory(
                category_id=cat.id,
                name=cat.name,
                group_name=cat.group_name,
                source="override",
                reason=ov.reason,
            )

        nm = normalize_description(tx.merchant) if norm_merchant is None else norm_merchant
        nd = normalize_description(tx.raw_description) if norm_desc is None else norm_desc

        for cr in self._compiled_rules:
            if _rule_matches_transaction(cr, tx, nm, nd):
                return ResolvedCategory(
                    category_id=cr.category.id,
                    name=cr.category.name,
                    group_name=cr.category.group_name,
                    source="rule",
                    rule_id=cr.rule.id,
                )
        return None


def resolve_account_by_ref(db: Session, account_ref: str) -> Account:
    """Resolve an account by UUID, statement_key, or case-insensitive display_name/name match."""
    raw = account_ref.strip()
    try:
        uid = uuid.UUID(raw)
        acct = db.get(Account, uid)
        if acct is not None:
            return acct
    except ValueError:
        pass

    accounts = db.execute(select(Account)).scalars().all()
    low = raw.lower()
    for a in accounts:
        if (a.statement_key or "").lower() == low or a.display_name.lower() == low or a.name.lower() == low:
            return a
    matches = [a for a in accounts if low in a.display_name.lower() or low in a.name.lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = ", ".join(a.display_name for a in matches)
        raise ValueError(f"Ambiguous account {account_ref!r}; matches: {names}")
    available = ", ".join(a.display_name for a in accounts)
    raise ValueError(f"Account {account_ref!r} not found. Available: {available}")


def _find_category_by_name_or_id(db: Session, ref: str) -> Category | None:
    raw = ref.strip()
    try:
        uid = uuid.UUID(raw)
        found = db.get(Category, uid)
        if found is not None:
            return found
    except ValueError:
        pass
    return db.execute(
        select(Category).where(func.lower(Category.name) == raw.lower())
    ).scalar_one_or_none()


def _require_category(db: Session, category_ref: str) -> Category:
    cat = _find_category_by_name_or_id(db, category_ref)
    if cat is not None:
        return cat
    existing = db.execute(select(Category.name).order_by(Category.name)).scalars().all()
    hint = ", ".join(existing) if existing else "(none yet — create one with upsert_category first)"
    raise ValueError(f"Category {category_ref!r} not found. Existing categories: {hint}")


def list_categories(db: Session) -> list[dict[str, Any]]:
    cats = db.execute(select(Category).order_by(Category.group_name.nulls_last(), Category.name)).scalars().all()
    rule_counts = dict(
        db.execute(select(CategoryRule.category_id, func.count()).group_by(CategoryRule.category_id)).all()
    )
    override_counts = dict(
        db.execute(
            select(TransactionCategoryOverride.category_id, func.count()).group_by(
                TransactionCategoryOverride.category_id
            )
        ).all()
    )
    return [
        {
            "id": str(c.id),
            "name": c.name,
            "group_name": c.group_name,
            "description": c.description,
            "rule_count": int(rule_counts.get(c.id, 0)),
            "override_count": int(override_counts.get(c.id, 0)),
        }
        for c in cats
    ]


def upsert_category(
    db: Session,
    name: str,
    group_name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Category name cannot be empty")
    clean_group = group_name.strip() if group_name and group_name.strip() else None
    clean_desc = description.strip() if description and description.strip() else None

    existing = _find_category_by_name_or_id(db, clean_name)
    created = False
    if existing is None:
        cat = Category(name=clean_name, group_name=clean_group, description=clean_desc)
        db.add(cat)
        created = True
    else:
        cat = existing
        cat.name = clean_name
        if group_name is not None:
            cat.group_name = clean_group
        if description is not None:
            cat.description = clean_desc
        cat.updated_at = utcnow()
    db.commit()
    db.refresh(cat)
    return {
        "id": str(cat.id),
        "name": cat.name,
        "group_name": cat.group_name,
        "description": cat.description,
        "created": created,
    }


def merge_categories(db: Session, source_ref: str, target_ref: str) -> dict[str, Any]:
    """Reassign all rules and transaction overrides from source_category to target_category, then delete source."""
    source = _require_category(db, source_ref)
    target = _require_category(db, target_ref)
    if source.id == target.id:
        raise ValueError("Source and target categories must be different")

    now = utcnow()
    source_rules = db.execute(select(CategoryRule).where(CategoryRule.category_id == source.id)).scalars().all()
    target_rules = db.execute(select(CategoryRule).where(CategoryRule.category_id == target.id)).scalars().all()
    target_keys = {
        (r.match_type, r.pattern, r.account_id, r.direction, r.min_amount_minor, r.max_amount_minor)
        for r in target_rules
    }

    rules_moved = 0
    rules_deduplicated = 0
    for r in source_rules:
        key = (r.match_type, r.pattern, r.account_id, r.direction, r.min_amount_minor, r.max_amount_minor)
        if key in target_keys:
            db.delete(r)
            rules_deduplicated += 1
        else:
            r.category_id = target.id
            r.updated_at = now
            target_keys.add(key)
            rules_moved += 1

    overrides = db.execute(
        select(TransactionCategoryOverride).where(TransactionCategoryOverride.category_id == source.id)
    ).scalars().all()
    for ov in overrides:
        ov.category_id = target.id
        ov.updated_at = now

    source_name = source.name
    source_id = str(source.id)
    db.flush()
    db.delete(source)
    db.commit()

    return {
        "merged": True,
        "source_id": source_id,
        "source_name": source_name,
        "target_id": str(target.id),
        "target_name": target.name,
        "rules_moved": rules_moved,
        "rules_deduplicated": rules_deduplicated,
        "overrides_moved": len(overrides),
    }


def delete_category(db: Session, category_ref: str) -> dict[str, Any]:
    cat = _require_category(db, category_ref)
    deleted_name = cat.name
    deleted_id = str(cat.id)
    db.delete(cat)
    db.commit()
    return {"deleted": True, "id": deleted_id, "name": deleted_name}


def list_category_rules(db: Session) -> list[dict[str, Any]]:
    rules = db.execute(
        select(CategoryRule)
        .options(joinedload(CategoryRule.category), joinedload(CategoryRule.account))
        .order_by(CategoryRule.priority.asc(), CategoryRule.created_at.asc())
    ).scalars().all()
    return [
        {
            "id": str(r.id),
            "category_name": r.category.name,
            "category_group": r.category.group_name,
            "match_type": r.match_type,
            "pattern": r.pattern,
            "account_id": str(r.account_id) if r.account_id else None,
            "account_name": r.account.display_name if r.account else None,
            "direction": r.direction,
            "min_amount_minor": r.min_amount_minor,
            "max_amount_minor": r.max_amount_minor,
            "priority": r.priority,
        }
        for r in rules
    ]


def upsert_category_rule(
    db: Session,
    match_type: MatchType,
    pattern: str,
    category_name: str,
    account: str | None = None,
    direction: Direction | None = None,
    min_amount_minor: int | None = None,
    max_amount_minor: int | None = None,
    priority: int = 100,
    rule_id: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    if match_type not in ("exact", "substring", "regex"):
        raise ValueError("match_type must be 'exact', 'substring', or 'regex'")
    clean_pattern = pattern.strip()
    if not clean_pattern:
        raise ValueError("pattern cannot be empty")
    if match_type == "regex":
        if clean_pattern.count("|") > 3:
            raise ValueError(
                "Regex pattern has too many '|' alternatives. Create one focused rule per merchant "
                "(prefer 'substring' or 'exact', and use upsert_category_rules to batch-save multiple rules)."
            )
        try:
            re.compile(clean_pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern: {exc}") from exc
    if direction is not None and direction not in ("inflow", "outflow"):
        raise ValueError("direction must be 'inflow', 'outflow', or null")
    if min_amount_minor is not None and max_amount_minor is not None and min_amount_minor > max_amount_minor:
        raise ValueError("min_amount_minor cannot exceed max_amount_minor")

    cat = _require_category(db, category_name)
    acct_obj = resolve_account_by_ref(db, account) if account else None
    acct_id = acct_obj.id if acct_obj else None

    # Preview impact against active transactions
    resolver = CategoryResolver(db)
    candidate_rule = CategoryRule(
        category_id=cat.id,
        match_type=match_type,
        pattern=clean_pattern,
        account_id=acct_id,
        direction=direction,
        min_amount_minor=min_amount_minor,
        max_amount_minor=max_amount_minor,
        priority=priority,
    )
    compiled = _compile_rule(candidate_rule, cat)

    active_txs = db.execute(
        select(Transaction)
        .options(joinedload(Transaction.account))
        .where(Transaction.verification_status != "superseded")
        .order_by(Transaction.transacted_date.desc())
    ).scalars().all()

    matched_txs: list[Transaction] = []
    previously_uncategorized = 0
    for tx in active_txs:
        if _rule_matches_transaction(compiled, tx):
            matched_txs.append(tx)
            if resolver.resolve(tx) is None:
                previously_uncategorized += 1

    samples = [
        {
            "id": str(tx.id),
            "date": tx.transacted_date.isoformat(),
            "account": tx.account.display_name,
            "merchant": tx.merchant,
            "amount_minor": tx.amount_minor,
            "currency": tx.currency,
        }
        for tx in matched_txs[:10]
    ]

    if dry_run:
        return {
            "dry_run": True,
            "saved": False,
            "category_name": cat.name,
            "match_type": match_type,
            "pattern": clean_pattern,
            "account_name": acct_obj.display_name if acct_obj else None,
            "direction": direction,
            "priority": priority,
            "matched_total": len(matched_txs),
            "previously_uncategorized": previously_uncategorized,
            "sample_matches": samples,
        }

    target: CategoryRule | None = None
    if rule_id:
        try:
            target = db.get(CategoryRule, uuid.UUID(rule_id))
        except ValueError as exc:
            raise ValueError(f"Invalid rule_id {rule_id!r}") from exc
        if target is None:
            raise ValueError(f"Category rule {rule_id!r} not found")
    else:
        # Upsert if an identical condition rule already exists
        target = db.execute(
            select(CategoryRule).where(
                CategoryRule.match_type == match_type,
                CategoryRule.pattern == clean_pattern,
                CategoryRule.account_id == acct_id,
                CategoryRule.direction == direction,
                CategoryRule.min_amount_minor == min_amount_minor,
                CategoryRule.max_amount_minor == max_amount_minor,
            )
        ).scalar_one_or_none()

    created = False
    if target is None:
        target = candidate_rule
        db.add(target)
        created = True
    else:
        target.category_id = cat.id
        target.match_type = match_type
        target.pattern = clean_pattern
        target.account_id = acct_id
        target.direction = direction
        target.min_amount_minor = min_amount_minor
        target.max_amount_minor = max_amount_minor
        target.priority = priority
        target.updated_at = utcnow()

    db.commit()
    db.refresh(target)
    return {
        "dry_run": False,
        "saved": True,
        "created": created,
        "id": str(target.id),
        "category_name": cat.name,
        "match_type": target.match_type,
        "pattern": target.pattern,
        "account_name": acct_obj.display_name if acct_obj else None,
        "direction": target.direction,
        "priority": target.priority,
        "matched_total": len(matched_txs),
        "previously_uncategorized": previously_uncategorized,
        "sample_matches": samples,
    }


def upsert_category_rules_batch(
    db: Session,
    rules: list[dict[str, Any]],
    dry_run: bool = True,
) -> dict[str, Any]:
    """Preview or save multiple individual one-merchant category rules in a single batch."""
    if not rules:
        raise ValueError("Provide at least one rule in 'rules'")
    if len(rules) > 200:
        raise ValueError("At most 200 rules may be submitted per batch")

    # Pre-validate every rule up front before writing anything
    validated: list[tuple[Category, Account | None, CategoryRule, _CompiledRule]] = []
    for idx, spec in enumerate(rules):
        match_type = spec.get("match_type", "substring")
        if match_type not in ("exact", "substring", "regex"):
            raise ValueError(f"Rule #{idx}: match_type must be 'exact', 'substring', or 'regex'")
        clean_pattern = str(spec.get("pattern") or "").strip()
        if not clean_pattern:
            raise ValueError(f"Rule #{idx}: pattern cannot be empty")
        if match_type == "regex":
            if clean_pattern.count("|") > 3:
                raise ValueError(
                    f"Rule #{idx}: regex pattern {clean_pattern!r} has too many '|' alternatives; "
                    "split into one focused rule per merchant."
                )
            try:
                re.compile(clean_pattern, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"Rule #{idx}: invalid regex {clean_pattern!r}: {exc}") from exc
        direction = spec.get("direction")
        if direction is not None and direction not in ("inflow", "outflow"):
            raise ValueError(f"Rule #{idx}: direction must be 'inflow', 'outflow', or null")
        min_amt = spec.get("min_amount_minor")
        max_amt = spec.get("max_amount_minor")
        if min_amt is not None and max_amt is not None and min_amt > max_amt:
            raise ValueError(f"Rule #{idx}: min_amount_minor cannot exceed max_amount_minor")

        cat = _require_category(db, str(spec.get("category_name") or ""))
        acct_ref = spec.get("account")
        acct_obj = resolve_account_by_ref(db, str(acct_ref)) if acct_ref else None
        priority = int(spec.get("priority", 100))

        candidate = CategoryRule(
            category_id=cat.id,
            match_type=match_type,
            pattern=clean_pattern,
            account_id=acct_obj.id if acct_obj else None,
            direction=direction,
            min_amount_minor=min_amt,
            max_amount_minor=max_amt,
            priority=priority,
        )
        validated.append((cat, acct_obj, candidate, _compile_rule(candidate, cat)))

    resolver = CategoryResolver(db)
    active_txs = db.execute(
        select(Transaction)
        .options(joinedload(Transaction.account))
        .where(Transaction.verification_status != "superseded")
        .order_by(Transaction.transacted_date.desc())
    ).scalars().all()

    active_txs_norm = [
        (tx, normalize_description(tx.merchant), normalize_description(tx.raw_description))
        for tx in active_txs
    ]

    results: list[dict[str, Any]] = []
    created_count = 0
    updated_count = 0

    for cat, acct_obj, candidate, compiled in validated:
        matched_count = 0
        prev_uncat = 0
        for tx, nm, nd in active_txs_norm:
            if _rule_matches_transaction(compiled, tx, nm, nd):
                matched_count += 1
                if resolver.resolve(tx, nm, nd) is None:
                    prev_uncat += 1

        saved_id: str | None = None
        created = False
        if not dry_run:
            existing = db.execute(
                select(CategoryRule).where(
                    CategoryRule.match_type == candidate.match_type,
                    CategoryRule.pattern == candidate.pattern,
                    CategoryRule.account_id == candidate.account_id,
                    CategoryRule.direction == candidate.direction,
                    CategoryRule.min_amount_minor == candidate.min_amount_minor,
                    CategoryRule.max_amount_minor == candidate.max_amount_minor,
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(candidate)
                db.flush()
                saved_id = str(candidate.id)
                created = True
                created_count += 1
            else:
                existing.category_id = cat.id
                existing.priority = candidate.priority
                existing.updated_at = utcnow()
                saved_id = str(existing.id)
                updated_count += 1

        results.append(
            {
                "id": saved_id,
                "category_name": cat.name,
                "match_type": candidate.match_type,
                "pattern": candidate.pattern,
                "account_name": acct_obj.display_name if acct_obj else None,
                "direction": candidate.direction,
                "priority": candidate.priority,
                "created": created if not dry_run else None,
                "matched_total": matched_count,
                "previously_uncategorized": prev_uncat,
            }
        )

    if not dry_run:
        db.commit()

    return {
        "dry_run": dry_run,
        "saved": not dry_run,
        "total_rules": len(results),
        "created_count": created_count,
        "updated_count": updated_count,
        "rules": results,
    }


def delete_category_rule(db: Session, rule_id: str) -> dict[str, Any]:
    try:
        uid = uuid.UUID(rule_id)
    except ValueError as exc:
        raise ValueError(f"Invalid rule_id {rule_id!r}") from exc
    rule = db.get(CategoryRule, uid)
    if rule is None:
        raise ValueError(f"Category rule {rule_id!r} not found")
    pattern = rule.pattern
    db.delete(rule)
    db.commit()
    return {"deleted": True, "id": str(uid), "pattern": pattern}


def set_transaction_category_override(
    db: Session,
    transaction_ids: list[str],
    category_name: str,
    reason: str | None = None,
) -> dict[str, Any]:
    if not transaction_ids:
        raise ValueError("Provide at least one transaction_id")
    cat = _require_category(db, category_name)

    uuids: list[uuid.UUID] = []
    for raw_id in transaction_ids:
        try:
            uuids.append(uuid.UUID(raw_id.strip()))
        except ValueError as exc:
            raise ValueError(f"Invalid transaction_id {raw_id!r}") from exc

    existing_tx_ids = set(
        db.execute(select(Transaction.id).where(Transaction.id.in_(uuids))).scalars().all()
    )
    missing = [str(u) for u in uuids if u not in existing_tx_ids]
    if missing:
        raise ValueError(f"Transaction(s) not found: {', '.join(missing)}")

    clean_reason = reason.strip() if reason and reason.strip() else None
    updated = 0
    for tx_id in uuids:
        ov = db.get(TransactionCategoryOverride, tx_id)
        if ov is None:
            db.add(TransactionCategoryOverride(transaction_id=tx_id, category_id=cat.id, reason=clean_reason))
        else:
            ov.category_id = cat.id
            ov.reason = clean_reason
            ov.updated_at = utcnow()
        updated += 1
    db.commit()
    return {
        "updated_count": updated,
        "category_name": cat.name,
        "category_group": cat.group_name,
        "reason": clean_reason,
    }


def clear_transaction_category_override(db: Session, transaction_ids: list[str]) -> dict[str, Any]:
    if not transaction_ids:
        raise ValueError("Provide at least one transaction_id")
    uuids: list[uuid.UUID] = []
    for raw_id in transaction_ids:
        try:
            uuids.append(uuid.UUID(raw_id.strip()))
        except ValueError as exc:
            raise ValueError(f"Invalid transaction_id {raw_id!r}") from exc

    rows = db.execute(
        select(TransactionCategoryOverride).where(TransactionCategoryOverride.transaction_id.in_(uuids))
    ).scalars().all()
    for row in rows:
        db.delete(row)
    db.commit()
    return {"cleared_count": len(rows)}


def list_uncategorized_merchants(
    db: Session,
    limit: int = 50,
    min_count: int = 1,
    include_transfers: bool = False,
    start_date: date | None = None,
    end_date: date | None = None,
    currency: Literal["JPY", "USD"] = "JPY",
) -> dict[str, Any]:
    resolver = CategoryResolver(db)
    fx = FxLookupCache(db)

    stmt = (
        select(Transaction)
        .options(joinedload(Transaction.account))
        .where(Transaction.verification_status != "superseded")
    )
    if not include_transfers:
        stmt = stmt.where(Transaction.excluded_from_cashflow.is_(False))
    if start_date:
        stmt = stmt.where(Transaction.transacted_date >= start_date)
    if end_date:
        stmt = stmt.where(Transaction.transacted_date <= end_date)

    txs = db.execute(stmt).scalars().all()
    total_considered = len(txs)
    uncategorized_total = 0

    groups: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "count": 0,
            "display_names": Counter(),
            "accounts": set(),
            "currencies": set(),
            "total_converted": Decimal("0"),
            "min_date": None,
            "max_date": None,
            "samples": [],
        }
    )

    for tx in txs:
        if resolver.resolve(tx) is not None:
            continue
        uncategorized_total += 1
        key = normalize_description(tx.merchant) or normalize_description(tx.raw_description) or "(unknown)"
        g = groups[key]
        g["count"] += 1
        g["display_names"][tx.merchant] += 1
        g["accounts"].add(tx.account.display_name)
        g["currencies"].add(tx.currency)

        rate = fx.rate_on_or_before(tx.transacted_date)
        usd, jpy = convert_minor_to_usd_and_jpy(tx.amount_minor, tx.currency, rate)
        conv = jpy if currency == "JPY" else usd
        if conv is not None:
            g["total_converted"] += conv

        if g["min_date"] is None or tx.transacted_date < g["min_date"]:
            g["min_date"] = tx.transacted_date
        if g["max_date"] is None or tx.transacted_date > g["max_date"]:
            g["max_date"] = tx.transacted_date
        if len(g["samples"]) < 3:
            g["samples"].append(
                {
                    "id": str(tx.id),
                    "date": tx.transacted_date.isoformat(),
                    "amount_minor": tx.amount_minor,
                    "currency": tx.currency,
                    "raw_description": tx.raw_description,
                }
            )

    ranked = sorted(
        (
            (key, g)
            for key, g in groups.items()
            if g["count"] >= min_count
        ),
        key=lambda item: (-item[1]["count"], -abs(item[1]["total_converted"])),
    )

    merchants_out = [
        {
            "normalized_merchant": key,
            "merchant": g["display_names"].most_common(1)[0][0],
            "count": g["count"],
            "total_amount": float(g["total_converted"]),
            "display_currency": currency,
            "accounts": sorted(g["accounts"]),
            "currencies": sorted(g["currencies"]),
            "earliest_date": g["min_date"].isoformat(),
            "latest_date": g["max_date"].isoformat(),
            "samples": g["samples"],
        }
        for key, g in ranked[: max(1, min(limit, 200))]
    ]

    return {
        "total_active_transactions": total_considered,
        "uncategorized_transactions": uncategorized_total,
        "categorized_pct": round(((total_considered - uncategorized_total) / total_considered) * 100, 1)
        if total_considered > 0
        else 100.0,
        "distinct_uncategorized_merchants": len(groups),
        "merchants": merchants_out,
    }
