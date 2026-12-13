"""Owner live updates: closed days, changed hours, stock, price, offers, notes.
Stored per shop in data/overrides_<shop>.json (newest last, newest wins). Applied to the shop at the start of each call."""

import json
import time as clock
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from receptionist.shop import IST, MAX_LOOKAHEAD_DAYS, Shop

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
KINDS = {"closed", "hours", "stock", "price", "offer", "note"}
STOCK_VALUES = {"in_stock", "limited", "out_of_stock"}
DEFAULT_STOCK_DAYS = 7


@dataclass(frozen=True)
class Override:
    id: int
    kind: str
    start: str = ""  # ISO date, first day it applies
    end: str = ""  # ISO date, last day it applies ("" = until the owner changes it; price only)
    item_id: str = ""
    stock: str = ""
    price: int = 0
    open: str = ""  # HH:MM, for kind "hours"
    close: str = ""
    text: str = ""

    def active_on(self, day: date) -> bool:
        return (not self.start or self.start <= day.isoformat()) and (not self.end or day.isoformat() <= self.end)

    def describe(self, shop: Shop | None = None) -> str:
        span = self.start if self.start == self.end else f"{self.start} to {self.end}"
        item = shop.item(self.item_id) if shop else None
        name = item.name if item else self.item_id
        reason = f" ({self.text})" if self.text else ""
        return {
            "closed": f"Shop CLOSED {span}{reason}",
            "hours": f"Hours on {span}: {self.open} to {self.close}{reason}",
            "stock": f"{name}: {self.stock.replace('_', ' ')} until {self.end}{reason}",
            "price": f"{name}: price Rs {self.price}",
            "offer": f"OFFER until {self.end}: {name + ': ' if item else ''}{self.text}",
            "note": f"Note until {self.end}: {self.text}",
        }[self.kind]


def _file(shop_key: str) -> Path:
    return DATA_DIR / f"overrides_{shop_key}.json"


def load(shop_key: str) -> list[Override]:
    try:
        return [Override(**o) for o in json.loads(_file(shop_key).read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


def _save(shop_key: str, items: list[Override]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    _file(shop_key).write_text(json.dumps([asdict(o) for o in items], ensure_ascii=False, indent=1), encoding="utf-8")


def _audit(shop_key: str, action: str, who: str, message: str, override: Override) -> None:
    with open(DATA_DIR / "overrides_audit.jsonl", "a", encoding="utf-8") as f:
        row = {"ts": int(clock.time()), "shop": shop_key, "action": action, "who": who, "message": message, "change": asdict(override)}
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def add(shop_key: str, change: dict, who: str, message: str) -> Override:
    """Save one validated change. `change` has the Override fields except id."""
    items = load(shop_key)
    o = Override(id=max((i.id for i in items), default=0) + 1, **change)
    _save(shop_key, items + [o])
    _audit(shop_key, "add", who, message, o)
    return o


def undo_last(shop_key: str, who: str) -> Override | None:
    items = load(shop_key)
    if not items:
        return None
    _save(shop_key, items[:-1])
    _audit(shop_key, "undo", who, "", items[-1])
    return items[-1]


def active(shop_key: str, today: date) -> list[Override]:
    return [o for o in load(shop_key) if o.active_on(today)]


def validate(shop: Shop, c: dict, today: date) -> str | None:
    """Return a problem as a short question for the owner, or None if the change is complete and safe."""
    kind = c.get("kind")
    if kind not in KINDS:
        return "Samajh nahi aaya. Kya badalna hai: band din, timing, stock, price, offer?"
    if kind in {"stock", "price"} and not shop.item(c.get("item_id", "")):
        return "Kaun sa item? Naam batayein."
    if kind == "stock" and c.get("stock") not in STOCK_VALUES:
        return "Stock kya hai: available, kam (limited) ya khatam?"
    if kind == "price" and not c.get("price", 0) > 0:
        return "Naya price kitna hai?"
    if kind in {"closed", "hours", "offer", "note"} and not c.get("start"):
        return "Kis din?"
    if kind == "hours" and not (c.get("open") or c.get("close")):
        return "Kitne baje se kitne baje tak?"
    if kind in {"offer", "note"} and not c.get("text"):
        return "Kya likhna hai?"
    if kind == "offer" and not c.get("end"):
        return "Offer kab tak hai?"
    try:
        for f in ("start", "end"):
            if c.get(f):
                date.fromisoformat(c[f])
    except ValueError:
        return "Tareekh samajh nahi aayi. Dobara batayein."
    if c.get("end") and c.get("start") and c["end"] < c["start"]:
        return "Aakhri din shuru ke din se pehle hai. Dobara batayein."
    if c.get("end") and date.fromisoformat(c["end"]) > today + timedelta(days=MAX_LOOKAHEAD_DAYS):
        return "Itni door ki tareekh? Dobara check karein."
    return None


def complete(shop: Shop, c: dict, today: date) -> dict:
    """Fill defaults: single-day items end on their start day; stock lasts a week; price has no end;
    a changed-hours day keeps the usual open or close time the owner did not mention."""
    c = {k: v for k, v in c.items() if v not in (None, "")}
    kind = c["kind"]
    if kind in {"closed", "hours", "note"}:
        c.setdefault("end", c.get("start", today.isoformat()))
    if kind == "hours":
        c.setdefault("open", shop.open_time)
        c.setdefault("close", shop.close_time)
    if kind == "note":
        c.setdefault("start", today.isoformat())
    if kind == "stock":
        c.setdefault("start", today.isoformat())
        c.setdefault("end", (today + timedelta(days=DEFAULT_STOCK_DAYS)).isoformat())
    if kind == "offer":
        c.setdefault("start", today.isoformat())
    if kind == "price":
        c.setdefault("start", today.isoformat())
    return {k: v for k, v in c.items() if k in Override.__dataclass_fields__ and k != "id"}


def apply(shop: Shop, now: datetime | None = None) -> Shop:
    """The shop as it is right now: base config + active owner updates (older first, so newest wins)."""
    today = (now or datetime.now(IST)).astimezone(IST).date()
    items = {i.id: i for i in shop.catalog}
    days, notices = dict(shop.day_overrides), []
    for o in active(shop.key, today):
        if o.kind in {"closed", "hours"}:
            for n in range((date.fromisoformat(o.end) - date.fromisoformat(o.start)).days + 1):
                days[(date.fromisoformat(o.start) + timedelta(days=n)).isoformat()] = (
                    None if o.kind == "closed" else (o.open, o.close)
                )
        elif o.kind in {"stock", "price"} and o.item_id in items:
            it = items[o.item_id]
            items[o.item_id] = (
                replace(it, stock=o.stock, details=f"{it.details} Owner update: {o.text}".strip() if o.text else it.details)
                if o.kind == "stock"
                else replace(it, price=o.price)
            )
        if o.kind in {"closed", "hours", "offer", "note"}:
            notices.append(o.describe(shop))
    return replace(shop, catalog=list(items.values()), day_overrides=days, notices=notices)
