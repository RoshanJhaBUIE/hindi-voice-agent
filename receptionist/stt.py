"""Owner voice notes -> text with Sarvam STT. Shared by the Telegram and WhatsApp owner chats."""

import os

import httpx
from loguru import logger

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"


async def transcribe(client: httpx.AsyncClient, audio: bytes, mime: str = "audio/ogg") -> str:
    """Empty string if anything fails."""
    try:
        r = await client.post(
            SARVAM_STT_URL,
            headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]},
            files={"file": ("voice.ogg", audio, mime)},
            data={"model": "saaras:v3", "language_code": "hi-IN"},
        )
        r.raise_for_status()
        return r.json().get("transcript", "")
    except (httpx.HTTPError, ValueError, KeyError) as e:
        logger.warning(f"Voice note transcription failed: {e}")
        return ""
