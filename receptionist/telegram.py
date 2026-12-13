"""Telegram stand-in for WhatsApp (demo channel). A caller opens the bot once, taps "share my number",
and we remember number -> chat id. Bots cannot message a phone number cold; WhatsApp can (with templates)."""

import asyncio
import json
import os
from pathlib import Path

import httpx
from loguru import logger

from receptionist import owner_updates, stt
from receptionist.shop import load_shop
from receptionist.whatsapp import normalize_indian_number

CHATS_FILE = Path(__file__).resolve().parent.parent / "data" / "telegram_chats.json"
TIMEOUT_SECS = 10
POLL_SECS = 30
SHARE_BUTTON = {"keyboard": [[{"text": "Share my number", "request_contact": True}]], "resize_keyboard": True}


def is_configured() -> bool:
    return bool(os.getenv("TELEGRAM_BOT_TOKEN"))


def _api(method: str) -> str:
    return f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"


def _load() -> dict[str, int]:
    try:
        return json.loads(CHATS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def chat_for(number: str) -> int | None:
    """Chat id registered for this number, else the optional TELEGRAM_DEMO_CHAT_ID (any caller -> your chat)."""
    demo = os.getenv("TELEGRAM_DEMO_CHAT_ID")
    return _load().get(number) or (int(demo) if demo else None)


def _remember(number: str, chat_id: int) -> None:
    chats = _load() | {number: chat_id}
    CHATS_FILE.parent.mkdir(exist_ok=True)
    CHATS_FILE.write_text(json.dumps(chats), encoding="utf-8")


async def send_telegram(number: str, text: str, image_url: str = "") -> bool:
    chat_id = chat_for(number)
    if not chat_id:
        logger.warning(f"[Telegram] number {number[-4:]} has not registered with the bot")
        return False
    method, body = ("sendPhoto", {"photo": image_url, "caption": text}) if image_url else ("sendMessage", {"text": text})
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECS) as client:
            r = await client.post(_api(method), json={"chat_id": chat_id, **body})
        if r.status_code >= 400 and image_url:  # photo link rejected: still send the text
            return await send_telegram(number, text)
        if r.status_code >= 400:
            logger.error(f"Telegram send failed {r.status_code}: {r.text[:200]}")
        return r.status_code < 400
    except httpx.HTTPError as e:
        logger.error(f"Telegram send error: {e}")
        return False


def _is_owner(chat_id: int) -> bool:
    owner = normalize_indian_number(os.getenv("OWNER_PHONE", ""))
    return bool(owner) and _load().get(owner) == chat_id


async def _voice_text(client: httpx.AsyncClient, msg: dict) -> str:
    """Owner voice note -> text. Empty string if anything fails."""
    voice = msg.get("voice")
    if not voice:
        return ""
    try:
        info = (await client.get(_api("getFile"), params={"file_id": voice["file_id"]})).json()["result"]
        audio = (await client.get(f"https://api.telegram.org/file/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{info['file_path']}")).content
    except (httpx.HTTPError, ValueError, KeyError) as e:
        logger.warning(f"Telegram voice download failed: {e}")
        return ""
    return await stt.transcribe(client, audio)


async def _handle(client: httpx.AsyncClient, msg: dict) -> None:
    chat_id = msg["chat"]["id"]
    contact = msg.get("contact")
    if contact and contact.get("user_id") == msg.get("from", {}).get("id"):
        number = normalize_indian_number(contact["phone_number"])
        if number:
            _remember(number, chat_id)
            reply = {"text": "Done. Now call the shop: the details will come here.", "reply_markup": {"remove_keyboard": True}}
        else:
            reply = {"text": "I only accept Indian mobile numbers."}
    elif _is_owner(chat_id):
        text = msg.get("text") or await _voice_text(client, msg)
        shop = load_shop(os.getenv("SHOP", "sample_lehenga"))
        reply = {"text": await owner_updates.handle(shop, chat_id, text, who=str(chat_id)) if text else "Text ya voice note bhejiye."}
    else:
        reply = {"text": "Hello! Tap the button to link your phone number, so the shop can send you details.", "reply_markup": SHARE_BUTTON}
    await client.post(_api("sendMessage"), json={"chat_id": chat_id, **reply})


async def poll_registrations() -> None:
    """Long-poll Telegram forever and register callers. Start once as a background task."""
    offset = 0
    async with httpx.AsyncClient(timeout=POLL_SECS + 10) as client:
        while True:
            try:
                r = await client.get(_api("getUpdates"), params={"offset": offset, "timeout": POLL_SECS})
                for upd in r.json().get("result", []):
                    offset = upd["update_id"] + 1
                    if "message" in upd:
                        await _handle(client, upd["message"])
            except (httpx.HTTPError, ValueError, KeyError) as e:
                logger.warning(f"Telegram poll error: {e}")
                await asyncio.sleep(5)
