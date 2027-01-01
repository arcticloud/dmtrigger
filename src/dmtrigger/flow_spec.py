"""FlowSpec v1: parse, validate and serialize Instagram flow documents; compile legacy WordSpec.

Contract: docs/flow-schema.md (normative format).
Stdlib only. A parsed document is a plain dict; the server keeps publication state outside it.
"""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from datetime import datetime
from urllib.parse import urlsplit

from .config import CHANNELS
from .entrypoints import ITEM_PREFIX, REFERRAL_TRIGGERS, referral_match_errors
from .matching import expand_aliases
from .texts import NAME, WordSpec, press_delay_s

SCHEMA = 1
MAX_NODES = 250
MAX_TRIGGERS = 50
NAME_MAX = 120
ACTIONS_MAX = 20
WEIGHT_TOTAL_MAX = 1_000_000
DELAY_SECONDS_MAX = 604_800
COOLDOWN_MAX_S = 604_800
TEXT_PLAIN_BYTES = 1_000          # plain DM
TEXT_BUTTONS_CHARS = 640          # DM with a button template
TEXT_PUBLIC_CHARS = 2_200         # public comment reply
BUTTON_TITLE_MAX = 20
BUTTONS_MAX = 3
QUICK_REPLIES_MAX = 13
CARDS_MAX = 10
CARD_TEXT_MAX = 80                # generic template title and subtitle
TEXT_VARIANTS_MAX = 40
QUESTION_FORMATS = ("text", "email", "phone", "number")
QUESTION_RETRIES_MAX = 5
QUESTION_RETRIES_DEFAULT = 2
QUESTION_TIMEOUT_S = (60, 86_400)
QUESTION_TIMEOUT_DEFAULT_S = 82_800    # 23 h: the `else` message still fits the 24 h window
AI_EXITS = ("answered", "unsure", "failed")
AI_INSTRUCTIONS_MAX = 1_000
INTERNAL_PAYLOAD_PREFIXES = ("dmtrigger2:", "dmtrigger:", ITEM_PREFIX)   # run buttons, legacy, starters and menu; never user words

ID_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}"
_MAX_SAFE_JS_INT = 9_007_199_254_740_991              # 2**53 - 1: every integer in this range is an exact JS number
_ID = re.compile(r"^" + ID_PATTERN + r"$")
_PRODUCT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_FIELD_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
_TEMPLATE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
_RFC3339_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]00:00)$")

BOOKING_TIMEOUT_DEFAULT_S = QUESTION_TIMEOUT_DEFAULT_S
BOOKING_TEXT_BYTES = 700               # a text with times gets the day, the time zone or a notice next to it
NODE_TYPES = ("start", "end", "message", "condition", "randomizer", "delay", "action", "goto", "question", "ai_answer",
              "booking")
_NODE_FIELDS = {          # required beyond "type", optional beyond "ui"
    "start": (("next",), ()),
    "end": ((), ()),
    "message": (("blocks",), ("channel", "delivery", "next", "when")),
    "condition": (("branches", "else"), ()),
    "randomizer": (("variants",), ()),
    "delay": (("next",), ("seconds", "seconds_max", "until")),
    "action": (("actions", "next"), ()),
    "goto": (("target",), ()),
    "question": (("text", "save_to", "format", "next"), ("retry_text", "max_retries", "timeout_s", "else")),
    "ai_answer": ((), ("instructions", "save_question_from", *AI_EXITS)),
    "booking": (("none_text", "booked"), ("service", "manage", "day_text", "time_text", "confirmed_text",
                                          "pending_text", "manage_text", "cancelled_text", "timeout_s", "none",
                                          "timeout")),
}
_BOOKING_TEXTS = {                      # by `manage`: the texts such a node needs, and whether something is added
    False: {"day_text": True, "time_text": True, "confirmed_text": False, "pending_text": False, "none_text": True},
    True: {"manage_text": True, "cancelled_text": False, "none_text": True}}
TRIGGER_TYPES = ("comment_keyword", "dm_keyword", "story_reply", "story_mention", "welcome",
                 "default_reply", "postback", "external_event", "tag_added", "field_changed", "live_comment",
                 *REFERRAL_TRIGGERS)
_TEXT_MATCH_TRIGGERS = ("comment_keyword", "dm_keyword", "story_reply", "story_mention", "welcome",
                        "default_reply", "live_comment")
_COMMENT_ONLY_TRIGGERS = ("comment_keyword", "live_comment")
_RICH_BLOCKS = ("image", "quick_replies", "cards")          # only possible in a DM
UNARY_OPS = ("exists", "is_true", "is_false")
BINARY_OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "contains", "in", "not_in")
OPS = frozenset(UNARY_OPS + BINARY_OPS)
_ACTION_FIELDS = {       # (required, optional) exact fields of every action type
    "add_tag": ({"tag"}, set()),
    "remove_tag": ({"tag"}, set()),
    "set_field": ({"field", "value"}, set()),
    "unset_field": ({"field"}, set()),
    "set_optin": (set(), set()),
    "set_optout": (set(), set()),
    "start_flow": ({"flow_id"}, set()),
    "subscribe_sequence": ({"sequence"}, set()),
    "unsubscribe_sequence": ({"sequence"}, set()),
    "http_request": ({"url", "method"}, {"body", "response_map"}),
    "notify_admin": ({"text"}, set()),
    "pause_automation": (set(), {"seconds"}),
    "resume_automation": (set(), set()),
    "assign_thread": ({"assignee"}, set()),
    "set_thread_status": ({"status"}, set()),
}
TEMPLATE_ROOTS = ("contact.username", "contact.first_name", "contact.email", "contact.ig_id",
                  "contact.tags", "contact.optin",
                  "message.text", "trigger.media_id", "trigger.ref", "trigger.ad_id", "now")
FOLLOWER_PATH = "contact.is_follower"      # predicates only: read live from Meta when a condition asks
OPEN_PATH = "account.is_open"               # predicates only: the working hours, compared when a condition asks
BOOKING_PREFIX = "booking."                # booking.<service>.starts_at_text, in predicates also .active
_BOOKING_PATH = re.compile(r"booking\." + ID_PATTERN + r"\.(starts_at_text|active)")
LINK_PREFIX = "link."                      # predicates only: link.<node id>.<button id>, read when a condition asks
PAYMENT_PREFIX = "payment."                # predicates only: payment.<product id>, read when a condition asks
DM_COOLDOWN_S = 600               # legacy dm_keyword cooldown kept by the compiled preset
RECHECK_DELAY_S = 3               # legacy "check again" delay


class ValidationError(ValueError):
    """Everything wrong with one document: errors is [{path, message}], path is a JSON Pointer."""

    def __init__(self, errors: list[tuple[str, str]]):
        self.errors = [{"path": p, "message": m} for p, m in errors]
        head = "; ".join(f"{p}: {m}" for p, m in list(errors)[:5])
        super().__init__(f"{len(self.errors)} error(s): {head}")


class _Errors(list):
    """Everything wrong with one document as (pointer, message); `gaps` are the ones a draft may be saved with."""

    def __init__(self) -> None:
        super().__init__()
        self.gaps: list[tuple[str, str]] = []

    @property
    def broken(self) -> bool:
        return len(self) > len(self.gaps)


