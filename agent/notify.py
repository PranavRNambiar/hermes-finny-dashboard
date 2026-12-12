"""Shared send helpers for Finny: Telegram, plus WhatsApp when it is switched on.

NOTIFY_CHANNELS picks where Finny's own messages go (transaction pings, incoming money,
nudges, digests, weekly reviews): "telegram" (default), "whatsapp", or "telegram,whatsapp".
The per-message switches on the web app's Finny bot page (bot_settings) apply to every channel.
Manny stays on Telegram only.
"""
import log_redact  # noqa: F401  (keeps Telegram bot tokens out of the logs)
import html
import os
import logging
import re
import httpx

log = logging.getLogger(__name__)

MAX_LEN = 4096  # Telegram and WhatsApp both cap a text message at 4096 characters


def channels() -> list[str]:
    raw = os.environ.get("NOTIFY_CHANNELS", "telegram")
    return [c.strip().lower() for c in raw.split(",") if c.strip()]


def whatsapp_enabled() -> bool:
    return "whatsapp" in channels() and bool(
        os.environ.get("WHATSAPP_ACCESS_TOKEN")
        and os.environ.get("WHATSAPP_PHONE_NUMBER_ID")
        and os.environ.get("WHATSAPP_TO")
    )


def _send_telegram(chat_id: str | int, text: str, parse_mode: str | None = None) -> int | None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload: dict = {"chat_id": chat_id, "text": text}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    try:
        resp = httpx.post(url, json=payload, timeout=15)
        resp.raise_for_status()
        return resp.json()["result"]["message_id"]
    except Exception as exc:
        log.error("Telegram send failed: %s", exc)
        return None


def send(chat_id: str | int, text: str, kind: str = "bot", force: bool = False,
         txn_id: str | None = None) -> int | None:
    """Send one of Finny's messages to every channel in NOTIFY_CHANNELS.
    Returns the Telegram message_id (None if Telegram is off or failed), as before.
    `kind` is checked against the Finny bot switches (bot_settings); `force` skips that
    check for on-demand sends the owner asked for. `txn_id`, when the message announces a
    transaction, lets a WhatsApp reply to it be matched back (split / tag), as on Telegram."""
    from bot_settings import enabled
    if not force and not enabled(kind):
        log.info("%s message suppressed (switched off)", kind)
        return None

    message_id = None
    if "telegram" in channels() and chat_id:
        message_id = _send_telegram(chat_id, text)

    if whatsapp_enabled():
        try:
            wamid = send_whatsapp(os.environ["WHATSAPP_TO"], text)
            if wamid and txn_id:
                from db import save_whatsapp_message
                save_whatsapp_message(txn_id, wamid)
        except Exception as exc:
            log.error("WhatsApp send failed: %s", exc)
    return message_id


def send_html(text: str, kind: str, force: bool = False, retries: int = 1) -> bool:
    """Send an HTML-formatted message (digest, weekly review) to every channel.
    Returns True if at least one channel got it."""
    from bot_settings import enabled
    if not force and not enabled(kind):
        log.info("%s switched off in the Finny bot settings — not sending", kind)
        return False

    ok = False
    if "telegram" in channels():
        chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        for attempt in range(1, retries + 1):
            if chat_id and _send_telegram(chat_id, text, parse_mode="HTML") is not None:
                log.info("%s sent to Telegram (attempt %d)", kind, attempt)
                ok = True
                break
    if whatsapp_enabled():
        try:
            send_whatsapp(os.environ["WHATSAPP_TO"], text, fmt="html")
            log.info("%s sent to WhatsApp", kind)
            ok = True
        except Exception as exc:
            log.error("WhatsApp send of %s failed: %s", kind, exc)
    if not ok:
        log.error("%s delivery failed on every channel", kind)
    return ok


# ── WhatsApp (Meta WhatsApp Business Cloud API) ──────────────────────────────

