"""
Query tools for Finny's chat: lets the LLM look up any part of the owner's full history
(every transaction since the first one, not just this month) instead of answering from a
small precomputed snapshot.

Numbers follow the dashboard's rules (dashboard/lib/finny/data.ts) so both agree:
- amount is the owner's share: what others owe on a split bill is taken off;
- a refund that matches an earlier charge (same card, currency and amount, within 30 days
  before it) cancels that charge;
- the "Exclusions" category (big one-offs such as tuition) never counts towards totals;
- merchants show the owner's custom name (merchant_rules.display_name).
SGD and INR are always reported separately.
"""

import calendar
import json
import logging
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from db import get_client, get_budget, get_outstanding_splits

log = logging.getLogger(__name__)

SGT = timezone(timedelta(hours=8))
EXCLUDED = "Exclusions"
PAGE = 1000
_CACHE_TTL = 60

_cache: dict[str, tuple[float, object]] = {}


def _cached(key: str, loader):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    value = loader()
    _cache[key] = (time.time(), value)
    return value


def _paged(build) -> list[dict]:
    out: list[dict] = []
    for off in range(0, 1_000_000, PAGE):
        rows = build().range(off, off + PAGE - 1).execute().data or []
        out.extend(rows)
        if len(rows) < PAGE:
            return out
    return out


def _rules() -> dict[str, dict]:
    def load():
        try:
            rows = get_client().table("merchant_rules").select("merchant, display_name").execute().data
        except Exception:
            return {}
        return {r["merchant"]: r for r in rows or []}
    return _cached("rules", load)


def _owed() -> dict[str, tuple[float, int]]:
    """transaction_id -> (what others owe in total, number of people)."""
    def load():
        owed: dict[str, list] = {}
        try:
            rows = _paged(lambda: get_client().table("transaction_splits").select("transaction_id, share_amount"))
        except Exception:
            return {}
        for r in rows:
            cur = owed.setdefault(r["transaction_id"], [0.0, 0])
            cur[0] += float(r["share_amount"] or 0)
            cur[1] += 1
        return {k: (v[0], v[1]) for k, v in owed.items()}
    return _cached("owed", load)


def _refunds() -> list[dict]:
    def load():
        try:
            return get_client().table("incoming").select("card, currency, amount, txn_date") \
                .eq("kind", "refund").execute().data or []
        except Exception:
            return []
    return _cached("refunds", load)


def today_sgt() -> str:
    return datetime.now(SGT).strftime("%Y-%m-%d")


# ── Loading and cleaning rows ─────────────────────────────────

def _clean(row: dict, rules: dict, owed: dict) -> dict:
    total = round(float(row["amount"]), 2)
    o = owed.get(row["id"])
    rule = rules.get(row.get("merchant") or "")
    tag = row.get("user_tag")
    return {
        "id": row["id"],
        "date": row["txn_date"],
        "time": row.get("txn_time"),
        "card": row["card"],
        "currency": row["currency"],
        "amount": max(0.0, round(total - o[0], 2)) if o else total,
        "total_amount": total,
        "split_with": o[1] if o else 0,
        "merchant": (rule or {}).get("display_name") or row.get("merchant") or "Unknown",
        "raw_merchant": row.get("merchant") or "",
        "category": row.get("category") or "Transfers & Misc",
        "tag": tag if tag and not tag.startswith("__") else None,
        "orig_currency": row.get("orig_currency"),
        "orig_amount": row.get("orig_amount"),
    }


def _reversed_ids(rows: list[dict]) -> set[str]:
    by_key: dict[str, list[dict]] = defaultdict(list)
    for t in rows:
        by_key[f"{t['card']}|{t['currency']}|{t['total_amount']:.2f}"].append(t)
    used: set[str] = set()
    for r in sorted(_refunds(), key=lambda r: r["txn_date"]):
        lo = (date.fromisoformat(r["txn_date"]) - timedelta(days=30)).isoformat()
        cands = [t for t in by_key.get(f"{r['card']}|{r['currency']}|{float(r['amount']):.2f}", [])
                 if t["id"] not in used and lo <= t["date"] <= r["txn_date"]]
        if cands:
            used.add(max(cands, key=lambda t: t["date"])["id"])
    return used


