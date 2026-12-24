"""Adaptive hourly cap for private replies.

Meta documents 750 private replies per hour, but Instagram's spam filter has no published threshold. An account
therefore starts at ``private_replies_per_hour`` and earns each higher step: a full hour close to the current cap
without a refusal. A refusal takes one step back and keeps the account there for a day.
"""
from __future__ import annotations

import json
import sqlite3

from .store import Store

KEY = "private_ramp"
STEPS = (200, 400, 700)
META_MAX = 750
FULL = 0.8                      # share of the cap that counts as a tested hour
CLIMB_AFTER_S = 3600
HOLD_S = 24 * 3600
FORGET_S = 7 * 24 * 3600        # an account that was quiet this long starts from the base again


def steps(lim) -> list[int]:
    base, top = lim.private_replies_per_hour, lim.private_replies_max_per_hour
    if not base or top <= base:
        return [base]
    return [base, *(s for s in STEPS if base < s < top), top]


def _cap(state: dict, ladder: list[int], now: float) -> int:
    if len(ladder) == 1 or now - float(state.get("at", 0)) > FORGET_S:
        return ladder[0]
    # the ladder may have changed in the settings since the state was written
    return max((s for s in ladder if s <= int(state.get("cap", 0))), default=ladder[0])


def cap(lim, state: dict | None, now: float) -> int:
    return _cap(state or {}, steps(lim), now)


def _load(c: sqlite3.Connection) -> dict:
    row = c.execute("SELECT value FROM account_state WHERE key=?", (KEY,)).fetchone()
    return (json.loads(row["value"]) if row else None) or {}


def delivered(c: sqlite3.Connection, lim, now: float, sent_last_hour: int) -> int | None:
    """Book one delivered private reply. Returns the new cap when the account climbed."""
    ladder = steps(lim)
    if len(ladder) == 1:
        return None
    state = _load(c)
    cur = _cap(state, ladder, now)
    full_since = state.get("full_since") if cur == state.get("cap") else None
    climbed = None
    # Replies leave in bursts, so the count drops when a burst turns an hour old: the full hour stays valid for a while.
    if full_since is not None and now - full_since > 2 * CLIMB_AFTER_S:
        full_since = None
    if full_since is None:
        full_since = now if sent_last_hour >= FULL * cur else None
    elif now - full_since >= CLIMB_AFTER_S and now >= float(state.get("hold_until", 0)) and cur != ladder[-1]:
        climbed = cur = ladder[ladder.index(cur) + 1]
        full_since = None
    Store.set_state(c, KEY, {"cap": cur, "full_since": full_since, "at": now,
                             "hold_until": state.get("hold_until", 0)})
    return climbed


def refused(c: sqlite3.Connection, lim, now: float) -> int | None:
    """Instagram blocked or throttled the account: one step back, no climbing for a day."""
    ladder = steps(lim)
    if len(ladder) == 1:
        return None
    cur = _cap(_load(c), ladder, now)
    lower = ladder[max(0, ladder.index(cur) - 1)]
    Store.set_state(c, KEY, {"cap": lower, "full_since": None, "at": now, "hold_until": now + HOLD_S})
    return lower
