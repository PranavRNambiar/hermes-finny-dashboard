"""
Outbound messaging for Finny — sends the same message to every configured channel.

Channels are picked with NOTIFY_CHANNELS (comma-separated), e.g.
    NOTIFY_CHANNELS=telegram            # default, same as before
    NOTIFY_CHANNELS=telegram,whatsapp
    NOTIFY_CHANNELS=whatsapp

Callers say what format their text is in ("markdownv2", "html" or "plain");
each channel converts it to what it understands.
"""

import html
import logging
import os
import re

import httpx

log = logging.getLogger(__name__)

MAX_LEN = 4096  # both Telegram and WhatsApp cap a text message at 4096 chars


# ── Channel selection ──────────────────────────────────────

def enabled_channels() -> list[str]:
    raw = os.environ.get("NOTIFY_CHANNELS", "telegram")
    return [c.strip().lower() for c in raw.split(",") if c.strip()]


def broadcast(text: str, fmt: str = "plain") -> bool:
    """Send `text` to every enabled channel. Returns True if at least one succeeded."""
    ok_any = False
    for channel in enabled_channels():
        try:
            if channel == "telegram":
                send_telegram(os.environ["TELEGRAM_CHAT_ID"], text, fmt)
            elif channel == "whatsapp":
                send_whatsapp(os.environ["WHATSAPP_TO"], text, fmt)
            else:
                log.error("Unknown notify channel %r — skipping", channel)
                continue
            log.info("Sent to %s", channel)
            ok_any = True
        except Exception as exc:
            log.error("Send to %s failed: %s", channel, exc)
    return ok_any


# ── Telegram ───────────────────────────────────────────────

_TG_PARSE_MODE = {"markdownv2": "MarkdownV2", "html": "HTML"}


def send_telegram(chat_id: str | int, text: str, fmt: str = "plain", retries: int = 2) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload: dict = {"chat_id": chat_id, "text": text}
    if fmt in _TG_PARSE_MODE:
        payload["parse_mode"] = _TG_PARSE_MODE[fmt]

    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = httpx.post(url, json=payload, timeout=15)
            resp.raise_for_status()
            return
        except Exception as exc:
            last_exc = exc
            log.error("Telegram send failed (attempt %d): %s", attempt, exc)
    raise RuntimeError(f"Telegram send failed after {retries} attempts") from last_exc


# ── WhatsApp (Meta WhatsApp Business Cloud API) ────────────

def to_whatsapp_format(text: str, fmt: str) -> str:
    """Convert Telegram MarkdownV2 / HTML into WhatsApp's *bold* _italic_ ~strike~ syntax."""
    if fmt == "html":
        text = re.sub(r"</?(b|strong)>", "*", text, flags=re.I)
        text = re.sub(r"</?(i|em)>", "_", text, flags=re.I)
        text = re.sub(r"</?(s|strike|del)>", "~", text, flags=re.I)
        text = re.sub(r"</?(code|pre)>", "```", text, flags=re.I)
        text = re.sub(r'<a\s+href="([^"]*)"\s*>(.*?)</a>', r"\2 (\1)", text, flags=re.I | re.S)
        text = re.sub(r"<[^>]+>", "", text)
        text = html.unescape(text)
    elif fmt == "markdownv2":
        # Links [label](url) → label (url); then drop MarkdownV2 backslash escapes.
        text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
        text = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text)  # \ before any ASCII punctuation
        # MarkdownV2 uses *bold* _italic_ ~strike~ — identical to WhatsApp. Underline (__x__) has no equivalent.
        text = text.replace("__", "")
    return text


def _chunks(text: str, size: int = MAX_LEN) -> list[str]:
    if len(text) <= size:
        return [text]
    parts, current = [], ""
    for line in text.split("\n"):
        while len(line) > size:  # a single very long line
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


def _wa_url() -> str:
    version = os.environ.get("WHATSAPP_API_VERSION", "v21.0")
    phone_number_id = os.environ["WHATSAPP_PHONE_NUMBER_ID"]
    return f"https://graph.facebook.com/{version}/{phone_number_id}/messages"


def _wa_post(payload: dict) -> httpx.Response:
    headers = {"Authorization": f"Bearer {os.environ['WHATSAPP_ACCESS_TOKEN']}"}
    return httpx.post(_wa_url(), json=payload, headers=headers, timeout=15)


# Meta error code for "more than 24 hours since the customer last replied" —
# outside that window only pre-approved template messages are delivered.
_WA_REENGAGEMENT_ERROR = 131047


def send_whatsapp(to: str, text: str, fmt: str = "plain") -> None:
    """
    Send a free-form text message. If Meta rejects it because the 24-hour customer
    service window is closed and WHATSAPP_FALLBACK_TEMPLATE is set, send that
    template instead (it should prompt you to reply, which re-opens the window).
    """
    body = to_whatsapp_format(text, fmt)
    for chunk in _chunks(body):
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"body": chunk, "preview_url": False},
        }
        resp = _wa_post(payload)
        if resp.status_code < 400:
            continue

        err = (resp.json() or {}).get("error", {}) if resp.content else {}
        if err.get("code") == _WA_REENGAGEMENT_ERROR and os.environ.get("WHATSAPP_FALLBACK_TEMPLATE"):
            log.warning("WhatsApp 24h window closed — sending fallback template instead")
            send_whatsapp_template(to, os.environ["WHATSAPP_FALLBACK_TEMPLATE"])
            return
        raise RuntimeError(f"WhatsApp send failed ({resp.status_code}): {resp.text}")


def send_whatsapp_template(to: str, template_name: str) -> None:
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {
            "name": template_name,
            "language": {"code": os.environ.get("WHATSAPP_TEMPLATE_LANG", "en")},
        },
    }
    resp = _wa_post(payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"WhatsApp template send failed ({resp.status_code}): {resp.text}")
