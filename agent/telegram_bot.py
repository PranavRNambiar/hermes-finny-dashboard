"""
Finny Telegram bot — listens for on-demand commands.
Run this as a persistent process alongside the cron jobs.

Commands (see commands.py): /today, /mtd, /last N, /help
"""

import logging
import os

import httpx
from dotenv import load_dotenv

from commands import handle_command
from notify import send_telegram

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)


def send(chat_id: str | int, text: str) -> None:
    send_telegram(chat_id, text, fmt="plain", retries=1)


def poll_updates(offset: int, token: str) -> tuple[list[dict], int]:
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    resp = httpx.get(url, params={"offset": offset, "timeout": 30}, timeout=35)
    data = resp.json()
    updates = data.get("result", [])
    new_offset = updates[-1]["update_id"] + 1 if updates else offset
    return updates, new_offset


def main() -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    allowed_chat = os.environ["TELEGRAM_CHAT_ID"]

    log.info("Finny Telegram bot starting…")
    offset = 0

    while True:
        try:
            updates, offset = poll_updates(offset, token)
        except Exception as exc:
            log.error("Failed to get Telegram updates: %s", exc)
            continue

        for update in updates:
            msg = update.get("message") or update.get("edited_message")
            if not msg:
                continue

            chat_id = str(msg["chat"]["id"])
            if chat_id != str(allowed_chat):
                log.warning("Ignoring message from unknown chat %s", chat_id)
                continue

            text = (msg.get("text") or "").strip()
            log.info("Received: %r", text)

            # Telegram keeps its original behaviour: only slash-commands get a reply.
            if not text.startswith("/"):
                continue
            try:
                reply = handle_command(text)
                if reply:
                    send(chat_id, reply)
            except Exception as exc:
                log.error("Error handling command %r: %s", text, exc)
                send(chat_id, "Something went wrong. Check the logs.")


if __name__ == "__main__":
    main()
