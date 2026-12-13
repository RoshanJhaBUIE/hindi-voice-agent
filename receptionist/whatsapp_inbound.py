"""WhatsApp owner chat. Meta posts every message sent to the shop number to /whatsapp/webhook.
Only the owner's number is answered; everything else is ignored. Replies are free text, which is
allowed because the owner just messaged us (24-hour window)."""

import hashlib
import hmac
import os

import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from loguru import logger

from receptionist import owner_updates, stt, whatsapp
from receptionist.shop import load_shop

router = APIRouter()
_seen: set[str] = set()  # message ids already handled: Meta retries a webhook it thinks failed
MAX_SEEN = 1000


def _signed(body: bytes, header: str) -> bool:
    """Meta signs the raw body with the app secret. No secret configured = refuse everything."""
    secret = os.getenv("WHATSAPP_APP_SECRET", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(secret) and hmac.compare_digest(expected, header)


def _is_owner(sender: str) -> bool:
    return bool(sender) and sender == whatsapp.normalize_indian_number(os.getenv("OWNER_PHONE", ""))


async def _voice_text(client: httpx.AsyncClient, media_id: str) -> str:
    headers = {"Authorization": f"Bearer {os.environ['WHATSAPP_TOKEN']}"}
    try:
        meta = (await client.get(f"{whatsapp.GRAPH_URL}/{media_id}", headers=headers)).json()
        audio = (await client.get(meta["url"], headers=headers)).content
    except (httpx.HTTPError, ValueError, KeyError) as e:
        logger.warning(f"WhatsApp media download failed: {e}")
        return ""
    return await stt.transcribe(client, audio, meta.get("mime_type", "audio/ogg"))


async def _handle(msg: dict) -> None:
    sender = msg.get("from", "")
    if not _is_owner(sender):
        logger.info(f"WhatsApp message from a non-owner ignored (…{sender[-4:]})")
        return
    async with httpx.AsyncClient(timeout=30) as client:
        if msg.get("type") == "text":
            text = msg["text"]["body"]
        elif msg.get("type") == "audio":
            text = await _voice_text(client, msg["audio"]["id"])
        else:
            text = ""
    shop = load_shop(os.getenv("SHOP", "sample_lehenga"))
    reply = await owner_updates.handle(shop, int(sender), text, who=sender) if text else "Text ya voice note bhejiye."
    await whatsapp.send_whatsapp(sender, reply)


@router.get("/whatsapp/webhook")
async def verify(request: Request) -> Response:
    """Meta's one-time check when the webhook URL is saved."""
    q, token = request.query_params, os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    if token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", ""), token):
        return Response(q.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(403)


@router.post("/whatsapp/webhook")
async def receive(request: Request, background: BackgroundTasks) -> dict:
    body = await request.body()
    if not _signed(body, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(403)
    for entry in (await request.json()).get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                if msg["id"] not in _seen:
                    if len(_seen) >= MAX_SEEN:
                        _seen.clear()
                    _seen.add(msg["id"])
                    background.add_task(_handle, msg)  # answer Meta at once, work after
    return {"ok": True}