def load_rows(f: dict) -> list[dict]:
    """Every transaction matching the filters, cleaned. Each row carries `counted`: whether
    it counts towards spending (False for Exclusions and refunded charges)."""
    rules, owed = _rules(), _owed()
    cols = "id, card, currency, amount, merchant, category, txn_date, txn_time, user_tag, orig_currency, orig_amount"

    def build():
        q = get_client().table("transactions").select(cols)
        if f.get("from"):
            q = q.gte("txn_date", f["from"])
        if f.get("to"):
            q = q.lte("txn_date", f["to"])
        if f.get("card"):
            q = q.eq("card", f["card"].lower())
        if f.get("currency"):
            q = q.eq("currency", f["currency"].upper())
        if f.get("category"):
            q = q.eq("category", f["category"])
        return q.order("txn_date").order("id")

    # Refunds are matched against these rows before the text filters below, like the dashboard.
    rows = [_clean(r, rules, owed) for r in _paged(build)]
    reversed_ids = _reversed_ids(rows)

    merchant = (f.get("merchant") or "").lower().strip()
    tag = (f.get("tag") or "").lower().strip()
    lo, hi = f.get("min_amount"), f.get("max_amount")
    out = []
    for t in rows:
        if merchant and merchant not in t["merchant"].lower() and merchant not in t["raw_merchant"].lower():
            continue
        if tag and (t["tag"] or "").lower() != tag:
            continue
        if lo is not None and t["amount"] < lo:
            continue
        if hi is not None and t["amount"] > hi:
            continue
        t["refunded"] = t["id"] in reversed_ids
        t["counted"] = not t["refunded"] and t["category"] != EXCLUDED
        out.append(t)
    return out


def _counted(rows: list[dict], f: dict) -> list[dict]:
    keep_excluded = f.get("include_excluded") or f.get("category") == EXCLUDED
    return [t for t in rows if not t["refunded"] and (keep_excluded or t["category"] != EXCLUDED)]


# ── Tools ─────────────────────────────────────────────────────

def _group_key(t: dict, by: str) -> str:
    d = t["date"]
    if by == "day":
        return d
    if by == "week":
        dd = date.fromisoformat(d)
        return (dd - timedelta(days=dd.weekday())).isoformat()
    if by == "month":
        return d[:7]
    if by == "year":
        return d[:4]
    if by == "weekday":
        return calendar.day_name[date.fromisoformat(d).weekday()]
    if by == "tag":
        return t["tag"] or "(untagged)"
    return t[by]


TIME_GROUPS = {"day", "week", "month", "year"}


def spending_summary(args: dict) -> dict:
    rows = _counted(load_rows(args), args)
    by = args.get("group_by") or "none"
    top = max(1, min(int(args.get("top") or 15), 100))
    sort = args.get("sort") or ("chronological" if by in TIME_GROUPS else "total_desc")
    result: dict = {"filters": {k: v for k, v in args.items() if v not in (None, "")}}
    for ccy in sorted({t["currency"] for t in rows}):
        sub = [t for t in rows if t["currency"] == ccy]
        total = round(sum(t["amount"] for t in sub), 2)
        entry: dict = {"total": total, "count": len(sub),
                       "first_date": sub[0]["date"], "last_date": sub[-1]["date"]}
        if by != "none":
            groups: dict[str, list] = defaultdict(lambda: [0.0, 0])
            for t in sub:
                g = groups[_group_key(t, by)]
                g[0] += t["amount"]
                g[1] += 1
            items = [{"key": k, "total": round(v[0], 2), "count": v[1],
                      "share_pct": round(v[0] / total * 100, 1) if total else 0} for k, v in groups.items()]
            if sort == "total_asc":
                items.sort(key=lambda g: g["total"])
            elif sort == "chronological":
                items.sort(key=lambda g: g["key"])
            else:
                items.sort(key=lambda g: -g["total"])
            entry["group_count"] = len(items)
            if by in TIME_GROUPS:
                entry["average_per_" + by + "_with_spending"] = round(total / len(items), 2) if items else 0
            if len(items) > top:
                entry["groups_truncated_to"] = top
                items = items[-top:] if sort == "chronological" else items[:top]
            entry["groups"] = items
        result[ccy] = entry
    if not rows:
        result["note"] = "No spending matches these filters."
    return result


