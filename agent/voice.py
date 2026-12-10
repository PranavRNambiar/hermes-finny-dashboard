"""
Voice notes for Finny on WhatsApp: download the audio from Meta, transcribe it with
Whisper on Groq, and hand the text back so it is handled like a typed message.

Env: WHATSAPP_ACCESS_TOKEN (to download the media), GROQ_API_KEY (transcription),
     optional WHISPER_MODEL (default whisper-large-v3-turbo).
"""

import logging
import os

import httpx

log = logging.getLogger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MAX_BYTES = 20 * 1024 * 1024  # well under Groq's upload limit; a voice note is ~10-100 KB
# Words Whisper might otherwise mishear; a prompt nudges spelling, it doesn't constrain it.
VOCAB = ("Finny. How much did I spend today, this month, on food, on Grab? Budget, runway, "
         "SGD, INR, rupees, dollars, DBS, Scapia, Wise, Axis, Ixigo, PayNow, PayLah.")


class VoiceError(Exception):
    """A voice note couldn't be turned into text; the message is safe to show the user."""


def enabled() -> bool:
    return bool(os.environ.get("GROQ_API_KEY"))


def download_whatsapp_media(media_id: str) -> tuple[bytes, str]:
    """Return (audio bytes, mime type) for a WhatsApp media id."""
    version = os.environ.get("WHATSAPP_API_VERSION", "v21.0")
    headers = {"Authorization": f"Bearer {os.environ['WHATSAPP_ACCESS_TOKEN']}"}
    with httpx.Client(timeout=30) as client:
        meta = client.get(f"https://graph.facebook.com/{version}/{media_id}", headers=headers)
        meta.raise_for_status()
        info = meta.json()
        if int(info.get("file_size") or 0) > MAX_BYTES:
            raise VoiceError("That voice note is too long. Try a shorter one.")
        media = client.get(info["url"], headers=headers)
        media.raise_for_status()
    return media.content, (info.get("mime_type") or "audio/ogg").split(";")[0]


def transcribe(audio: bytes, mime: str) -> str:
    ext = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "m4a",
           "audio/amr": "amr", "audio/wav": "wav", "audio/webm": "webm"}.get(mime, "ogg")
    resp = httpx.post(
        GROQ_URL,
        headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
        data={"model": os.environ.get("WHISPER_MODEL", "whisper-large-v3-turbo"),
              "prompt": VOCAB, "response_format": "json", "temperature": "0"},
        files={"file": (f"voice.{ext}", audio, mime)},
        timeout=60,
    )
    resp.raise_for_status()
    return (resp.json().get("text") or "").strip()


def voice_to_text(media_id: str) -> str:
    """WhatsApp voice note → text. Raises VoiceError with a user-facing message."""
    if not enabled():
        raise VoiceError("Voice notes aren't set up yet (no transcription key). Please type it.")
    try:
        audio, mime = download_whatsapp_media(media_id)
        text = transcribe(audio, mime)
    except VoiceError:
        raise
    except Exception as exc:
        log.error("Voice note transcription failed: %s", exc)
        raise VoiceError("Sorry, I couldn't process that voice note. Try again or type it.") from exc
    if not text:
        raise VoiceError("I couldn't make out any words in that voice note.")
    return text
