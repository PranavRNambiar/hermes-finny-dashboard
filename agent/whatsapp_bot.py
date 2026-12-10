"""
Finny on WhatsApp — receives your messages through the WhatsApp Business Cloud API webhook
and answers them exactly like the Telegram bot does (telegram_bot.dispatch): commands,
questions, budgets, splits and tags, including replies to transaction notifications.
Voice notes are transcribed (voice.py, Whisper on Groq) and handled like typed text.

WhatsApp pushes messages to a public HTTPS webhook instead of being polled, so this runs a
small HTTP server on :8080. On Fly that is the app's http_service, so the webhook URL is
https://<app>.fly.dev/webhook. GET /health answers "ok", so it also keeps the machine alive.
If WhatsApp isn't configured it only serves /health.

Env: WHATSAPP_ACCESS_TOKEN, WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_TO (your number, digits),
     WHATSAPP_VERIFY_TOKEN, WHATSAPP_APP_SECRET, optional WHATSAPP_PORT (default 8080),
     GROQ_API_KEY for voice notes.
See WHATSAPP.md at the repo root for setup.
"""

import log_redact  # noqa: F401  (keeps Telegram bot tokens out of the logs)
import hashlib
import hmac
import json
import logging
import os
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

REQUIRED = ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_TO",
            "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET")

# WhatsApp has no slash-command menu, so a message that is just a command word works too.
COMMANDS = {"today", "mtd", "last", "digest", "weekly", "dashboard", "scan", "runway", "waste", "budget"}

# Meta re-delivers a webhook if it doesn't get a 200 quickly; remember recent message ids.
_seen: "OrderedDict[str, None]" = OrderedDict()
_seen_lock = threading.Lock()


def configured() -> bool:
    return all(os.environ.get(v) for v in REQUIRED)


def _already_seen(msg_id: str) -> bool:
    with _seen_lock:
        if msg_id in _seen:
            return True
        _seen[msg_id] = None
        while len(_seen) > 500:
            _seen.popitem(last=False)
        return False


def _digits(number: str) -> str:
    return "".join(ch for ch in number if ch.isdigit())


def as_command(text: str) -> str:
    """'today' → '/today', 'Last 5' → '/last 5'; anything else unchanged."""
    parts = text.split()
    if parts and not text.startswith("/") and parts[0].lower() in COMMANDS and len(parts) <= 2:
        return "/" + parts[0].lower() + (" " + parts[1] if len(parts) == 2 else "")
    return text


def verify_signature(body: bytes, header: str | None) -> bool:
    secret = os.environ.get("WHATSAPP_APP_SECRET", "")
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def handle_message(msg: dict) -> None:
    import telegram_bot  # heavy import (DB + LLM helpers); loaded on first message
    from db import get_transaction_by_whatsapp_id

    sender = msg.get("from", "")
    if _digits(sender) != _digits(os.environ["WHATSAPP_TO"]):
        log.warning("Ignoring WhatsApp message from unknown number %s", sender)
        return
    if _already_seen(msg.get("id", "")):
        return
    chat_id = telegram_bot.WA_PREFIX + sender
    kind = msg.get("type")
    if kind == "text":
        text = msg["text"]["body"].strip()
    elif kind == "audio":
        # Voice note: transcribe, show what was heard (so mishearings are obvious), then
        # treat it exactly like a typed message.
        import voice
        try:
            text = voice.voice_to_text(msg["audio"]["id"])
        except voice.VoiceError as exc:
            telegram_bot.send(chat_id, str(exc))
            return
        log.info("WhatsApp voice note transcribed (%d chars)", len(text))
        telegram_bot.send(chat_id, f"🎙️ Heard: “{text}”")
        # Whisper adds sentence punctuation: "Today." should still work as a command.
        bare = text.rstrip(".!?").strip()
        if as_command(bare) != bare:
            text = bare
    else:
        telegram_bot.send(chat_id, "I can read text messages and voice notes.")
        return

    if not text:
        return
    replied_wamid = (msg.get("context") or {}).get("id")
    replied_txn = None
    if replied_wamid:
        try:
            replied_txn = get_transaction_by_whatsapp_id(replied_wamid)
        except Exception as exc:
            log.error("Couldn't look up replied-to WhatsApp message: %s", exc)
    if not replied_txn:
        text = as_command(text)

    log.info("WhatsApp received: %r (reply=%s)", text, bool(replied_wamid))
    # WhatsApp's webhook doesn't include the quoted text, so reply_context is only known
    # when the reply was to a transaction notification.
    reply_context = None
    if replied_txn:
        reply_context = f"{replied_txn.get('merchant')} {replied_txn.get('amount')} {replied_txn.get('currency')}"
    telegram_bot.dispatch(chat_id, text, replied_txn=replied_txn, reply_context=reply_context)


def process_payload(payload: dict) -> None:
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):  # delivery "statuses" ignored
                try:
                    handle_message(msg)
                except Exception as exc:
                    log.error("WhatsApp message handling failed: %s", exc)


class WebhookHandler(BaseHTTPRequestHandler):
    def _reply(self, code: int, body: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if url.path != "/webhook" or not configured():
            return self._reply(200, "ok")  # health check (Fly) and anything else
        q = parse_qs(url.query)
        token = q.get("hub.verify_token", [""])[0]
        if (q.get("hub.mode", [""])[0] == "subscribe" and token
                and hmac.compare_digest(token, os.environ["WHATSAPP_VERIFY_TOKEN"])):
            log.info("WhatsApp webhook verified by Meta")
            return self._reply(200, q.get("hub.challenge", [""])[0])
        return self._reply(403)

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/webhook" or not configured():
            return self._reply(404)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if not verify_signature(body, self.headers.get("X-Hub-Signature-256")):
            log.warning("Rejected WhatsApp webhook with a bad signature")
            return self._reply(401)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return self._reply(400)
        # Acknowledge first, work after: answers can take longer than Meta waits.
        self._reply(200)
        threading.Thread(target=process_payload, args=(payload,), daemon=True).start()

    def log_message(self, fmt: str, *args) -> None:
        pass  # no access logs (health checks are frequent)


def main() -> None:
    port = int(os.environ.get("WHATSAPP_PORT", "8080"))
    if configured():
        log.info("Finny WhatsApp webhook listening on :%d/webhook", port)
    else:
        log.info("WhatsApp not configured — serving only /health on :%d", port)
    ThreadingHTTPServer(("0.0.0.0", port), WebhookHandler).serve_forever()


if __name__ == "__main__":
    main()
