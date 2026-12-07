"""Keep Telegram bot tokens out of the logs.

Telegram puts the bot token in the request URL (https://api.telegram.org/bot<token>/...),
and httpx logs every request URL at INFO ("HTTP Request: GET https://api.telegram.org/bot…").
Error messages such as "Telegram send failed: <exception>" can carry the URL too. This
redacts token-shaped text from every log record (message and traceback) in the process.
Installed on import; imported by db.py, which every Telegram-facing process loads.
"""
import logging
import re

_TOKEN = re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{20,}")
_REDACTED = "bot<redacted>"


def redact(text: str) -> str:
    return _TOKEN.sub(_REDACTED, text)


def install() -> None:
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_finny_redacts", False):
        return

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:
            return record
        if _TOKEN.search(message):
            record.msg, record.args = redact(message), None
        if record.exc_info:
            text = logging.Formatter().formatException(record.exc_info)
            if _TOKEN.search(text):
                record.exc_text = redact(text)
        return record

    factory._finny_redacts = True
    logging.setLogRecordFactory(factory)


install()