def _gap(errs: list, path: str, message: str) -> None:
    """Report something unfinished: an empty text, a line that leads nowhere yet, a text over a Meta limit, a loop
    without a pause. A plain ``errs.append`` reports a broken document, which nothing may store. Broadcasts and sequences
    share the checks with a plain list: for them every problem is an error."""
    errs.append((path, message))
    if isinstance(errs, _Errors):
        errs.gaps.append((path, message))


def _esc(key: object) -> str:
    s = key if isinstance(key, str) else str(key)
    return s.replace("~", "~0").replace("/", "~1")


def _ok_str(v: object) -> bool:
    return isinstance(v, str)


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_finite_js(v: int | float) -> bool:
    """A number a JS double holds: finite floats and ints within ±(2**53 - 1).
    Never converts to float, so huge ints cannot overflow."""
    if isinstance(v, int):
        return -_MAX_SAFE_JS_INT <= v <= _MAX_SAFE_JS_INT
    return math.isfinite(v)


def _check_js_num(errs: list, path: str, v: object) -> None:
    """A canvas coordinate: a number exactly representable as a finite JS number."""
    if not _is_num(v):
        errs.append((path, "number required"))
    elif not _is_finite_js(v):
        errs.append((path, "coordinate exceeds the finite JS number range"))


def _exact_fields(errs: list, path: str, obj: dict, required: tuple | set, optional: tuple | set = ()) -> None:
    keys = set(obj)
    for k in sorted(keys - set(required) - set(optional)):
        errs.append((f"{path}/{_esc(k)}", f"unknown field {k!r}"))
    for k in sorted(set(required) - keys):
        if k in ("next", "else", "target", "booked"):
            _gap(errs, path, f"missing field {k!r}")
        else:
            errs.append((path, f"missing field {k!r}"))


def _template_path_ok(path: str) -> bool:
    if path in TEMPLATE_ROOTS:
        return True
    if path.startswith(BOOKING_PREFIX):
        return bool(_BOOKING_PATH.fullmatch(path)) and path.endswith("_text")
    root, sep, key = path.partition(".")
    return sep == "." and root in ("field", "flow") and bool(_FIELD_KEY.match(key))


def _check_templates(errs: list, path: str, text: str) -> None:
    for m in _TEMPLATE.finditer(text):
        if not _template_path_ok(m.group(1)):
            _gap(errs, path, f"unsupported template path {m.group(1)!r}")


def _check_templates_deep(errs: list, path: str, v: object) -> None:
    """Check template paths in every string of a JSON value (request bodies)."""
    if isinstance(v, str):
        _check_templates(errs, path, v)
    elif isinstance(v, dict):
        for k, x in v.items():
            _check_templates_deep(errs, f"{path}/{_esc(k)}", x)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _check_templates_deep(errs, f"{path}/{i}", x)


def _check_url(errs: list, path: str, url: object, *, fragment: bool = False) -> None:
    if not _ok_str(url):
        errs.append((path, "required https URL"))
        return
    if not url.strip():
        _gap(errs, path, "required https URL")
        return
    if "{{" in url:
        _gap(errs, path, "URL templates are not allowed")
        return
    try:
        p = urlsplit(url)
    except ValueError:
        _gap(errs, path, "invalid URL")
        return
    if p.scheme != "https" or not p.netloc:
        _gap(errs, path, "absolute https:// URL required")
    if p.username is not None or p.password is not None:
        _gap(errs, path, "URL must not contain credentials")
    if fragment and p.fragment:
        _gap(errs, path, "URL fragments are not allowed")


def _check_text(errs: list, path: str, text: object, message: str) -> bool:
    """A text a person types: it must be a string, and it is unfinished while it is blank."""
    if not _ok_str(text):
        errs.append((path, message))
        return False
    if not text.strip():
        _gap(errs, path, message)
        return False
    return True


def _check_line(errs: list, path: str, target: object, nodes: dict) -> None:
    """A line to the next node. Not connected yet is a gap, a node that does not exist is a broken document."""
    if target is None or target == "":
        _gap(errs, path, "required reference is missing")
    elif not _ok_str(target) or target not in nodes:
        errs.append((path, f"unknown node {target!r}"))


def _validate_predicate(errs: list, path: str, pred: object, known_links: set[str]) -> None:
    if not isinstance(pred, dict):
        errs.append((path, "expected an object"))
        return
    _exact_fields(errs, path, pred, ("field", "op"), ("value",))
    field = pred.get("field")
    if not _ok_str(field):
        errs.append((f"{path}/field", "unsupported field path"))
        field = ""
    elif field.startswith(LINK_PREFIX):
        if field[len(LINK_PREFIX):] not in known_links:
            _gap(errs, f"{path}/field", "no such link button in this flow: link.<node id>.<button id> required")
    elif field.startswith(PAYMENT_PREFIX):
        if not _PRODUCT_ID.fullmatch(field[len(PAYMENT_PREFIX):]):
            _gap(errs, f"{path}/field", "choose a product: payment.<product id> required")
    elif not (field in (FOLLOWER_PATH, OPEN_PATH) or _BOOKING_PATH.fullmatch(field) or _template_path_ok(field)):
        _gap(errs, f"{path}/field", "unsupported field path")
    op = pred.get("op")
    if not _ok_str(op) or op not in OPS:
        errs.append((f"{path}/op", f"unknown operator {op!r}"))
        return
    active = field.startswith(BOOKING_PREFIX) and field.endswith(".active")
    if (field == OPEN_PATH or active or field.startswith((LINK_PREFIX, PAYMENT_PREFIX))) and op not in ("is_true", "is_false"):
        errs.append((f"{path}/op", f"{field} takes only 'is_true' or 'is_false'"))
        return
    if op in BINARY_OPS and "value" not in pred:
        _gap(errs, path, f"operator {op!r} needs a value")
    if op in UNARY_OPS and "value" in pred:
        errs.append((f"{path}/value", f"operator {op!r} takes no value"))


def _entries(block: object, key: str) -> list:
    items = block.get(key) if isinstance(block, dict) else None
    return items if isinstance(items, list) else []


def message_postbacks(node: dict) -> list[tuple[str, dict]]:
    """Every (pointer within the node, entry) whose press continues the graph: postback buttons,
    quick replies and postback buttons of cards. Tolerates malformed input for the validator."""
    found: list[tuple[str, dict]] = []

    def postbacks(path: str, holder: object) -> None:
        for i, btn in enumerate(_entries(holder, "buttons")):
            if isinstance(btn, dict) and btn.get("type") == "postback":
                found.append((f"{path}/buttons/{i}", btn))

    for bi, block in enumerate(_entries(node, "blocks")):
        kind = block.get("type") if isinstance(block, dict) else None
        path = f"/blocks/{bi}"
        if kind == "buttons":
            postbacks(path, block)
        elif kind == "quick_replies":
            found.extend((f"{path}/replies/{i}", r) for i, r in enumerate(_entries(block, "replies"))
                         if isinstance(r, dict))
        elif kind == "cards":
            for i, card in enumerate(_entries(block, "cards")):
                postbacks(f"{path}/cards/{i}", card)
    return found


def link_buttons(nodes: dict) -> set[str]:
    """Every link button of a flow, cards included, as `<node id>.<button id>`: ids are unique within a node only.
    Tolerates malformed input for the validator."""
    holders = [(nid, holder) for nid, node in nodes.items() for block in _entries(node, "blocks")
               for holder in (block, *_entries(block, "cards"))]
    return {f"{nid}.{btn.get('id')}" for nid, holder in holders for btn in _entries(holder, "buttons")
            if isinstance(btn, dict) and btn.get("type") == "url"}


