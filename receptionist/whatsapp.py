"""WhatsApp Cloud API sender. Without credentials it only logs (dry run)."""

import os

import httpx
from loguru import logger

GRAPH_VERSION = "v23.0"
GRAPH_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
TIMEOUT_SECS = 10


def normalize_indian_number(raw: str) -> str | None:
    """Return digits with country code (91XXXXXXXXXX), or None if it is not a valid Indian mobile."""
    digits = "".join(c for c in raw if c.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return "91" + digits
    return None


def is_configured() -> bool:
    return bool(os.getenv("WHATSAPP_TOKEN") and os.getenv("WHATSAPP_PHONE_NUMBER_ID"))


async def send_whatsapp(to: str, text: str, image_url: str = "") -> bool:
    """Send a text (or image with caption) to `to` (already normalized). True on success."""
    if not is_configured():
        logger.warning(f"[WhatsApp DRY RUN] to={to} image={image_url or '-'}\n{text}")
        return True
    if image_url:
        body = {"type": "image", "image": {"link": image_url, "caption": text}}
    else:
        body = {"type": "text", "text": {"body": text}}
    url = f"{GRAPH_URL}/{os.environ['WHATSAPP_PHONE_NUMBER_ID']}/messages"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECS) as client:
            r = await client.post(
                url,
                headers={"Authorization": f"Bearer {os.environ['WHATSAPP_TOKEN']}"},
                json={"messaging_product": "whatsapp", "to": to, **body},
            )
        if r.status_code >= 400:
            logger.error(f"WhatsApp send failed {r.status_code}: {r.text[:300]}")
            return False
        return True
    except httpx.HTTPError as e:
        logger.error(f"WhatsApp send error: {e}")
        return False
