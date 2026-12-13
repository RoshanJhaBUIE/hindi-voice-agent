"""One place that picks the channel for caller messages: WhatsApp if configured, else Telegram, else a logged dry run."""

from receptionist import telegram, whatsapp


async def deliver(number: str, text: str, image_url: str = "") -> bool:
    if whatsapp.is_configured() or not telegram.is_configured():
        return await whatsapp.send_whatsapp(number, text, image_url)  # also the dry run
    return await telegram.send_telegram(number, text, image_url)


def channel_name() -> str:
    """Name the agent says to callers."""
    return "Telegram" if telegram.is_configured() and not whatsapp.is_configured() else "WhatsApp"
