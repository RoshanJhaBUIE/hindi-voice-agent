"""Agent tools. Built per shop so each tool closes over that shop's catalog."""

import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from pipecat.frames.frames import FunctionCallResultProperties
from pipecat.services.llm_service import FunctionCallParams

from receptionist.shop import Shop
from receptionist.messaging import deliver
from receptionist.whatsapp import normalize_indian_number

RECORDS_FILE = Path(__file__).resolve().parent.parent / "data" / "requests.jsonl"
BAD_PHONE = {"ok": False, "error": "invalid_phone", "hint": "Ask the caller to repeat the 10 digit mobile number."}


def send_result(ok: bool) -> dict:
    return {"ok": True} if ok else {"ok": False, "error": "not_delivered", "hint": "Say sending failed and offer to take a message."}


def _record(kind: str, **fields) -> None:
    """Append one owner-facing record (booking or message). Replace with a CRM/Sheet later."""
    RECORDS_FILE.parent.mkdir(exist_ok=True)
    with open(RECORDS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": int(time.time()), "kind": kind, **fields}, ensure_ascii=False) + "\n")


END_CALL = "end_call"  # tool names that bot.py must not cover with the "one second" filler
TRANSFER = "transfer_to_owner"
SILENT_TOOLS = {END_CALL, TRANSFER}


def build_tools(
    shop: Shop,
    caller_number: str = "",
    hang_up: Callable[[], Awaitable[None]] | None = None,
    transfer: Callable[[], Awaitable[None]] | None = None,
) -> list:
    """caller_number: normalized caller ID (91XXXXXXXXXX) or "". hang_up ends the call after audio finishes.
    transfer hands the call to the owner (phone calls only; None in the browser demo)."""

    def resolve(phone: str) -> str | None:
        """Number the caller dictated, else the caller ID. None if neither is a valid mobile."""
        return normalize_indian_number(phone) or None if phone.strip() else (caller_number or None)

    async def search_catalog(params: FunctionCallParams, query: str, max_price: int = 0):
        """Search the shop catalogue for products. Always call this before answering about price or stock.

        Args:
            query: Short keywords in English or Hindi, e.g. "red bridal lehenga" or "bolt 6mm 40mm".
            max_price: Maximum price in rupees. Use 0 when the caller gave no budget.
        """
        matches = shop.search(query, max_price)
        await params.result_callback(
            {"matches": [m.for_agent() for m in matches]}
            if matches
            else {"matches": [], "hint": "Nothing found. Offer to take a message for the owner."}
        )

    async def send_whatsapp_details(params: FunctionCallParams, item_id: str, phone: str = ""):
        """Send a product's photo/details and price to the caller on WhatsApp.

        Args:
            phone: Leave empty to use the number the caller is calling from. Only fill it if the caller gave a different number.
            item_id: The id of the item from search_catalog.
        """
        number = resolve(phone)
        item = shop.item(item_id)
        if not number:
            await params.result_callback(BAD_PHONE)
        elif not item:
            await params.result_callback({"ok": False, "error": "unknown_item"})
        else:
            text = f"{shop.name}\n{item.name}\nPrice: Rs {item.price}\n{item.details}\nCall us: {shop.hours}"
            await params.result_callback(send_result(await deliver(number, text, item.image_url)))

    async def book_visit(params: FunctionCallParams, name: str, when: str, phone: str = "", note: str = ""):
        """Book a visit for the caller and notify the owner.

        Args:
            name: Caller's name.
            phone: Leave empty to use the number the caller is calling from. Only fill it if the caller gave a different number.
            when: Day and time the caller wants, as they said it, e.g. "Saturday 5pm".
            note: What the caller wants to see or do.
        """
        number = resolve(phone)
        if not number:
            await params.result_callback(BAD_PHONE)
            return
        _record("visit", shop=shop.key, name=name, phone=number, when=when, note=note)
        await params.result_callback({"ok": True, "status": "requested", "owner_will_confirm": True})

    async def take_message(params: FunctionCallParams, name: str, message: str, phone: str = ""):
        """Take a message for the owner when you cannot answer (discounts, custom orders, complaints).

        Args:
            name: Caller's name.
            phone: Leave empty to use the number the caller is calling from. Only fill it if the caller gave a different number.
            message: What the caller wants, in one or two sentences.
        """
        number = resolve(phone)
        if not number:
            await params.result_callback(BAD_PHONE)
            return
        _record("message", shop=shop.key, name=name, phone=number, message=message)
        await params.result_callback({"ok": True})

    async def send_shop_location(params: FunctionCallParams, phone: str = ""):
        """Send the shop address and Google Maps link to the caller on WhatsApp.

        Args:
            phone: Leave empty to use the number the caller is calling from. Only fill it if the caller gave a different number.
        """
        number = resolve(phone)
        if not number:
            await params.result_callback(BAD_PHONE)
            return
        text = "\n".join([shop.name, shop.address, shop.maps_url]).strip()
        await params.result_callback(send_result(await deliver(number, text)))

    async def transfer_to_owner(params: FunctionCallParams):
        """Connect the caller to the shop owner by phone. Use when the caller asks for a human, the owner or manager,
        or insists on talking to someone. Say one short line first (connecting them, please stay on the line)."""
        if not transfer:
            await params.result_callback(
                {"ok": False, "error": "unavailable", "hint": "Transfer is not possible now. Offer take_message."}
            )
        elif not shop.is_open():
            await params.result_callback(
                {"ok": False, "error": "shop_closed",
                 "hint": "Owner is not at the shop now. Say when it opens and offer take_message."}
            )
        else:
            await params.result_callback({"ok": True}, properties=FunctionCallResultProperties(run_llm=False))
            await transfer()

    async def end_call(params: FunctionCallParams):
        """Hang up. Call only AFTER you spoke your goodbye, when the caller is finished (said bye, nothing else needed)."""
        await params.result_callback(
            {"ok": True}, properties=FunctionCallResultProperties(run_llm=False)
        )
        if hang_up:
            await hang_up()

    return [search_catalog, send_whatsapp_details, book_visit, take_message, send_shop_location, transfer_to_owner, end_call]