def list_transactions(args: dict) -> dict:
    rows = load_rows(args)
    if not args.get("include_excluded") and args.get("category") != EXCLUDED:
        rows = [t for t in rows if t["category"] != EXCLUDED]
    sort = args.get("sort") or "date_desc"
    if sort == "date_asc":
        pass  # already chronological
    elif sort == "amount_desc":
        rows = sorted(rows, key=lambda t: -t["amount"])
    elif sort == "amount_asc":
        rows = sorted(rows, key=lambda t: t["amount"])
    else:
        rows = rows[::-1]
    limit = max(1, min(int(args.get("limit") or 20), 100))
    keep = ("date", "time", "card", "currency", "amount", "merchant", "category", "tag")
    items = []
    for t in rows[:limit]:
        item = {k: t[k] for k in keep if t.get(k) is not None}
        if t["split_with"]:
            item["total_amount"], item["split_with"] = t["total_amount"], t["split_with"]
        if t["refunded"]:
            item["refunded"] = True
        if t.get("orig_currency"):
            item["paid_abroad"] = f"{t['orig_currency']} {t['orig_amount']}"
        items.append(item)
    return {"matching": len(rows), "returned": len(items), "transactions": items}


def money_in(args: dict) -> dict:
    def build():
        q = get_client().table("incoming").select("card, currency, amount, counterparty, kind, txn_date")
        if args.get("from"):
            q = q.gte("txn_date", args["from"])
        if args.get("to"):
            q = q.lte("txn_date", args["to"])
        if args.get("kind"):
            q = q.eq("kind", args["kind"])
        return q.order("txn_date", desc=True)
    rows = _paged(build)
    who = (args.get("counterparty") or "").lower()
    if who:
        rows = [r for r in rows if who in (r.get("counterparty") or "").lower()]
    totals: dict = defaultdict(lambda: defaultdict(float))
    for r in rows:
        totals[r["currency"]][r["kind"]] += float(r["amount"])
    limit = max(1, min(int(args.get("limit") or 20), 100))
    return {
        "note": "own_transfer is the owner moving their own money (top-ups), not income.",
        "totals_by_currency_and_kind": {c: {k: round(v, 2) for k, v in d.items()} for c, d in totals.items()},
        "count": len(rows),
        "items": rows[:limit],
    }


def budget_status(args: dict) -> dict:
    """Monthly budget, spent so far, runway and what's left per day, for the current month."""
    today = today_sgt()
    month = today[:7]
    yr, mo, day = int(today[:4]), int(today[5:7]), int(today[8:])
    days_in_month = calendar.monthrange(yr, mo)[1]
    rows = _counted(load_rows({"from": f"{month}-01", "to": today}), {})
    out: dict = {"today": today, "day_of_month": day, "days_in_month": days_in_month}
    for ccy in ("SGD", "INR"):
        spent = round(sum(t["amount"] for t in rows if t["currency"] == ccy), 2)
        spent_today = round(sum(t["amount"] for t in rows if t["currency"] == ccy and t["date"] == today), 2)
        budget = get_budget("month", month, ccy)
        daily = get_budget("day", today, ccy)
        e: dict = {"spent_this_month": spent, "spent_today": spent_today,
                   "monthly_budget": budget, "todays_daily_budget": daily}
        if daily:
            e["left_today"] = round(daily - spent_today, 2)
        if budget:
            remaining = budget - spent
            days_left_incl_today = days_in_month - day + 1
            pace = spent / day if day else 0
            e.update({
                "remaining_this_month": round(remaining, 2),
                "average_per_day_so_far": round(pace, 2),
                "projected_month_end": round(pace * days_in_month, 2),
                "can_spend_per_day_for_rest_of_month": round(max(remaining, 0) / days_left_incl_today, 2),
                "days_left_including_today": days_left_incl_today,
            })
        else:
            e["note"] = f"No monthly {ccy} budget set (say e.g. 'Monthly {ccy} budget is 1500')."
        out[ccy] = e
    return out


def who_owes_me(args: dict) -> dict:
    return {"note": "Settling up and reminders are Manny's job.",
            "pending": [{"name": r["name"], "currency": r["currency"], "owes": round(r["total"], 2),
                         "transactions": r["count"]} for r in get_outstanding_splits()]}


def data_coverage() -> dict:
    db = get_client()
    first = db.table("transactions").select("txn_date").order("txn_date").limit(1).execute().data
    last = db.table("transactions").select("txn_date").order("txn_date", desc=True).limit(1).execute().data
    count = db.table("transactions").select("id", count="exact").limit(1).execute().count
    cards = db.table("cards").select("card, currency").eq("active", True).execute().data or []
    return {"first": first[0]["txn_date"] if first else None, "last": last[0]["txn_date"] if last else None,
            "count": count, "cards": cards}


