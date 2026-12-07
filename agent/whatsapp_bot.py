"""
Finny WhatsApp bot — receives messages via the WhatsApp Business Cloud API webhook
and answers the same commands as the Telegram bot (see commands.py).

Unlike Telegram (long-polling), WhatsApp pushes messages to a public HTTPS
webhook, so this runs a small HTTP server. Put it behind HTTPS (your host's
proxy, Cloudflare Tunnel, ngrok, …) and register  https://<host>/webhook
in the Meta app dashboard → WhatsApp → Configuration, subscribing to "messages".

Env:
  WHATSAPP_ACCESS_TOKEN      system-user / permanent token
  WHATSAPP_PHONE_NUMBER_ID   the bot's phone number ID (not the number itself)
  WHATSAPP_TO                your own number, international format, digits only (e.g. 6591234567)
  WHATSAPP_VERIFY_TOKEN      any string; type the same one into the Meta dashboard
  WHATSAPP_APP_SECRET        app secret, used to check X-Hub-Signature-256
  WHATSAPP_PORT              default 8080
"""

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

from commands import HELP_TEXT, handle_command
from notify import send_whatsapp

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

# Meta re-delivers a webhook if it doesn't get a 200 quickly; remember recent IDs.
_seen: "OrderedDict[str, None]" = OrderedDict()
_seen_lock = threading.Lock()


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


def verify_signature(body: bytes, header: str | None) -> bool:
    secret = os.environ.get("WHATSAPP_APP_SECRET", "")
    if not secret:
        return False
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def handle_message(msg: dict) -> None:
    sender = msg.get("from", "")
    if _digits(sender) != _digits(os.environ["WHATSAPP_TO"]):
        log.warning("Ignoring WhatsApp message from unknown number %s", sender)
        return
    if _already_seen(msg.get("id", "")):
        return
    if msg.get("type") != "text":
        send_whatsapp(sender, "I only understand text commands.\n\n" + HELP_TEXT)
        return

    text = msg["text"]["body"].strip()
    log.info("Received: %r", text)
    try:
        reply = handle_command(text) or HELP_TEXT
        send_whatsapp(sender, reply)
    except Exception as exc:
        log.error("Error handling command %r: %s", text, exc)
        try:
            send_whatsapp(sender, "Something went wrong. Check the logs.")
        except Exception:
            pass


def process_payload(payload: dict) -> None:
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for msg in value.get("messages", []):  # "statuses" (delivered/read) are ignored
                handle_message(msg)


class WebhookHandler(BaseHTTPRequestHandler):
    def _reply(self, code: int, body: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if url.path == "/health":
            return self._reply(200, "ok")
        if url.path != "/webhook":
            return self._reply(404)
        # Meta's one-time subscription check
        q = parse_qs(url.query)
        mode = q.get("hub.mode", [""])[0]
        token = q.get("hub.verify_token", [""])[0]
        challenge = q.get("hub.challenge", [""])[0]
        if mode == "subscribe" and token and hmac.compare_digest(token, os.environ.get("WHATSAPP_VERIFY_TOKEN", "")):
            log.info("Webhook verified by Meta")
            return self._reply(200, challenge)
        return self._reply(403)

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/webhook":
            return self._reply(404)
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        if not verify_signature(body, self.headers.get("X-Hub-Signature-256")):
            log.warning("Rejected webhook with bad signature")
            return self._reply(401)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return self._reply(400)
        # Acknowledge first, work after — DB + send can take longer than Meta waits.
        self._reply(200)
        threading.Thread(target=process_payload, args=(payload,), daemon=True).start()

    def log_message(self, fmt: str, *args) -> None:  # route access logs through logging
        log.debug(fmt, *args)


def main() -> None:
    for var in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_TO",
                "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET"):
        if not os.environ.get(var):
            raise SystemExit(f"{var} is not set")
    port = int(os.environ.get("WHATSAPP_PORT", "8080"))
    log.info("Finny WhatsApp bot listening on :%d/webhook", port)
    ThreadingHTTPServer(("0.0.0.0", port), WebhookHandler).serve_forever()


if __name__ == "__main__":
    main()
