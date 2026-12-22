"""How a person can enter a chat besides writing: ig.me links, Click-to-Direct ads, conversation starters, the menu.

Pure helpers shared by the parser, the validator, the dispatcher and the simulator. Referral strings come from
strangers: whatever does not fit Meta's documented alphabet and length is dropped, never repaired.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

REF_MAX = 2083
REF = re.compile(r"[A-Za-z0-9_=-]{1,%d}" % REF_MAX)
REF_MAX_KEY = "ref_max"             # the limit of the messenger, written by the engine at start like the window
REF_TOO_LONG = "this messenger drops a ref of a link that is longer than {} characters"
AD_ID = re.compile(r"[0-9]{1,40}")
MATCH_LIST_MAX = 100

REFERRAL_TRIGGERS = ("ref_link", "ad_click")
# Event types that begin in the DM chat itself; for `when: {"source": ...}` they all count as "dm".
ENTRY_EVENTS = (*REFERRAL_TRIGGERS, "starter", "menu")

ITEM_PREFIX = "dmtrigger3:"                  # payload of our own starters and menu items: the prefix and an opaque id
_ITEM_PAYLOAD = re.compile(ITEM_PREFIX + r"([0-9a-f]{32})")


@dataclass(frozen=True)
class Referral:
    kind: str                           # ref_link | ad_click
    ref: str | None = None
    ad_id: str | None = None

    def fields(self) -> dict[str, str]:
        return {key: value for key, value in (("ref", self.ref), ("ad_id", self.ad_id)) if value is not None}


def parse_referral(raw: object) -> Referral | None:
    """Meta's `referral` object. None when it names neither an ad nor a usable ref, for example a shop product."""
    if not isinstance(raw, dict):
        return None
    ref, ad_id, source = raw.get("ref"), raw.get("ad_id"), raw.get("source")
    ref = ref if isinstance(ref, str) and REF.fullmatch(ref) else None
    ad_id = str(ad_id) if type(ad_id) in (str, int) else ""
    ad_id = ad_id if AD_ID.fullmatch(ad_id) else None
    if ad_id or (isinstance(source, str) and source.upper() == "ADS"):
        return Referral("ad_click", ref, ad_id)
    # Meta's pages call the source of a link SHORTLINK, SHORTLINKS and "ig.me link", so any other value is a link.
    return Referral("ref_link", ref) if ref else None


def item_id(payload: str) -> str | None:
    """The opaque id in a payload that claims to be ours. Only the database knows whether it exists."""
    match = _ITEM_PAYLOAD.fullmatch(payload)
    return match[1] if match else None


def run_source(event_type: str) -> str:
    return "dm" if event_type in ENTRY_EVENTS else event_type


def trigger_context(event: dict) -> dict[str, str]:
    """`trigger.*` for templates and conditions; ref and ad_id exist only when the event had them."""
    out = {"media_id": event.get("media_id") or ""}
    out.update({key: event[key] for key in ("ref", "ad_id") if event.get(key)})
    return out


def matches_referral(match: dict, event: dict) -> bool:
    """Every filled list must contain the value of the event; no lists means any link or any ad."""
    return all(not match.get(name) or event.get(key) in match[name] for name, key in (("ref", "ref"), ("ad_ids", "ad_id")))


def specificity(match: dict) -> int:
    return sum(bool(match.get(name)) for name in ("ref", "ad_ids"))


def ref_max(c) -> int:
    """How long the ref of a link to the chat may be in this messenger. Refs of ads do not pass through such a link."""
    row = c.execute("SELECT value FROM account_state WHERE key=?", (REF_MAX_KEY,)).fetchone()
    return json.loads(row[0]) if row else REF_MAX


def referral_match_errors(kind: str, match: dict) -> list[tuple[str, str]]:
    """Problems in the `ref` and `ad_ids` lists of a trigger, as (path below match, message)."""
    errors = []
    rules = [("ref", REF, "a ref has 1-2083 characters: Latin letters, digits, '-', '_' or '='")]
    if kind == "ad_click":
        rules.append(("ad_ids", AD_ID, "an ad id is a string of digits"))
    for name, pattern, message in rules:
        values = match.get(name, [])
        if not isinstance(values, list) or len(values) > MATCH_LIST_MAX:
            errors.append((f"/{name}", f"array of at most {MATCH_LIST_MAX} strings required"))
            continue
        errors += [(f"/{name}/{i}", message) for i, value in enumerate(values)
                   if not isinstance(value, str) or not pattern.fullmatch(value)]
    return errors
