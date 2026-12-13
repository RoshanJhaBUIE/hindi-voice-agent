import asyncio
import json

import pytest

from receptionist import tools as tools_mod
from receptionist.shop import load_shop
from receptionist.tools import build_tools
from receptionist.whatsapp import normalize_indian_number


@pytest.fixture(params=["sample_lehenga", "sample_hardware"])
def shop(request):
    return load_shop(request.param)


def test_search_english_and_hindi():
    s = load_shop("sample_lehenga")
    assert s.search("red bridal lehenga")[0].id == "L001"
    assert s.search("लाल दुल्हन")[0].id == "L001"
    assert s.search("मेहंदी")[0].id == "L005"


def test_search_max_price_and_none():
    s = load_shop("sample_lehenga")
    assert all(i.price <= 15000 for i in s.search("lehenga", max_price=15000))
    assert s.search("zzzz") == []


def test_hardware_search():
    h = load_shop("sample_hardware")
    assert h.search("bolt M8 40mm")[0].id == "H001"
    assert h.search("बेयरिंग 6204")[0].id == "H003"


def test_all_samples_load(shop):
    assert shop.catalog and shop.name


@pytest.mark.parametrize(
    "raw,out",
    [("98765 43210", "919876543210"), ("+91 98765-43210", "919876543210"), ("09876543210", "919876543210"),
     ("12345", None), ("5876543210", None)],
)
def test_phone(raw, out):
    assert normalize_indian_number(raw) == out


class FakeParams:
    def __init__(self):
        self.result = None

    async def result_callback(self, r, properties=None):
        self.result = r


def call(fn, **kw):
    p = FakeParams()
    asyncio.run(fn(p, **kw))
    return p.result


def test_status_line():
    from datetime import datetime

    from receptionist.shop import IST

    s = load_shop("sample_lehenga")  # 11:00-20:00, Tuesday closed
    assert "OPEN" in s.status_line(datetime(2026, 11, 9, 15, 0, tzinfo=IST))  # Monday
    assert "opens Wednesday" in s.status_line(datetime(2026, 11, 10, 15, 0, tzinfo=IST))  # Tuesday
    assert "opens today" in s.status_line(datetime(2026, 11, 9, 9, 0, tzinfo=IST))
    assert "opens Wednesday" in s.status_line(datetime(2026, 11, 9, 21, 0, tzinfo=IST))


def test_caller_id_default(tmp_path, monkeypatch):
    monkeypatch.setattr(tools_mod, "RECORDS_FILE", tmp_path / "r.jsonl")
    s = load_shop("sample_lehenga")
    hung = []

    async def hang_up():
        hung.append(1)

    t = {f.__name__: f for f in build_tools(s, "919811122233", hang_up)}
    assert call(t["take_message"], name="A", message="hi")["ok"]
    assert call(t["take_message"], name="A", message="hi", phone="9876543210")["ok"]
    assert call(t["take_message"], name="A", message="hi", phone="12")["error"] == "invalid_phone"
    rows = [json.loads(x) for x in (tmp_path / "r.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["phone"] for r in rows] == ["919811122233", "919876543210"]
    call(t["end_call"])
    assert hung == [1]
    assert call(build_tools(s)[0], query="x") is not None  # no caller id: tools still build


def test_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(tools_mod, "RECORDS_FILE", tmp_path / "r.jsonl")
    monkeypatch.delenv("WHATSAPP_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    s = load_shop("sample_lehenga")
    search, wa, visit, msg, *_ = build_tools(s)
    assert call(search, query="red bridal")["matches"][0]["id"] == "L001"
    assert call(wa, phone="9876543210", item_id="L001") == {"ok": True}
    assert call(wa, phone="123", item_id="L001")["error"] == "invalid_phone"
    assert call(wa, phone="9876543210", item_id="NOPE")["error"] == "unknown_item"
    assert call(visit, name="A", phone="9876543210", when="Sat 5pm")["ok"]
    assert call(msg, name="A", phone="1", message="x")["error"] == "invalid_phone"
    assert call(msg, name="A", phone="9876543210", message="discount?")["ok"]
    rows = [json.loads(line) for line in (tmp_path / "r.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["kind"] for r in rows] == ["visit", "message"]


def test_transfer(monkeypatch):
    from datetime import datetime

    from receptionist import handoff
    from receptionist.shop import IST

    s = load_shop("sample_lehenga")
    done = []

    async def xfer():
        done.append(1)

    tool = {f.__name__: f for f in build_tools(s, "919811122233", None, xfer)}["transfer_to_owner"]
    monday, tuesday = datetime(2026, 11, 9, 15, tzinfo=IST), datetime(2026, 11, 10, 15, tzinfo=IST)

    class Fixed(datetime):
        now_value = monday

        @classmethod
        def now(cls, tz=None):
            return cls.now_value

    monkeypatch.setattr("receptionist.shop.datetime", Fixed)
    assert call(tool)["ok"] and done == [1]
    Fixed.now_value = tuesday  # shop closed
    assert call(tool)["error"] == "shop_closed" and done == [1]
    no_xfer = {f.__name__: f for f in build_tools(s)}["transfer_to_owner"]
    assert call(no_xfer)["error"] == "unavailable"

    handoff.request_transfer("sid1", "")
    assert handoff.consume_transfer("sid1", "x") is True
    assert handoff.consume_transfer("sid1") is False