def to_whatsapp_format(text: str, fmt: str = "plain") -> str:
    """Telegram HTML → WhatsApp's *bold* _italic_ ~strike~ ```mono``` syntax."""
    if fmt == "html":
        text = re.sub(r"</?(b|strong)>", "*", text, flags=re.I)
        text = re.sub(r"</?(i|em)>", "_", text, flags=re.I)
        text = re.sub(r"</?(s|strike|del)>", "~", text, flags=re.I)
        text = re.sub(r"</?(code|pre)>", "```", text, flags=re.I)
        text = re.sub(r'<a\s+href="([^"]*)"\s*>(.*?)</a>', r"\2 (\1)", text, flags=re.I | re.S)
        text = re.sub(r"<[^>]+>", "", text)
        text = html.unescape(text)
    else:
        # LLM answers often use Markdown; WhatsApp bold is *one* star, italics _one_ underscore.
        text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text, flags=re.S)
        text = re.sub(r"__(.+?)__", r"_\1_", text, flags=re.S)
        text = re.sub(r"^#{1,6}\s+(.+)$", r"*\1*", text, flags=re.M)
        text = re.sub(r"^[ \t]*(-{3,}|\*{3,}|_{3,})[ \t]*\n?", "", text, flags=re.M)
        text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def _chunks(text: str, size: int = MAX_LEN) -> list[str]:
    """Split on line breaks so each piece fits in one message."""
    if len(text) <= size:
        return [text]
    parts, current = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:size])
            line = line[size:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > size:
            parts.append(current)
            current = line
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def _wa_post(payload: dict) -> httpx.Response:
    version = os.environ.get("WHATSAPP_API_VERSION", "v21.0")
    url = f"https://graph.facebook.com/{version}/{os.environ['WHATSAPP_PHONE_NUMBER_ID']}/messages"
    headers = {"Authorization": f"Bearer {os.environ['WHATSAPP_ACCESS_TOKEN']}"}
    return httpx.post(url, json=payload, headers=headers, timeout=15)


# Meta's error code when more than 24h have passed since you last messaged the bot:
# outside that window only pre-approved template messages are delivered.
_WA_WINDOW_CLOSED = 131047


def send_whatsapp(to: str, text: str, fmt: str = "plain") -> str | None:
    """Send a text message. Returns the WhatsApp message id (wamid) of the last piece.
    If the 24-hour window is closed and WHATSAPP_FALLBACK_TEMPLATE is set, sends that
    template instead (it should ask you to reply, which re-opens the window)."""
    wamid = None
    for chunk in _chunks(to_whatsapp_format(text, fmt)):
        resp = _wa_post({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"body": chunk, "preview_url": False},
        })
        if resp.status_code < 400:
            wamid = (resp.json().get("messages") or [{}])[0].get("id")
            continue
        try:
            err = resp.json().get("error", {})
        except ValueError:
            err = {}
        if err.get("code") == _WA_WINDOW_CLOSED and os.environ.get("WHATSAPP_FALLBACK_TEMPLATE"):
            log.warning("WhatsApp 24h window closed — sending fallback template instead")
            send_whatsapp_template(to, os.environ["WHATSAPP_FALLBACK_TEMPLATE"])
            return None
        raise RuntimeError(f"WhatsApp send failed ({resp.status_code}): {resp.text}")
    return wamid


def send_whatsapp_template(to: str, template_name: str) -> None:
    resp = _wa_post({
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {"name": template_name,
                     "language": {"code": os.environ.get("WHATSAPP_TEMPLATE_LANG", "en")}},
    })
    if resp.status_code >= 400:
        raise RuntimeError(f"WhatsApp template send failed ({resp.status_code}): {resp.text}")


def send_manny(text: str) -> int | None:
    """Send a message to Manny's Telegram chat. No-op (returns None) if Manny isn't
    provisioned yet (MANNY_BOT_TOKEN/MANNY_CHAT_ID unset), so Finny keeps working."""
    token = os.environ.get("MANNY_BOT_TOKEN")
    chat_id = os.environ.get("MANNY_CHAT_ID")
    if not token or not chat_id:
        return None
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = httpx.post(url, json={"chat_id": chat_id, "text": text}, timeout=15)
        resp.raise_for_status()
        return resp.json()["result"]["message_id"]
    except Exception as exc:
        log.error("Manny send failed: %s", exc)
        return None
