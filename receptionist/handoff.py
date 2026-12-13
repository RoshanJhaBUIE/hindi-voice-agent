"""Hand-off to the owner. The bot closes its audio stream; the Exotel flow then asks us
(Passthru applet -> GET /after-bot) whether to continue to the Connect applet (owner) or hang up."""

import time

HANDOFF_TTL_SECS = 120
_pending: dict[str, float] = {}  # key (call id or caller number) -> expiry time


def request_transfer(*keys: str) -> None:
    expiry = time.monotonic() + HANDOFF_TTL_SECS
    for key in keys:
        if key:
            _pending[key] = expiry


def consume_transfer(*keys: str) -> bool:
    """True once if any key has a live transfer request (and clears all of them)."""
    now = time.monotonic()
    live = any(_pending.get(k, 0) > now for k in keys if k)
    for k in keys:
        _pending.pop(k, None)
    return live