def _validate_entry(errs: list, path: str, entry: dict, seen: set[str]) -> None:
    """The id and title rules shared by buttons and quick replies."""
    bid = entry.get("id")
    if not _ok_str(bid) or not _ID.fullmatch(bid):
        errs.append((f"{path}/id", f"id must match {ID_PATTERN}"))
    elif bid in seen:
        errs.append((f"{path}/id", f"duplicate button id {bid!r}"))
    else:
        seen.add(bid)
    title, problem = entry.get("title"), f"button title: 1-{BUTTON_TITLE_MAX} characters"
    if _check_text(errs, f"{path}/title", title, problem) and len(title.strip()) > BUTTON_TITLE_MAX:
        _gap(errs, f"{path}/title", problem)


def _validate_buttons(errs: list, path: str, btns: list, seen: set[str]) -> None:
    for j, btn in enumerate(btns):
        tp = f"{path}/{j}"
        if not isinstance(btn, dict):
            errs.append((tp, "expected an object"))
            continue
        kind = btn.get("type")
        if kind == "url":
            _exact_fields(errs, tp, btn, ("id", "type", "title"), ("url", "product"))
        elif kind == "postback":
            _exact_fields(errs, tp, btn, ("id", "type", "title", "next"))
        else:
            errs.append((f"{tp}/type", "button type must be 'url' or 'postback'"))
            continue
        _validate_entry(errs, tp, btn, seen)
        if kind == "url" and "product" in btn:
            if "url" in btn:
                errs.append((tp, "a link button has either url or product"))
            elif (_check_text(errs, f"{tp}/product", btn["product"], "choose a product")
                  and not _PRODUCT_ID.fullmatch(btn["product"])):
                errs.append((f"{tp}/product", "product must be the id of a payment product"))
        elif kind == "url":
            if "url" not in btn:
                _gap(errs, tp, "missing field 'url'")
            _check_url(errs, f"{tp}/url", btn.get("url"))


def _check_items(errs: list, path: str, items: object, most: int, name: str) -> bool:
    """A list with 1 to `most` items; an empty one is unfinished."""
    if not isinstance(items, list) or len(items) > most:
        errs.append((path, f"1-{most} {name} required"))
        return False
    if not items:
        _gap(errs, path, f"1-{most} {name} required")
        return False
    return True


def _validate_cards(errs: list, path: str, block: dict) -> None:
    _exact_fields(errs, path, block, ("type", "cards"))
    cards = block.get("cards")
    if not _check_items(errs, f"{path}/cards", cards, CARDS_MAX, "cards"):
        return
    seen: set[str] = set()                     # ids are unique within the node, not within one card
    for i, card in enumerate(cards):
        cp = f"{path}/cards/{i}"
        if not isinstance(card, dict):
            errs.append((cp, "expected an object"))
            continue
        _exact_fields(errs, cp, card, ("title",), ("subtitle", "image_url", "buttons"))
        for key in ("title", "subtitle"):
            if key not in card:
                continue
            text, problem = card[key], f"card {key}: 1-{CARD_TEXT_MAX} characters"
            if not _check_text(errs, f"{cp}/{key}", text, problem):
                continue
            if len(text) > CARD_TEXT_MAX:
                _gap(errs, f"{cp}/{key}", problem)
            else:
                _check_templates(errs, f"{cp}/{key}", text)
        if "image_url" in card:
            _check_url(errs, f"{cp}/image_url", card["image_url"])
        btns = card.get("buttons", [])
        if not isinstance(btns, list) or len(btns) > BUTTONS_MAX:
            errs.append((f"{cp}/buttons", f"at most {BUTTONS_MAX} buttons"))
            btns = []
        _validate_buttons(errs, f"{cp}/buttons", btns, seen)
        if not btns and "subtitle" not in card and "image_url" not in card:
            _gap(errs, cp, "a card needs a subtitle, an image or a button besides its title")


def asks_follower(node: dict) -> bool:
    """Whether a validated condition needs the live follower status."""
    return any(br["when"]["field"] == FOLLOWER_PATH for br in node["branches"])


def asks_hours(node: dict) -> bool:
    """Whether a validated node is a condition about the working hours."""
    return any(br["when"]["field"] == OPEN_PATH for br in node.get("branches", ()))


def asked_links(node: dict) -> set[str]:
    """The link buttons a validated condition asks about, as in `link_buttons`."""
    fields = (br["when"]["field"] for br in node.get("branches", ()))
    return {field[len(LINK_PREFIX):] for field in fields if field.startswith(LINK_PREFIX)}


def product_buttons(node: dict) -> list[tuple[str, dict]]:
    """Every (pointer within the node, button) of a validated message that sells a product."""
    holders = [(f"/blocks/{i}", block) for i, block in enumerate(_entries(node, "blocks"))]
    holders += [(f"{path}/cards/{i}", card) for path, block in holders
                for i, card in enumerate(_entries(block, "cards"))]
    return [(f"{path}/buttons/{i}", btn) for path, holder in holders
            for i, btn in enumerate(_entries(holder, "buttons")) if "product" in btn]


def asked_products(node: dict) -> set[str]:
    """The payment products a validated condition asks about."""
    fields = (br["when"]["field"] for br in node.get("branches", ()))
    return {field[len(PAYMENT_PREFIX):] for field in fields if field.startswith(PAYMENT_PREFIX)}


def _validate_blocks(errs: list, path: str, node: dict) -> dict:
    """Validate message blocks; return {texts, buttons, rich} for channel limit checks.

    `rich` marks blocks that only exist in a DM: image, quick_replies and cards."""
    info = {"texts": [], "buttons": False, "rich": False}
    blocks = node.get("blocks")
    if not isinstance(blocks, list):
        errs.append((f"{path}/blocks", "a message needs at least one block"))
        return info
    if not blocks:
        _gap(errs, f"{path}/blocks", "a message needs at least one block")
        return info
    kinds = [b.get("type") if isinstance(b, dict) else None for b in blocks]
    info["rich"] = any(k in _RICH_BLOCKS for k in kinds)
    if kinds == ["cards"]:
        _validate_cards(errs, f"{path}/blocks/0", blocks[0])
        return info
    if "cards" in kinds:
        errs.append((f"{path}/blocks", "a cards block must be the only block of a message"))
        return info
    unknown = any(k not in ("text", "image", "buttons", "quick_replies") for k in kinds)
    if kinds[0] != "text" or unknown or any(kinds.count(k) > 1 for k in kinds):
        errs.append((f"{path}/blocks", "one text block first, optionally followed by one image block "
                                       "and one buttons or quick_replies block"))
        if unknown or kinds.count("text") != 1:
            return info
    if "buttons" in kinds and "quick_replies" in kinds:
        errs.append((f"{path}/blocks", "quick_replies cannot be combined with buttons"))
    for i, b in enumerate(blocks):
        bp = f"{path}/blocks/{i}"
        kind = b["type"]
        if kind == "text":
            _exact_fields(errs, bp, b, ("type", "text"), ("variants",))
            texts = [(f"{bp}/text", b.get("text"))]
            if "variants" in b and _check_items(errs, f"{bp}/variants", b["variants"], TEXT_VARIANTS_MAX, "variants"):
                texts += [(f"{bp}/variants/{j}", text) for j, text in enumerate(b["variants"])]
            for tp, text in texts:
                if _check_text(errs, tp, text, "message text must be a nonblank string"):
                    _check_templates(errs, tp, text)
                    info["texts"].append(text)
        elif kind == "image":
            _exact_fields(errs, bp, b, ("type", "url"))
            _check_url(errs, f"{bp}/url", b.get("url"))
        elif kind == "buttons":
            _exact_fields(errs, bp, b, ("type", "buttons"))
            btns = b.get("buttons")
            if not _check_items(errs, f"{bp}/buttons", btns, BUTTONS_MAX, "buttons"):
                continue
            info["buttons"] = True
            _validate_buttons(errs, f"{bp}/buttons", btns, set())
        else:
            _exact_fields(errs, bp, b, ("type", "replies"))
            replies = b.get("replies")
            if not _check_items(errs, f"{bp}/replies", replies, QUICK_REPLIES_MAX, "quick replies"):
                continue
            seen: set[str] = set()
            for j, reply in enumerate(replies):
                rp = f"{bp}/replies/{j}"
                if not isinstance(reply, dict):
                    errs.append((rp, "expected an object"))
                    continue
                _exact_fields(errs, rp, reply, ("id", "title", "next"))
                _validate_entry(errs, rp, reply, seen)
    return info


