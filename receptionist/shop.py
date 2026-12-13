"""Shop config + catalog. One shop = one folder in shops/ with shop.toml and catalog.csv."""

import csv
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

SHOPS_DIR = Path(__file__).resolve().parent.parent / "shops"
MAX_RESULTS = 3
MAX_LOOKAHEAD_DAYS = 60
# Tokens shorter than this must match a whole word; longer ones match as substrings.
MIN_SUBSTRING_LEN = 3
_SPLIT = re.compile(r"[\s,;:!?.()\-/|]+")  # \w breaks Devanagari matras, so split manually.


IST = timezone(timedelta(hours=5, minutes=30))
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def tokenize(text: str) -> list[str]:
    return [t for t in _SPLIT.split(text.lower()) if t]


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    category: str
    price: int
    stock: str  # in_stock | limited | out_of_stock
    tags: str
    image_url: str
    details: str

    def haystack(self) -> list[str]:
        return tokenize(f"{self.name} {self.category} {self.tags}")

    def for_agent(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "price_inr": self.price,
            "stock": self.stock,
            "details": self.details,
            "has_photo": bool(self.image_url),
        }


@dataclass(frozen=True)
class Shop:
    key: str
    name: str
    assistant_name: str
    business_type: str
    address: str
    hours: str
    delivery: str
    payment: str
    visit_label: str
    open_time: str = "10:00"  # 24h HH:MM, shop local time (IST)
    close_time: str = "20:00"
    closed_weekdays: list[int] = field(default_factory=list)  # 0 = Monday ... 6 = Sunday
    maps_url: str = ""
    facts: list[str] = field(default_factory=list)  # extra true facts: landmark, parking, returns...
    rules: list[str] = field(default_factory=list)
    catalog: list[Item] = field(default_factory=list)
    # Owner live updates (see overrides.py): ISO date -> (open, close) or None = closed that day.
    day_overrides: dict[str, tuple[str, str] | None] = field(default_factory=dict)
    notices: list[str] = field(default_factory=list)  # current owner offers/notes, told to the agent

    def hours_on(self, day: date) -> tuple[time, time] | None:
        """Opening and closing time on this date, or None if closed."""
        if day.isoformat() in self.day_overrides:
            hours = self.day_overrides[day.isoformat()]
            return (time.fromisoformat(hours[0]), time.fromisoformat(hours[1])) if hours else None
        if day.weekday() in self.closed_weekdays:
            return None
        return time.fromisoformat(self.open_time), time.fromisoformat(self.close_time)

    def is_open(self, now: datetime | None = None) -> bool:
        now = (now or datetime.now(IST)).astimezone(IST)
        hours = self.hours_on(now.date())
        return bool(hours) and hours[0] <= now.time() < hours[1]

    def status_line(self, now: datetime | None = None) -> str:
        """Plain-English "now" line for the prompt: day, time, open/closed, next opening."""
        now = (now or datetime.now(IST)).astimezone(IST)
        clock = f"{DAYS[now.weekday()]} {now.strftime('%I:%M %p').lstrip('0')} IST"
        hours = self.hours_on(now.date())
        if self.is_open(now):
            return f"Now: {clock}. The shop is OPEN now, closes at {hours[1].strftime('%I:%M %p').lstrip('0')}."
        day = now.date() if hours and now.time() < hours[0] else now.date() + timedelta(days=1)
        for _ in range(MAX_LOOKAHEAD_DAYS):
            if self.hours_on(day):
                when = "today" if day == now.date() else f"{DAYS[day.weekday()]} {day.strftime('%d %b')}"
                return f"Now: {clock}. The shop is CLOSED now. It opens {when} at {self.hours_on(day)[0].strftime('%I:%M %p').lstrip('0')}."
            day += timedelta(days=1)
        return f"Now: {clock}. The shop is CLOSED now and the reopening date is not known. Offer to take a message."

    def item(self, item_id: str) -> Item | None:
        return next((i for i in self.catalog if i.id == item_id), None)

    def search(self, query: str, max_price: int = 0) -> list[Item]:
        """Rank items by how many query words match. max_price 0 = no limit."""
        words = tokenize(query)
        scored = []
        for item in self.catalog:
            if max_price and item.price > max_price:
                continue
            hay = item.haystack()
            score = sum(
                1
                for w in words
                if w in hay or (len(w) >= MIN_SUBSTRING_LEN and any(w in h for h in hay))
            )
            if score:
                scored.append((-score, item.price, item))
        scored.sort(key=lambda s: s[:2])
        return [s[2] for s in scored[:MAX_RESULTS]]


def load_shop(key: str) -> Shop:
    folder = SHOPS_DIR / key
    with open(folder / "shop.toml", "rb") as f:
        cfg = tomllib.load(f)
    with open(folder / "catalog.csv", encoding="utf-8", newline="") as f:
        catalog = [
            Item(
                id=r["id"],
                name=r["name"],
                category=r["category"],
                price=int(r["price"]),
                stock=r["stock"],
                tags=r["tags"],
                image_url=r["image_url"],
                details=r["details"],
            )
            for r in csv.DictReader(f)
        ]
    return Shop(key=key, catalog=catalog, **cfg)
