import asyncio
from datetime import date, datetime

import pytest

from receptionist import overrides, owner_updates
from receptionist.prompt import system_prompt
from receptionist.shop import IST, load_shop

WED = datetime(2026, 11, 11, 11, 0, tzinfo=IST)  # Wednesday, inside 09:00-19:00


@pytest.fixture
def shop(tmp_path, monkeypatch):
    monkeypatch.setattr(overrides, "DATA_DIR", tmp_path)
    owner_updates._pending.clear()
    owner_updates._draft.clear()
    return load_shop("sample_hardware")


def add(shop, **c):
    return overrides.add(shop.key, overrides.complete(shop, c, WED.date()), "t", "msg")


def test_closed_range_and_reopen_date(shop):
    add(shop, kind="closed", start="2026-11-11", end="2026-11-12", text="Diwali")
    s = overrides.apply(shop, WED)
    assert not s.is_open(WED)
    assert "opens Thursday 12 Nov" not in s.status_line(WED)
    assert "Friday 13 Nov" in s.status_line(WED)
    assert "Diwali" in " ".join(s.notices)


def test_hours_override_and_expiry(shop):
    add(shop, kind="hours", start="2026-11-11", open="09:00", close="10:30")
    assert not overrides.apply(shop, WED).is_open(WED)
    assert overrides.apply(shop, datetime(2026, 11, 12, 11, 0, tzinfo=IST)).is_open(datetime(2026, 11, 12, 11, 0, tzinfo=IST))


def test_stock_price_override_reach_search(shop):
    add(shop, kind="stock", item_id="H001", stock="out_of_stock", text="back in 5 days")
    add(shop, kind="price", item_id="H001", price=399)
    item = overrides.apply(shop, WED).item("H001")
    assert (item.stock, item.price) == ("out_of_stock", 399)
    assert "back in 5 days" in item.details


def test_stock_expires_after_default_week(shop):
    add(shop, kind="stock", item_id="H001", stock="out_of_stock")
    later = datetime(2026, 11, 25, 11, 0, tzinfo=IST)
    assert overrides.apply(shop, later).item("H001").stock == shop.item("H001").stock


def test_newest_wins_and_undo(shop):
    add(shop, kind="price", item_id="H001", price=399)
    add(shop, kind="price", item_id="H001", price=420)
    assert overrides.apply(shop, WED).item("H001").price == 420
    overrides.undo_last(shop.key, "t")
    assert overrides.apply(shop, WED).item("H001").price == 399


def test_validate_asks_for_missing_info(shop):
    today = WED.date()
    assert overrides.validate(shop, {"kind": "offer", "start": "2026-11-11", "text": "10% off"}, today) == "Offer kab tak hai?"
    assert overrides.validate(shop, {"kind": "stock", "item_id": "ZZZ", "stock": "out_of_stock"}, today)
    assert overrides.validate(shop, {"kind": "closed", "start": "2026-11-12"}, today) is None


def test_offer_in_prompt(shop):
    add(shop, kind="offer", end="2026-11-16", text="10% off on bolts")
    p = system_prompt(overrides.apply(shop, WED), now=WED)
    assert "10% off on bolts" in p and "LATEST UPDATES" in p
    assert "LATEST UPDATES" not in system_prompt(shop, now=WED)


def run_owner(shop, parsed, text="x", chat=1):
    async def fake(*_):
        return parsed

    owner_updates.parse = fake
    return asyncio.run(owner_updates.handle(shop, chat, text, "owner", WED))


def test_owner_flow_confirm_then_save(shop):
    reply = run_owner(shop, {"action": "change", "changes": [{"kind": "closed", "start": "2026-11-12"}]})
    assert "save" in reply and overrides.load(shop.key) == []  # nothing saved before haan
    assert "Ho gaya" in asyncio.run(owner_updates.handle(shop, 1, "haan", "owner", WED))
    assert overrides.load(shop.key)[0].kind == "closed"


def test_owner_cancel_and_question(shop):
    run_owner(shop, {"action": "change", "changes": [{"kind": "closed", "start": "2026-11-12"}]})
    assert "cancel" in asyncio.run(owner_updates.handle(shop, 1, "na", "owner", WED))
    assert overrides.load(shop.key) == []
    assert run_owner(shop, {"action": "change", "changes": [{"kind": "offer", "text": "10% off", "start": "2026-11-11"}]}) == "Offer kab tak hai?"


def test_owner_big_price_warning(shop):
    reply = run_owner(shop, {"action": "change", "changes": [{"kind": "price", "item_id": "H001", "price": 900}]})
    assert "Bada badlav" in reply


def test_hours_fills_usual_open_time(shop):
    c = overrides.complete(shop, {"kind": "hours", "start": "2026-11-11", "close": "17:00"}, WED.date())
    assert (c["open"], c["close"]) == ("09:00", "17:00")