def _validate_message_limits(errs: list, path: str, node: dict, info: dict) -> None:
    """Literal text limits; template interpolation is the runtime's business (a missing value
    renders as an empty string, a username is short, so the literal text is the ceiling)."""
    if node.get("delivery") == "comment_reply" and (info["buttons"] or info["rich"]):
        errs.append((f"{path}/blocks", "public replies accept text only"))
    if not info["texts"]:
        return
    text = max(info["texts"], key=len)
    if node.get("delivery") == "comment_reply":
        if len(text) > TEXT_PUBLIC_CHARS:
            _gap(errs, f"{path}/blocks", f"text is {len(text)} chars, exceeds {TEXT_PUBLIC_CHARS} for a public reply")
    elif info["buttons"]:
        if len(text) > TEXT_BUTTONS_CHARS:
            _gap(errs, f"{path}/blocks", f"text is {len(text)} chars, exceeds {TEXT_BUTTONS_CHARS} with buttons")
    elif max(len(text.encode("utf-8")) for text in info["texts"]) > TEXT_PLAIN_BYTES:
        _gap(errs, f"{path}/blocks", f"text is over {TEXT_PLAIN_BYTES} UTF-8 bytes for a plain DM")


def _is_utc_time(text: str) -> bool:
    try:
        return bool(_RFC3339_UTC.match(text) and datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return False


def _validate_question(errs: list, path: str, node: dict) -> None:
    for key in ("text", "retry_text"):
        if key not in node:
            continue
        text = node[key]
        if not _check_text(errs, f"{path}/{key}", text, "question text must be a nonblank string"):
            continue
        _check_templates(errs, f"{path}/{key}", text)
        if len(text.encode("utf-8")) > TEXT_PLAIN_BYTES:
            _gap(errs, f"{path}/{key}", f"text is over {TEXT_PLAIN_BYTES} UTF-8 bytes for a plain DM")
    save_to, problem = node.get("save_to"), "save_to must be contact.email, contact.first_name or field.<key>"
    if save_to in ("", "field."):
        _gap(errs, f"{path}/save_to", problem)
    elif save_to not in ("contact.email", "contact.first_name") and not (
            _ok_str(save_to) and save_to.startswith("field.") and _FIELD_KEY.fullmatch(save_to[6:])):
        errs.append((f"{path}/save_to", problem))
    if node.get("format") not in QUESTION_FORMATS:
        errs.append((f"{path}/format", f"format must be one of {', '.join(QUESTION_FORMATS)}"))
    for key, (low, high) in (("max_retries", (0, QUESTION_RETRIES_MAX)), ("timeout_s", QUESTION_TIMEOUT_S)):
        if key in node and (not _is_int(node[key]) or not low <= node[key] <= high):
            errs.append((f"{path}/{key}", f"integer {low}-{high} required"))


def _validate_ai_answer(errs: list, path: str, node: dict) -> None:
    text = node.get("instructions", "")
    if not _ok_str(text):
        errs.append((f"{path}/instructions", "instructions must be a string"))
    elif len(text) > AI_INSTRUCTIONS_MAX:
        _gap(errs, f"{path}/instructions", f"instructions: at most {AI_INSTRUCTIONS_MAX} characters")
    elif _TEMPLATE.search(text):
        _gap(errs, f"{path}/instructions", "instructions take no templates: nothing about the person goes to the model")
    if node.get("save_question_from", "last_message") != "last_message":
        errs.append((f"{path}/save_question_from", "save_question_from must be 'last_message'"))


def _validate_booking(errs: list, path: str, node: dict) -> None:
    manage = node.get("manage", False)
    if type(manage) is not bool:
        errs.append((f"{path}/manage", "manage must be true or false"))
        return
    if not manage:                          # `manage` shows the bookings of all services
        service, problem = node.get("service"), "choose the service people book"
        if service in (None, ""):
            _gap(errs, f"{path}/service", problem)
        elif not _ok_str(service) or not _ID.fullmatch(service):
            errs.append((f"{path}/service", problem))
    for key, extended in _BOOKING_TEXTS[manage].items():
        text, most = node.get(key), BOOKING_TEXT_BYTES if extended else TEXT_PLAIN_BYTES
        if key not in node:
            _gap(errs, f"{path}/{key}", "a nonblank text required")
        elif _check_text(errs, f"{path}/{key}", text, "a nonblank text required"):
            _check_templates(errs, f"{path}/{key}", text)
            if len(text.encode("utf-8")) > most:
                _gap(errs, f"{path}/{key}", f"text is over {most} UTF-8 bytes")
    low, high = QUESTION_TIMEOUT_S
    if "timeout_s" in node and (not _is_int(node["timeout_s"]) or not low <= node["timeout_s"] <= high):
        errs.append((f"{path}/timeout_s", f"integer {low}-{high} required"))


def _validate_action(errs: list, path: str, a: object) -> None:
    if not isinstance(a, dict):
        errs.append((path, "expected an object"))
        return
    kind = a.get("type")
    if not _ok_str(kind) or kind not in _ACTION_FIELDS:
        errs.append((f"{path}/type", f"unknown action type {kind!r}"))
        return
    required, optional = _ACTION_FIELDS[kind]
    keys = set(a) - {"type"}
    for k in sorted(keys - set(required) - set(optional)):
        errs.append((f"{path}/{_esc(k)}", f"unknown field {k!r}"))
    for k in sorted(set(required) - keys - {"flow_id"}):
        errs.append((path, f"missing field {k!r}"))
    if kind in ("add_tag", "remove_tag"):
        _check_text(errs, f"{path}/tag", a.get("tag"), "tag key required")
    if kind in ("set_field", "unset_field") and not _ok_str(a.get("field")):
        errs.append((f"{path}/field", "field key required"))
    if kind == "start_flow":                    # not chosen yet is a gap, like an empty sequence
        _check_text(errs, f"{path}/flow_id", a.get("flow_id", ""), "flow id required")
    if kind in ("subscribe_sequence", "unsubscribe_sequence"):
        _check_text(errs, f"{path}/sequence", a.get("sequence"), "sequence key required")
    if kind == "http_request":
        method = a.get("method")
        if method not in ("GET", "POST"):
            errs.append((f"{path}/method", "method must be GET or POST"))
        _check_url(errs, f"{path}/url", a.get("url"), fragment=True)
        if "body" in a:
            if method == "GET":
                errs.append((f"{path}/body", "GET requests take no body"))
            else:
                # numeric rules (finite floats, JS-range integers) and surrogates are
                # enforced for the whole document by _scan_json_values in parse_spec
                _check_templates_deep(errs, f"{path}/body", a["body"])
        if "response_map" in a:
            rm = a["response_map"]
            if not isinstance(rm, dict) or not all(
                    _ok_str(k) and isinstance(v, list) and all(_ok_str(x) for x in v)
                    for k, v in rm.items()):
                errs.append((f"{path}/response_map", "maps field keys to arrays of object keys"))
    if kind == "notify_admin" and _check_text(errs, f"{path}/text", a.get("text"), "notification text required"):
        _check_templates(errs, f"{path}/text", a["text"])
    if kind == "pause_automation" and "seconds" in a:
        s = a["seconds"]
        if not _is_int(s) or s <= 0:
            errs.append((f"{path}/seconds", "seconds must be a positive integer"))
    if kind == "assign_thread" and not (a.get("assignee") is None or _ok_str(a.get("assignee"))):
        errs.append((f"{path}/assignee", "assignee must be a string or null"))
    if kind == "set_thread_status" and a.get("status") not in ("open", "closed", "snoozed"):
        errs.append((f"{path}/status", "status must be open, closed or snoozed"))


def _validate_trigger(errs: list, path: str, t: object, seen: set[str]) -> None:
    if not isinstance(t, dict):
        errs.append((path, "expected an object"))
        return
    kind = t.get("type")
    _exact_fields(errs, path, t, ("id", "type"), ("match",))
    tid = t.get("id")
    if not _ok_str(tid) or not _ID.fullmatch(tid):
        errs.append((f"{path}/id", f"id must match {ID_PATTERN}"))
    elif tid in seen:
        errs.append((f"{path}/id", f"duplicate trigger id {tid!r}"))
    else:
        seen.add(tid)
    if not _ok_str(kind) or kind not in TRIGGER_TYPES:
        errs.append((f"{path}/type", f"unknown trigger type {kind!r}"))
        return
    m = t.get("match")
    if kind == "postback":
        if not isinstance(m, dict):
            errs.append((f"{path}/match", "postback needs a match object"))
            return
        _exact_fields(errs, f"{path}/match", m, ("payload",), ("cooldown_s",))
        payload = m.get("payload")
        if _check_text(errs, f"{path}/match/payload", payload, "payload required") \
                and payload.startswith(INTERNAL_PAYLOAD_PREFIXES):
            _gap(errs, f"{path}/match/payload", "payload collides with the internal run namespace")
        _check_cooldown(errs, f"{path}", m)
        return
    if kind in ("external_event", "tag_added", "field_changed"):
        if not isinstance(m, dict):
            errs.append((f"{path}/match", f"{kind} needs a match object"))
            return
        if kind == "external_event":
            _exact_fields(errs, f"{path}/match", m, ("name",), ("cooldown_s",))
            _check_text(errs, f"{path}/match/name", m.get("name"), "event name required")
        elif kind == "tag_added":
            _exact_fields(errs, f"{path}/match", m, ("tag",), ("cooldown_s",))
            _check_text(errs, f"{path}/match/tag", m.get("tag"), "tag key required")
        else:
            _exact_fields(errs, f"{path}/match", m, ("field",), ("cooldown_s",))
            if not _ok_str(m.get("field")):
                errs.append((f"{path}/match/field", "field key required"))
        _check_cooldown(errs, f"{path}", m)
        return
    if m is None:
        return
    if not isinstance(m, dict):
        errs.append((f"{path}/match", "match must be an object"))
        return
    if kind in REFERRAL_TRIGGERS:
        _exact_fields(errs, f"{path}/match", m, (), ("ref", "cooldown_s", *(("ad_ids",) if kind == "ad_click" else ())))
        errs += [(f"{path}/match{where}", message) for where, message in referral_match_errors(kind, m)]
        _check_cooldown(errs, f"{path}", m)
        return
    optional = {"whole_word", "contains", "equals", "starts_with", "exclude", "not_contains",
                "cooldown_s"}
    if kind in _COMMENT_ONLY_TRIGGERS:
        optional |= {"media_ids", "first_comment_per_user_per_post"}
    if kind == "comment_keyword":
        optional.add("next_media")
    _exact_fields(errs, f"{path}/match", m, (), optional)
    for key in ("whole_word", "contains", "equals", "starts_with", "exclude", "not_contains"):
        if key in m:
            v = m[key]
            if not isinstance(v, list) or not all(_ok_str(x) for x in v):
                errs.append((f"{path}/match/{key}", "array of strings required"))
    if kind in _COMMENT_ONLY_TRIGGERS and "media_ids" in m:
        v = m["media_ids"]
        if not isinstance(v, list) or not all(_ok_str(x) and x for x in v):
            errs.append((f"{path}/match/media_ids", "array of media id strings required"))
    if kind == "comment_keyword" and "next_media" in m:
        if not isinstance(m["next_media"], bool):
            errs.append((f"{path}/match/next_media", "boolean required"))
        elif m["next_media"] and "media_ids" in m:
            errs.append((f"{path}/match/next_media", "next_media and media_ids exclude each other"))
    if kind in _COMMENT_ONLY_TRIGGERS and "first_comment_per_user_per_post" in m \
            and not isinstance(m["first_comment_per_user_per_post"], bool):
        errs.append((f"{path}/match/first_comment_per_user_per_post", "boolean required"))
    _check_cooldown(errs, f"{path}", m)


def _check_cooldown(errs: list, path: str, m: dict) -> None:
    """cooldown_s sits inside match and applies to every trigger type."""
    if "cooldown_s" not in m:
        return
    cs = m["cooldown_s"]
    if not _is_int(cs) or not 0 <= cs <= COOLDOWN_MAX_S:
        errs.append((f"{path}/match/cooldown_s", f"integer 0-{COOLDOWN_MAX_S} required"))


def _immediate_targets(node: dict) -> list[str]:
    t = node.get("type")
    if t in ("start", "message", "action"):
        out = [node.get("next")]
    elif t == "condition":
        out = [br.get("next") for br in node.get("branches") or []] + [node.get("else")]
    elif t == "randomizer":
        out = [v.get("next") for v in node.get("variants") or []]
    elif t == "goto":
        out = [node.get("target")]
    elif t == "ai_answer":
        out = [node.get(key) for key in AI_EXITS]
    elif t == "booking":
        out = [node.get("none")]        # at once when nothing is free; the other exits follow a press or a long silence
    else:
        out = []                        # delay and question defer; end has no targets
    return [x for x in out if isinstance(x, str)]


def _validate_first_reply(errs: list, spec: dict) -> None:
    """The first answer to a comment is one private reply: text and one postback button, nothing richer.

    Walks everything reachable from a comment before any press. A public reply and a message for the `dm`
    source are not that answer, so the walk continues behind them; any other message ends it."""
    if not any(t["type"] in _COMMENT_ONLY_TRIGGERS for t in spec["triggers"]):
        return
    nodes, seen, todo = spec["nodes"], set(), [spec["entry"]]
    while todo:
        nid = todo.pop()
        if nid in seen or nid not in nodes:             # a draft may have lines that lead nowhere yet
            continue
        seen.add(nid)
        node = nodes[nid]
        if node["type"] == "message" and node.get("delivery") != "comment_reply" \
                and (node.get("when") or {}).get("source") != "dm":
            buttons = [btn for b in node["blocks"] if b["type"] == "buttons" for btn in b["buttons"]]
            if any(b["type"] in _RICH_BLOCKS for b in node["blocks"]) \
                    or [btn["type"] for btn in buttons] != ["postback"]:           # as runtime's private_reply does
                _gap(errs, f"/nodes/{_esc(nid)}/blocks",
                         "first_reply: the first answer to a comment must be text with one postback button")
            continue
        if node["type"] == "question":
            _gap(errs, f"/nodes/{_esc(nid)}", "first_reply: a question cannot be the first answer to a comment")
            continue
        if node["type"] == "ai_answer":
            _gap(errs, f"/nodes/{_esc(nid)}", "first_reply: an AI answer cannot be the first answer to a comment")
            continue
        if node["type"] == "booking":
            _gap(errs, f"/nodes/{_esc(nid)}", "first_reply: a list of times cannot be the first answer to a comment")
            continue
        todo += [node.get("next")] if node["type"] == "delay" else _immediate_targets(node)


def _validate_edges_and_cycles(errs: list, spec: dict) -> None:
    """Every reference must exist; a cycle of only immediate edges is rejected.

    Immediate edges: start.next, message.next, condition branch/else, randomizer variants,
    action.next, goto.target, the exits of ai_answer. Edges crossed via delay (delay.next or a postback button's next)
    break the immediate chain, so loops through them are legal.
    """
    nodes = spec["nodes"]

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {nid: WHITE for nid in nodes}
    stack: list[str] = []

    def visit(nid: str) -> None:
        color[nid] = GRAY
        stack.append(nid)
        for x in _immediate_targets(nodes[nid]):
            if x not in nodes:
                continue                     # dangling refs already reported
            cx = color[x]
            if cx == GRAY:
                cycle = stack[stack.index(x):] + [x]
                _gap(errs, f"/nodes/{_esc(x)}",
                     f"cycle of immediate edges: {' -> '.join(cycle)} (route it through delay or postback)")
            elif cx == WHITE:
                visit(x)
        stack.pop()
        color[nid] = BLACK

    entry = spec.get("entry")
    if entry in nodes:
        visit(entry)
    for nid in nodes:                          # unreachable parts are checked too
        if color[nid] == WHITE:
            visit(nid)


def _validate_doc(raw: dict, *, draft: bool = False) -> tuple[dict, list[tuple[str, str]]]:
    """Return the normalized document and its gaps; without `draft` a gap is an error like any other."""
    errs = _Errors()
    _exact_fields(errs, "", raw, ("schema", "id", "name", "entry", "nodes"),
                  ("triggers", "variables"))
    if not _is_int(raw.get("schema")) or raw.get("schema") != SCHEMA:
        errs.append(("/schema", f"schema must be the integer {SCHEMA}"))
    fid = raw.get("id")
    if not _ok_str(fid) or not _ID.fullmatch(fid):
        errs.append(("/id", f"id must match {ID_PATTERN}"))
    name, problem = raw.get("name"), f"name: nonblank, at most {NAME_MAX} characters"
    if _check_text(errs, "/name", name, problem) and len(name.strip()) > NAME_MAX:
        errs.append(("/name", problem))
    nodes = raw.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        errs.append(("/nodes", "a flow needs at least one node"))
        nodes = {}
    if len(nodes) > MAX_NODES:
        errs.append(("/nodes", f"at most {MAX_NODES} nodes"))
    for nid, node in nodes.items():
        if not _ok_str(nid) or not _ID.fullmatch(nid):
            errs.append((f"/nodes/{_esc(nid)}", f"node id must match {ID_PATTERN}"))
    entry = raw.get("entry")
    if not _ok_str(entry):
        errs.append(("/entry", "entry must be a node id"))
    elif entry not in nodes:
        errs.append((f"/entry", f"unknown node {entry!r}"))
    starts = [nid for nid, n in nodes.items() if isinstance(n, dict) and n.get("type") == "start"]
    if len(starts) != 1:
        errs.append(("/nodes", f"exactly one start node required, found {len(starts)}"))
    elif entry != starts[0]:
        errs.append(("/entry", "entry must reference the start node"))

    variables = raw.get("variables", {})
    if not isinstance(variables, dict):
        errs.append(("/variables", "variables must be an object"))
    else:
        for k in variables:
            if not _ok_str(k) or not _ID.fullmatch(k):
                errs.append((f"/variables/{_esc(k)}", f"variable key must match {ID_PATTERN}"))

    triggers = raw.get("triggers", [])
    if not isinstance(triggers, list):
        errs.append(("/triggers", "triggers must be an array"))
        triggers = []
    if len(triggers) > MAX_TRIGGERS:
        errs.append(("/triggers", f"at most {MAX_TRIGGERS} triggers"))
    seen: set[str] = set()
    for i, t in enumerate(triggers):
        _validate_trigger(errs, f"/triggers/{i}", t, seen)

    sources, known_links = frozenset(("comment", "dm")), link_buttons(nodes)
    for nid, node in nodes.items():
        path = f"/nodes/{_esc(nid)}"
        if not isinstance(node, dict):
            errs.append((path, "expected an object"))
            continue
        t = node.get("type")
        if not _ok_str(t) or t not in NODE_TYPES:
            errs.append((f"{path}/type", f"unknown node type {t!r}"))
            continue
        required, optional = _NODE_FIELDS[t]
        _exact_fields(errs, path, node, required, optional + ("ui", "type"))
        ui = node.get("ui")
        if "ui" in node:
            if not isinstance(ui, dict):
                errs.append((f"{path}/ui", "ui must be an object"))
            else:
                _exact_fields(errs, f"{path}/ui", ui, ("x", "y"))
                for axis in ("x", "y"):
                    if axis in ui:
                        _check_js_num(errs, f"{path}/ui/{axis}", ui[axis])
        if t == "message":
            info = _validate_blocks(errs, path, node)
            _validate_message_limits(errs, path, node, info)
            if "channel" in node and node["channel"] not in CHANNELS:
                errs.append((f"{path}/channel", f"channel must be one of {', '.join(CHANNELS)}"))
            if "delivery" in node and node["delivery"] not in ("auto", "comment_reply"):
                errs.append((f"{path}/delivery", "delivery must be 'auto' or 'comment_reply'"))
            if "when" in node:
                w = node["when"]
                if not isinstance(w, dict):
                    errs.append((f"{path}/when", "expected an object"))
                else:
                    _exact_fields(errs, f"{path}/when", w, ("source",))
                    src = w.get("source")
                    if not _ok_str(src) or src not in sources:
                        errs.append((f"{path}/when/source", "source must be 'comment' or 'dm'"))
        elif t == "condition":
            branches = node.get("branches")
            if not isinstance(branches, list):
                errs.append((f"{path}/branches", "branches must be an array"))
                branches = []
            for i, br in enumerate(branches):
                bp = f"{path}/branches/{i}"
                if not isinstance(br, dict):
                    errs.append((bp, "expected an object"))
                    continue
                _exact_fields(errs, bp, br, ("when", "next"))
                _validate_predicate(errs, f"{bp}/when", br.get("when"), known_links)
            if not _ok_str(node.get("else")):
                if node.get("else") is None:
                    _gap(errs, f"{path}/else", "else must be a node id")
                else:
                    errs.append((f"{path}/else", "else must be a node id"))
        elif t == "randomizer":
            variants = node.get("variants")
            if not isinstance(variants, list):
                errs.append((f"{path}/variants", "at least one variant required"))
                variants = []
            elif not variants:
                _gap(errs, f"{path}/variants", "at least one variant required")
            total = 0
            for i, v in enumerate(variants):
                vp = f"{path}/variants/{i}"
                if not isinstance(v, dict):
                    errs.append((vp, "expected an object"))
                    continue
                _exact_fields(errs, vp, v, ("weight", "next"))
                w = v.get("weight")
                if not _is_int(w) or w <= 0:
                    errs.append((f"{vp}/weight", "weight must be a positive integer"))
                else:
                    total += w
            if total > WEIGHT_TOTAL_MAX:
                errs.append((f"{path}/variants", f"total weight {total} exceeds {WEIGHT_TOTAL_MAX}"))
        elif t == "delay":
            seconds, until = node.get("seconds"), node.get("until")
            has_s, has_u = "seconds" in node, "until" in node
            if has_s == has_u:
                errs.append((path, "exactly one of seconds or until is required"))
            elif has_s and not _is_int(seconds):
                errs.append((f"{path}/seconds", f"integer 0-{DELAY_SECONDS_MAX} required"))
            elif has_s and not 0 <= seconds <= DELAY_SECONDS_MAX:
                _gap(errs, f"{path}/seconds", f"integer 0-{DELAY_SECONDS_MAX} required")
            if "seconds_max" in node:
                top = node["seconds_max"]
                if not has_s or not _is_int(top):
                    errs.append((f"{path}/seconds_max", "seconds_max must be an integer next to seconds"))
                elif _is_int(seconds) and not seconds <= top <= DELAY_SECONDS_MAX:
                    _gap(errs, f"{path}/seconds_max", f"integer from seconds to {DELAY_SECONDS_MAX} required")
            elif has_u and not _ok_str(until):
                errs.append((f"{path}/until", "RFC 3339 UTC timestamp required"))
            elif has_u and not _is_utc_time(until):
                _gap(errs, f"{path}/until", "RFC 3339 UTC timestamp required")
        elif t == "action":
            actions = node.get("actions")
            if _check_items(errs, f"{path}/actions", actions, ACTIONS_MAX, "actions"):
                for i, a in enumerate(actions):
                    _validate_action(errs, f"{path}/actions/{i}", a)
        elif t == "question":
            _validate_question(errs, path, node)
        elif t == "ai_answer":
            _validate_ai_answer(errs, path, node)
        elif t == "booking":
            _validate_booking(errs, path, node)

    # dangling references
    for nid, node in nodes.items():
        if not isinstance(node, dict):
            continue
        path = f"/nodes/{_esc(nid)}"
        t = node.get("type")
        lines: list[tuple[str, object]] = []             # (pointer, value)
        if t in ("start", "delay", "action", "question"):
            lines.append((f"{path}/next", node.get("next")))
            if t == "question" and "else" in node:
                lines.append((f"{path}/else", node["else"]))
        elif t == "message":
            if "next" in node:
                # next may be absent, but a present null is not a reference
                lines.append((f"{path}/next", node["next"]))
            lines.extend((f"{path}{ptr}/next", entry.get("next")) for ptr, entry in message_postbacks(node))
        elif t == "booking":
            lines.extend((f"{path}/{key}", node.get(key)) for key in ("booked", "none", "timeout")
                         if key == "booked" or key in node)
        elif t == "goto":
            lines.append((f"{path}/target", node.get("target")))
        elif t == "ai_answer":
            lines.extend((f"{path}/{key}", node[key]) for key in AI_EXITS if key in node)
        elif t == "condition":
            lines.append((f"{path}/else", node.get("else")))
            lines.extend((f"{path}/branches/{i}/next", br.get("next"))
                         for i, br in enumerate(_entries(node, "branches")) if isinstance(br, dict))
        elif t == "randomizer":
            lines.extend((f"{path}/variants/{i}/next", v.get("next"))
                         for i, v in enumerate(_entries(node, "variants")) if isinstance(v, dict))
        for pointer, target in lines:
            _check_line(errs, pointer, target, nodes)

    # a public fallback queued right after a message with a postback button must terminate
    for nid, node in nodes.items():
        if not isinstance(node, dict) or node.get("type") != "message":
            continue
        nxt = node.get("next")
        if not message_postbacks(node) or not isinstance(nxt, str):
            continue
        fb = nodes.get(nxt)
        if not isinstance(fb, dict) or fb.get("type") != "message" \
                or fb.get("delivery") != "comment_reply":
            continue
        if "next" in fb and fb.get("next") != "end":
            _gap(errs, f"/nodes/{_esc(nxt)}/next", "a public reply after a postback button must end the graph")

    if errs.broken or (errs and not draft):
        raise ValidationError(errs)
    _validate_edges_and_cycles(errs, spec := _normalized(raw))
    _validate_first_reply(errs, spec)
    if errs.broken or (errs and not draft):
        raise ValidationError(errs)
    return spec, errs.gaps


def fill_link_matches(doc: dict) -> dict:
    """A link trigger without a match gets an empty one, in place: an older release reads `match` of a stored draft as
    an object."""
    for trigger in _entries(doc, "triggers"):
        if isinstance(trigger, dict) and trigger.get("type") == "ref_link" and trigger.get("match") is None:
            trigger["match"] = {}
    return doc


def _normalized(raw: dict) -> dict:
    """Fill defaults the runtime relies on: triggers/variables always present."""
    out = deepcopy(raw)
    out.setdefault("triggers", [])
    out.setdefault("variables", {})
    for node in out["nodes"].values():
        for action in node.get("actions", ()):
            if action["type"] == "start_flow":
                action.setdefault("flow_id", "")    # readers of a draft take the key for granted
    return fill_link_matches(out)


def _reject_constant(name: str):
    raise ValidationError([("", f"{name} is not allowed in a flow document")])


_MAX_DEPTH = 100            # JSON decoder nesting limit; a flow document never needs more


def _has_lone_surrogate(s: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in s)


def _scan_json_values(raw: object, path: str, errs: list, depth: int = 0) -> None:
    """Reject anything a JSON document cannot contain: NaN/Infinity already came through
    parse_constant, so here it is lone surrogates (in values and object keys),
    non-JSON Python values (set, tuple...) and nesting deeper than the decoder itself
    survives. Also enforces the numeric rules in the same pass: finite floats and
    integers within the exact JS number range."""
    if depth > _MAX_DEPTH:
        errs.append((path or "", f"nesting deeper than {_MAX_DEPTH} levels"))
        return
    if raw is None or isinstance(raw, bool):
        return
    if isinstance(raw, int):
        if not _is_finite_js(raw):
            errs.append((path or "", "integer exceeds the finite JS number range"))
        return
    if isinstance(raw, float):
        if not math.isfinite(raw):
            errs.append((path or "", "non-finite number"))
        return
    if isinstance(raw, str):
        if _has_lone_surrogate(raw):
            errs.append((path or "", "lone surrogate code point"))
        return
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not isinstance(k, str):
                errs.append((path or "", "object keys must be strings"))
                continue
            if _has_lone_surrogate(k):
                # a key with a lone surrogate cannot be encoded back into JSON/SQLite;
                # the key itself is not safe to embed in the pointer
                errs.append((path or "", "object key contains a lone surrogate code point"))
                continue
            _scan_json_values(v, f"{path}/{_esc(k)}", errs, depth + 1)
        return
    if isinstance(raw, list):
        for i, v in enumerate(raw):
            _scan_json_values(v, f"{path}/{i}", errs, depth + 1)
        return
    errs.append((path or "", f"value of type {type(raw).__name__} is not JSON"))


def _scan_doc(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError([("", "a flow document must be a JSON object")])
    errs: list[tuple[str, str]] = []
    _scan_json_values(raw, "", errs)
    if errs:
        raise ValidationError(errs)
    return raw


def parse_spec(raw: object) -> dict:
    """Validate an already-decoded FlowSpec document; raises ValidationError with JSON Pointer paths."""
    return _validate_doc(_scan_doc(raw))[0]


def parse_draft(raw: object) -> tuple[dict, list[dict]]:
    """Accept a document that is still being written; return it with its issues: [{path, message, blocking}].

    The structure is as strict as in `parse_spec`: a broken document raises ValidationError. A blocking issue is exactly
    what `parse_spec` refuses. The result is for storing and showing only: nothing may publish or run it before
    `parse_spec` has accepted it."""
    spec, gaps = _validate_doc(_scan_doc(raw), draft=True)
    issues = [{"path": path, "message": message, "blocking": True} for path, message in gaps]
    if not spec["triggers"]:
        # Allowed: another flow or the API can still start it.
        issues.append({"path": "/triggers", "message": "nothing starts this flow", "blocking": False})
    return spec, issues


class _NoDupDict(dict):
    def __init__(self, pairs: list[tuple[str, object]]):
        seen: set[str] = set()
        for k, _ in pairs:
            if k in seen:
                raise ValidationError([("", f"duplicate JSON name {k!r}")])
            seen.add(k)
        super().__init__(pairs)


def load_spec(text: str) -> dict:
    """Decode and validate a FlowSpec document; duplicate JSON names are rejected."""
    try:
        raw = json.loads(text, object_pairs_hook=_NoDupDict, parse_constant=_reject_constant)
    except ValidationError:
        raise
    except json.JSONDecodeError as e:
        raise ValidationError([("", f"invalid JSON: {e.msg} at line {e.lineno}")]) from None
    except RecursionError:
        raise ValidationError([("", "document is nested too deeply")]) from None
    except ValueError:
        raise ValidationError([("", "invalid JSON document")]) from None
    return parse_spec(raw)


def dump_spec(spec: dict) -> str:
    """Serialize a spec to UTF-8 JSON text; round-trips canvas metadata and every field."""
    return json.dumps(spec, ensure_ascii=False, indent=2) + "\n"


def _pb(id_: str, title: str, next_: str) -> dict:
    return {"id": id_, "type": "postback", "title": title, "next": next_}


def _urlb(id_: str, title: str, url: str) -> dict:
    return {"id": id_, "type": "url", "title": title, "url": url}


def compile_word(word: WordSpec, *, follow_gate: bool = False) -> dict:
    """Build a FlowSpec document for a legacy code word, per docs/flow-schema.md (Legacy WordSpec).

    - comment + DM keyword triggers (whole-word match on every alias, normalized with
      wrong-layout twins; comment trigger also carries the word's media ids);
    - weighting across the 20 greetings via a randomizer;
    - one private reply with a single postback button, then an immediate public reply under the comment;
    - the pause after the button press (5/10/15 s spread by greeting variant), the follow check
      when asked for, the "check again" loop and the material with its URL buttons.

    A legacy text that no longer fits the FlowSpec limits raises ValidationError instead of
    being silently trimmed.
    """
    alias_list = sorted(expand_aliases(list(word.aliases))) or [word.aliases[0]]
    triggers = [
        {"id": "comment", "type": "comment_keyword",
         "match": {"whole_word": alias_list, "first_comment_per_user_per_post": True,
                   **({"media_ids": list(word.media_ids)} if word.media_ids else {})}},
        {"id": "dm", "type": "dm_keyword",
         "match": {"whole_word": alias_list, "cooldown_s": DM_COOLDOWN_S}},
    ]
    nodes: dict = {"start": {"type": "start", "next": "pick", "ui": {"x": 0, "y": 0}},
                   "end": {"type": "end", "ui": {"x": 1040, "y": 0}}}
    # 1) greeting: pick a variant, send it with exactly one postback button
    nodes["pick"] = {"type": "randomizer",
                     "variants": [{"weight": 1, "next": f"greet_{i}"} for i in range(len(word.greetings))],
                     "ui": {"x": 260, "y": 0}}
    for i, text in enumerate(word.greetings):
        nodes[f"greet_{i}"] = {"type": "message", "blocks": [
            {"type": "text", "text": text.replace(NAME, "{{contact.username}}")},
            {"type": "buttons", "buttons": [_pb("get", word.greeting_button, f"press_{i}")]}],
            "next": "reply_comment", "ui": {"x": 520, "y": 0}}
    # 2) public reply under the comment (the DM fallback), only for the comment source
    nodes["reply_comment"] = {"type": "message", "delivery": "comment_reply",
                               "when": {"source": "comment"},
                               "blocks": [{"type": "text", "text": word.comment_replies[0]}],
                               "next": "end", "ui": {"x": 780, "y": -120}}
    # 3) the press path: the pause, then either the material directly or the follow check
    if follow_gate:
        for i in range(len(word.greetings)):
            nodes[f"press_{i}"] = {"type": "delay", "seconds": press_delay_s(i), "next": "check",
                                   "ui": {"x": 780, "y": 120}}
        nodes["check"] = {"type": "condition", "branches": [
            {"when": {"field": "field.is_follower", "op": "is_true"}, "next": "material"}],
            "else": "not_subscribed", "ui": {"x": 1040, "y": 120}}
        nodes["not_subscribed"] = {"type": "message", "blocks": [
            {"type": "text", "text": word.not_subscribed},
            {"type": "buttons", "buttons": [_pb("recheck", word.recheck_button, "recheck_press")]}],
            "ui": {"x": 1300, "y": 240}}
        nodes["recheck_press"] = {"type": "delay", "seconds": RECHECK_DELAY_S, "next": "check",
                                   "ui": {"x": 1040, "y": 360}}
    else:
        for i in range(len(word.greetings)):
            nodes[f"press_{i}"] = {"type": "delay", "seconds": press_delay_s(i), "next": "material",
                                   "ui": {"x": 780, "y": 120}}
    nodes["material"] = {"type": "message", "blocks": [
        {"type": "text", "text": word.material},
        {"type": "buttons", "buttons": [_urlb(f"open{i}", b.title, b.url)
                                        for i, b in enumerate(word.material_buttons)]}],
        "next": "end", "ui": {"x": 1300, "y": 120}}
    spec = {"schema": SCHEMA, "id": word.key, "name": word.key, "entry": "start",
            "triggers": triggers, "nodes": nodes}
    return parse_spec(spec)
