"""Owner chat: the owner sends a plain message ("kal dukaan band", "grinder khatam"), we parse it,
read it back, and save it only after "haan". The text goes ONLY to the parser, never into the agent prompt."""

import json
import os
from datetime import date, datetime

import httpx
from loguru import logger

from receptionist import overrides
from receptionist.shop import DAYS, IST, Shop

PARSER_MODEL = "gpt-4.1-mini"
TIMEOUT_SECS = 30
YES = {"haan", "han", "ha", "yes", "y", "ok", "okay", "theek", "thik", "हाँ", "हां", "ठीक"}
NO = {"na", "nahi", "nahin", "no", "n", "cancel", "नहीं", "ना"}
BIG_PRICE_CHANGE = 0.5
HELP = (
    "Main ye badal sakti hoon: dukaan band din, timing, stock, price, offer, note.\n"
    "Jaise: \"kal dukaan band\", \"aaj 5 baje band\", \"grinder khatam 5 din\", \"bolt pe 10% off Sunday tak\".\n"
    "\"kya chal raha hai\" = abhi ke updates. \"wapas karo\" = last change hata do."
)

_pending: dict[int, list[dict]] = {}  # chat id -> changes waiting for haan
_draft: dict[int, str] = {}  # chat id -> earlier message we asked a question about

SCHEMA = """Reply with JSON only: {"action": "change" | "undo" | "list" | "other", "changes": [ ... ]}.
Each change: {"kind": "closed"|"hours"|"stock"|"price"|"offer"|"note", "start": "YYYY-MM-DD", "end": "YYYY-MM-DD",
"item_id": "", "stock": "in_stock"|"limited"|"out_of_stock", "price": 0, "open": "HH:MM", "close": "HH:MM", "text": ""}.
Leave a field out when the owner did not say it. Do not guess dates, items or prices.
closed = shop closed whole day(s) (start..end). hours = changed open/close time on a day. stock = item availability (text = arrival time or note).
price = new price in rupees. offer = discount or offer (text = the offer in the owner's words, end = last day). note = any other fact callers should hear.
"back in stock" / "aa gaya" = stock in_stock. Use action "undo" for "wapas karo/undo", "list" for "kya chal raha hai", "other" if it is none of these."""


def _system(shop: Shop, now: datetime) -> str:
    items = "\n".join(f"{i.id}: {i.name}" for i in shop.catalog)
    return (
        f"You read a shop owner's message (Hindi, English or mixed) and turn it into structured changes.\n"
        f"Today is {DAYS[now.weekday()]} {now.date().isoformat()} (India). \"kal\" = tomorrow, \"parso\" = day after.\n"
        f"The weekly closed day is {', '.join(DAYS[d] for d in shop.closed_weekdays) or 'none'}.\nItems:\n{items}\n{SCHEMA}"
    )


async def parse(shop: Shop, text: str, now: datetime) -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT_SECS) as client:
        r = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={
                "model": PARSER_MODEL,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": _system(shop, now)}, {"role": "user", "content": text}],
            },
        )
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


def _confirm(shop: Shop, changes: list[dict]) -> str:
    lines = []
    for c in changes:
        o = overrides.Override(id=0, **c)
        line = o.describe(shop)
        item = shop.item(o.item_id)
        if o.kind == "price" and abs(o.price - item.price) / item.price > BIG_PRICE_CHANGE:
            line += f"  !! Bada badlav (pehle Rs {item.price}). Pakka?"
        lines.append(f"- {line}")
    return "Main ye save karoon?\n" + "\n".join(lines) + "\n\n\"haan\" = save, \"na\" = cancel."


def _status(shop: Shop, today: date) -> str:
    live = overrides.active(shop.key, today)
    return "Abhi ke updates:\n" + "\n".join(f"- {o.describe(shop)}" for o in live) if live else "Abhi koi update nahi hai."


async def handle(shop: Shop, chat_id: int, text: str, who: str, now: datetime | None = None) -> str:
    """One owner message in, one reply out."""
    now = (now or datetime.now(IST)).astimezone(IST)
    today, word = now.date(), text.strip().lower().strip("!. ")
    if chat_id in _pending and word in YES | NO:
        changes = _pending.pop(chat_id)
        if word in NO:
            return "Theek hai, cancel kar diya."
        for c in changes:
            overrides.add(shop.key, c, who, text)
        return "Ho gaya. Agli call se assistant ye bolegi.\n" + _status(shop, today)
    full = f"{_draft.pop(chat_id, '')} {text}".strip()  # joins an earlier message we asked a question about
    try:
        result = await parse(shop, full, now)
    except (httpx.HTTPError, ValueError, KeyError) as e:
        logger.error(f"Owner update parse failed: {e}")
        return "Abhi samajh nahi paaya, thodi der baad dobara bhejiye."
    action = result.get("action")
    if action == "list":
        return _status(shop, today)
    if action == "undo":
        undone = overrides.undo_last(shop.key, who)
        return f"Hata diya: {undone.describe(shop)}" if undone else "Hatane ke liye kuch nahi hai."
    if action != "change" or not result.get("changes"):
        return HELP
    ready = []
    for c in result["changes"]:
        problem = overrides.validate(shop, c, today)
        if problem:
            _draft[chat_id] = full
            return problem
        ready.append(overrides.complete(shop, c, today))
    _pending[chat_id] = ready
    return _confirm(shop, ready)
