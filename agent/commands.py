"""
Finny's on-demand commands, shared by the Telegram and WhatsApp bots.
Each function returns plain text; the bot decides how to deliver it.

Commands:
  /today   — today's spend so far (partial day)
  /mtd     — month-to-date totals with category breakdown
  /last N  — last N transactions (default 10)
"""

from datetime import datetime, timezone, timedelta

from db import (
    get_transactions_for_date,
    get_mtd_total,
    get_mtd_by_card,
    get_last_n_transactions,
    get_client,
)

SGT = timezone(timedelta(hours=8))

HELP_TEXT = (
    "Finny commands:\n"
    "  /today — today's spend so far\n"
    "  /mtd — month-to-date with categories\n"
    "  /last N — last N transactions (default 10)"
)


def today_text() -> str:
    today = datetime.now(SGT).strftime("%Y-%m-%d")
    txns = get_transactions_for_date(today)

    sgd_total = sum(t["amount"] for t in txns if t["currency"] == "SGD")
    inr_total = sum(t["amount"] for t in txns if t["currency"] == "INR")

    lines = [f"📊 Today so far ({today})", ""]
    lines.append(f"SGD (DBS): S${sgd_total:.2f}")
    lines.append(f"INR (Scapia + Axis): ₹{inr_total:.2f}")

    if txns:
        lines.append("")
        lines.append("Transactions:")
        for t in sorted(txns, key=lambda x: x["amount"], reverse=True)[:8]:
            sym = "S$" if t["currency"] == "SGD" else "₹"
            lines.append(f"  {t['merchant'] or 'Unknown'} — {sym}{t['amount']:.2f} ({t['category']})")
    else:
        lines.append("\nNo transactions yet today.")

    return "\n".join(lines)


def mtd_text() -> str:
    today_sgt = datetime.now(SGT)
    month_label = today_sgt.strftime("%B %Y")

    sgd_mtd = get_mtd_total("SGD")
    inr_mtd = get_mtd_total("INR")
    inr_by_card = get_mtd_by_card("INR")

    # Category breakdown
    db = get_client()
    first_of_month = today_sgt.date().replace(day=1).isoformat()
    today_str = today_sgt.date().isoformat()

    sgd_cats = (
        db.table("transactions")
        .select("category, amount")
        .eq("currency", "SGD")
        .gte("txn_date", first_of_month)
        .lte("txn_date", today_str)
        .execute()
        .data
    )
    inr_cats = (
        db.table("transactions")
        .select("category, amount")
        .eq("currency", "INR")
        .gte("txn_date", first_of_month)
        .lte("txn_date", today_str)
        .execute()
        .data
    )

    def cat_breakdown(rows: list[dict]) -> str:
        totals: dict[str, float] = {}
        for r in rows:
            totals[r["category"]] = totals.get(r["category"], 0.0) + r["amount"]
        return "\n".join(
            f"  {cat}: {v:.2f}"
            for cat, v in sorted(totals.items(), key=lambda x: x[1], reverse=True)
        )

    lines = [f"📅 Month-to-date — {month_label}", ""]
    lines.append(f"SGD (DBS): S${sgd_mtd:.2f}")
    lines.append(cat_breakdown(sgd_cats) or "  (no transactions)")
    lines.append("")
    lines.append(f"INR total: ₹{inr_mtd:.2f}")
    if inr_by_card:
        lines.append(f"  Scapia: ₹{inr_by_card.get('scapia', 0):.2f}  Axis: ₹{inr_by_card.get('axis', 0):.2f}")
    lines.append(cat_breakdown(inr_cats) or "  (no transactions)")

    return "\n".join(lines)


def last_text(n: int = 10) -> str:
    txns = get_last_n_transactions(n)
    if not txns:
        return "No transactions found."
    lines = [f"Last {len(txns)} transactions:", ""]
    for t in txns:
        sym = "S$" if t["currency"] == "SGD" else "₹"
        lines.append(
            f"{t['txn_date']} · {t['merchant'] or 'Unknown'} · {sym}{t['amount']:.2f} · {t['card'].upper()}"
        )
    return "\n".join(lines)


def handle_command(text: str) -> str | None:
    """
    Map an incoming message to a reply. The leading slash is optional, so
    "today", "/today" and "Today" all work (handy on WhatsApp, which has no
    command menu). Returns None for anything that isn't a command.
    """
    parts = text.strip().split()
    if not parts:
        return None
    cmd = parts[0].lower().lstrip("/").split("@")[0]  # Telegram may send /cmd@BotName

    if cmd == "today":
        return today_text()
    if cmd == "mtd":
        return mtd_text()
    if cmd == "last":
        n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 10
        return last_text(min(n, 50))
    if cmd in ("help", "start"):
        return HELP_TEXT
    return None