# ── Tool definitions for the Anthropic API ────────────────────

_FILTERS = {
    "from": {"type": "string", "description": "Start date inclusive, YYYY-MM-DD (SGT). Omit for the very first transaction."},
    "to": {"type": "string", "description": "End date inclusive, YYYY-MM-DD (SGT). Omit for today."},
    "currency": {"type": "string", "enum": ["SGD", "INR"]},
    "card": {"type": "string", "description": "Card slug, e.g. dbs, wise, scapia, axis, ixigo"},
    "category": {"type": "string", "description": "Exact category: Food & Drink, Transport, Shopping, Subscriptions, Health & Fitness, Travel, Utilities & Bills, Rent & Housing, Entertainment, Education, Gifts, Transfers & Misc, Exclusions"},
    "merchant": {"type": "string", "description": "Case-insensitive merchant name substring, e.g. 'grab'"},
    "tag": {"type": "string", "description": "User tag, exact (case-insensitive), e.g. 'coffee'"},
    "min_amount": {"type": "number"},
    "max_amount": {"type": "number"},
    "include_excluded": {"type": "boolean", "description": "Also count the Exclusions category (big one-offs the owner keeps out of spending). Only if asked."},
}

TOOLS = [
    {
        "name": "spending_summary",
        "description": (
            "Totals over ANY date range of the owner's full history (all-time if no dates), per currency, "
            "optionally grouped. Use for: spend on a day/month/year, costliest or cheapest day/week/month ever "
            "(group_by=day sort=total_desc top=5), trends (group_by=month, chronological), top merchants/"
            "categories, spend by weekday, how much on X since Y. Days with no spending don't appear as groups."
        ),
        "input_schema": {"type": "object", "properties": {
            **_FILTERS,
            "group_by": {"type": "string", "enum": ["none", "day", "week", "month", "year", "weekday",
                                                     "category", "merchant", "card", "tag"]},
            "sort": {"type": "string", "enum": ["total_desc", "total_asc", "chronological"],
                     "description": "Default: chronological for day/week/month/year, else total_desc."},
            "top": {"type": "integer", "description": "Max groups to return (default 15, max 100). With chronological it keeps the most recent."},
        }},
    },
    {
        "name": "list_transactions",
        "description": "Individual transactions from the full history matching the filters: what was bought on a date, biggest purchases ever, every Grab ride in March, etc.",
        "input_schema": {"type": "object", "properties": {
            **_FILTERS,
            "sort": {"type": "string", "enum": ["date_desc", "date_asc", "amount_desc", "amount_asc"]},
            "limit": {"type": "integer", "description": "Default 20, max 100"},
        }},
    },
    {
        "name": "money_in",
        "description": "Money received (salary, transfers from people, refunds, own top-ups) over any date range, with totals per currency and kind.",
        "input_schema": {"type": "object", "properties": {
            "from": _FILTERS["from"], "to": _FILTERS["to"],
            "kind": {"type": "string", "enum": ["salary", "transfer", "refund", "own_transfer"]},
            "counterparty": {"type": "string", "description": "Case-insensitive substring of who paid"},
            "limit": {"type": "integer"},
        }},
    },
    {
        "name": "budget_status",
        "description": "This month's budgets: spent so far, remaining, daily pace, projected month-end and how much can be spent per day for the rest of the month. Use for 'how much more can I spend'.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "who_owes_me",
        "description": "Unsettled bill splits: what each person owes the owner, per currency.",
        "input_schema": {"type": "object", "properties": {}},
    },
]

_HANDLERS = {
    "spending_summary": spending_summary,
    "list_transactions": list_transactions,
    "money_in": money_in,
    "budget_status": budget_status,
    "who_owes_me": who_owes_me,
}


def run_tool(name: str, args: dict) -> tuple[str, bool]:
    """Returns (JSON result, is_error)."""
    try:
        fn = _HANDLERS[name]
        return json.dumps(fn(args or {}), default=str, ensure_ascii=False), False
    except Exception as exc:
        log.error("Finny tool %s failed: %s", name, exc)
        return json.dumps({"error": str(exc)[:300]}), True
