"""Conversation starters and the menu in the chat: what the owner wants, and bringing Meta in line with it.

The wanted items live in the database. The worker sends them to Meta after every save and after every new login,
retries what may still succeed, and reports the rest with a stable code. Saving never depends on Meta.

An item's payload is ``dmtrigger3:<id>``: opaque, and meaningful only while the item exists here. Meta updates open chats
late, so taps on removed items keep arriving; the engine treats them as typed text.
"""
from __future__ import annotations

import logging
import secrets as pysecrets
from typing import Any

from .entrypoints import ITEM_PREFIX, item_id
from .flow_spec import _check_url, _exact_fields
from .meta import POLICY_BLOCK, Result
from .store import Store

log = logging.getLogger("dmtrigger.profile")

STARTERS_MAX = 4                    # Meta's limit
MENU_MAX = 5                        # Meta recommends no more than five and documents no hard limit
QUESTION_MAX = 80                   # Meta documents no limit for Instagram; these keep the lines readable on a phone
MENU_TITLE_MAX = 30
STATE_KEY = "messaging_profile"
PARTS = {"starter": "ice_breakers", "menu": "persistent_menu"}

RETRY_FIRST_S, RETRY_MAX_S, ATTEMPTS_MAX = 60, 6 * 3600, 12
# Meta allows 10 calls to this endpoint in 10 minutes and one attempt takes up to two.
CALLS_WINDOW_S, CALLS_MAX = 600, 8

ERRORS = {
    "not_connected": "No Instagram account is connected. The items are sent as soon as one is.",
    "token_rejected": "Meta rejected the access token. Connect the account again.",
    "rate_limited": "Meta limits how often this can be changed. It is retried automatically.",
    "meta_unavailable": "Meta did not confirm the change. It is retried automatically.",
    "missing_permission": "The access token has no permission to manage messages. Connect the account again.",
    "rejected_by_meta": "Meta refused these items. Change them and save again.",
}


class ProfileError(ValueError):
    def __init__(self, details: list[tuple[str, str]]):
        self.details = [{"path": path, "message": message} for path, message in details]
        super().__init__("The starters or the menu are not valid")


# ------------------------------------------------------------------------------------------------ wanted items
def _items(c: Any) -> list[Any]:
    return c.execute("SELECT i.id, i.kind, i.title, i.flow_id, i.url, d.id IS NOT NULL AS found, d.active_version "
                     "FROM messaging_profile_items i LEFT JOIN flow_defs d ON d.id=i.flow_id AND d.deleted_at IS NULL "
                     "ORDER BY i.kind, i.position").fetchall()


def find_item(c: Any, payload: str) -> Any | None:
    """The item behind a tapped payload; None for anything that is not in the database."""
    key = item_id(payload)
    return key and c.execute("SELECT kind, title, flow_id FROM messaging_profile_items WHERE id=?", (key,)).fetchone()


def _check_title(errs: list, path: str, title: object, limit: int) -> None:
    if not isinstance(title, str) or not title.strip() or not title.isprintable():
        errs.append((path, "a nonblank line of text required"))
    elif len(title) > limit:
        errs.append((path, f"at most {limit} characters"))
    elif "{{" in title:
        errs.append((path, "templates are not possible here: everyone sees the same text"))


def _parse(body: object, known: dict[str, str], flows: set[str]) -> list[tuple]:
    """Rows (id, kind, position, title, flow_id, url) of a valid document; ``known`` maps ids to kinds."""
    errs: list[tuple[str, str]] = []
    if not isinstance(body, dict):
        raise ProfileError([("", "expected an object")])
    _exact_fields(errs, "", body, ("starters", "menu"))
    rows, used = [], set()
    for kind, name, limit in (("starter", "starters", STARTERS_MAX), ("menu", "menu", MENU_MAX)):
        items = body.get(name, [])
        if not isinstance(items, list) or len(items) > limit:
            errs.append((f"/{name}", f"array of at most {limit} items required"))
            continue
        for position, item in enumerate(items):
            path = f"/{name}/{position}"
            if not isinstance(item, dict):
                errs.append((path, "expected an object"))
                continue
            title_key, target, required = "question", "flow_id", ("question", "flow_id")
            if kind == "menu":
                if item.get("type") not in ("flow", "url"):
                    errs.append((f"{path}/type", "type must be 'flow' or 'url'"))
                    continue
                title_key, target = "title", "flow_id" if item["type"] == "flow" else "url"
                required = ("type", "title", target)
            _exact_fields(errs, path, item, required, ("id",))
            if title_key in item:
                _check_title(errs, f"{path}/{title_key}", item[title_key],
                             QUESTION_MAX if kind == "starter" else MENU_TITLE_MAX)
            if target == "url" and "url" in item:
                _check_url(errs, f"{path}/url", item["url"])
            elif target in item and (not isinstance(item[target], str) or item[target] not in flows):
                errs.append((f"{path}/flow_id", "there is no such flow"))
            key = item.get("id")
            if key is None:
                key = pysecrets.token_hex(16)
            elif not isinstance(key, str) or known.get(key) != kind or key in used:
                errs.append((f"{path}/id", "unknown or repeated id; leave it out for a new item"))
                continue
            used.add(key)
            rows.append((key, kind, position, item.get(title_key), item.get("flow_id"), item.get("url")))
    if errs:
        raise ProfileError(errs)
    return rows


def save(db: Store, body: object) -> None:
    """Replace every item. Whatever was planned or failed before is forgotten and Meta is asked again."""
    with db.tx() as c:
        known = {row["id"]: row["kind"] for row in c.execute("SELECT id, kind FROM messaging_profile_items")}
        flows = {row["id"] for row in c.execute("SELECT id FROM flow_defs WHERE deleted_at IS NULL")}
        rows = _parse(body, known, flows)
        c.execute("DELETE FROM messaging_profile_items")
        c.executemany("INSERT INTO messaging_profile_items (id, kind, position, title, flow_id, url) "
                      "VALUES (?, ?, ?, ?, ?, ?)", rows)
        state = db.get_state(STATE_KEY) or {"applied_at": None, "target": None, "sent": {}, "calls": []}
        Store.set_state(c, STATE_KEY, {**state, **_fresh(state["sent"]), "revision": pysecrets.token_hex(8)})


def _fresh(sent: dict) -> dict:
    """A new round of attempts. ``sent`` keeps the parts that may exist at Meta because of us, now as unconfirmed."""
    return {"status": "pending", "error": None, "meta_code": None, "attempts": 0, "next_attempt_at": None,
            "sent": dict.fromkeys(sent, False)}


def view(db: Store) -> dict:
    with db.tx() as c:
        rows = _items(c)
        state = db.get_state(STATE_KEY) or {"status": "not_set"}
    starters, menu = [], []
    for row in rows:
        flow = {} if row["flow_id"] is None else {"flow_id": row["flow_id"], "flow_status": (
            "missing" if not row["found"] else "stopped" if row["active_version"] is None else "active")}
        if row["kind"] == "starter":
            starters.append({"id": row["id"], "question": row["title"], **flow})
        else:
            menu.append({"id": row["id"], "type": "flow" if flow else "url", "title": row["title"],
                         **(flow or {"url": row["url"]})})
    error, target = state.get("error"), state.get("target")
    return {"starters": starters, "menu": menu, "sync": {
        "status": state["status"],
        "error": {"code": error, "message": ERRORS[error]} if error else None,
        "meta_code": state.get("meta_code"),
        "attempts": state.get("attempts", 0),
        "applied_at": state.get("applied_at"),
        "next_attempt_at": state.get("next_attempt_at"),
        "dry_run": bool(target and target[2]),
    }}


# ------------------------------------------------------------------------------------------------ Meta
def _part(kind: str, rows: list) -> list[dict]:
    """The value of `ice_breakers` or `persistent_menu`; empty when there is nothing to show."""
    actions = []
    for row in rows:
        if row["kind"] != kind:
            continue
        if kind == "starter":
            actions.append({"question": row["title"], "payload": ITEM_PREFIX + row["id"]})
        elif row["url"] is not None:
            actions.append({"type": "web_url", "title": row["title"], "url": row["url"]})
        else:
            actions.append({"type": "postback", "title": row["title"], "payload": ITEM_PREFIX + row["id"]})
    return [{"locale": "default", "call_to_actions": actions}] if actions else []


def _failure(result: Result) -> tuple[str, bool]:
    """Stable code of a refusal and whether trying again can help."""
    if result.outcome == "token":
        return "token_rejected", True
    if result.outcome == "rate_limit" or result.code == POLICY_BLOCK:
        return "rate_limited", True
    if result.outcome in ("retry", "unconfirmed"):
        return "meta_unavailable", True
    if result.code in (3, 10) or 200 <= (result.code or 0) <= 299:
        return "missing_permission", False
    return "rejected_by_meta", False


def _next(engine: Any, state: dict, connected_at: float | None, now: float) -> tuple[dict, bool]:
    """The state as of now and whether an attempt is due."""
    graph, db = engine.graph, engine.db
    if not getattr(graph, "has_profile", True) or not graph.ready:
        if state["error"] == "not_connected":
            return state, False
        return {**state, **_fresh(state["sent"]), "error": "not_connected"}, False
    target = [graph.ig, connected_at, engine.acc.dry_run]
    if state["target"] != target:
        old = state["target"] or target
        same_account = (old[0], old[2]) == (target[0], target[2])
        state = {**state, **_fresh(state["sent"] if same_account else {}), "target": target}
    if state["status"] != "pending" or (state["next_attempt_at"] or 0) > now:
        return state, False
    if db.get_state("token_blocked"):
        return {**state, "error": "token_rejected"}, False
    if float(db.get_state("pause_all_until", 0) or 0) > now:
        return {**state, "error": "rate_limited"}, False
    calls = [at for at in state["calls"] if now - at < CALLS_WINDOW_S]
    if len(calls) + len(PARTS) > CALLS_MAX:
        return {**state, "calls": calls, "next_attempt_at": calls[0] + CALLS_WINDOW_S}, False
    return {**state, "calls": calls}, True


def sync(engine: Any, *, connected_at: float | None = None) -> bool:
    """Worker: one attempt to bring Meta in line, when one is due. True when Meta was called.

    A new login or another account starts a new round by itself. Without a single save this never calls Meta, and an
    empty list removes only what this service has set, so items made in another tool are not lost.
    """
    db, now = engine.db, engine.clock()
    state = db.get_state(STATE_KEY)
    if state is None or _next(engine, state, connected_at, now) == (state, False):
        return False
    with db.tx() as c:
        state, due = _next(engine, db.get_state(STATE_KEY), connected_at, now)
        if due:
            rows = _items(c)
            wanted = {part: _part(kind, rows) for kind, part in PARTS.items()}
            todo = [part for part, value in wanted.items() if (value and not state["sent"].get(part))
                    or (not value and part in state["sent"])]
            # Written down before the calls: after a crash the parts still count as possibly set, and time passes
            # before the next attempt. Both calls replace the whole list, so repeating them is harmless.
            state["sent"] = {**state["sent"], **{part: False for part in todo}}
            state["calls"] = state["calls"] + [now] * len(todo)
            state["attempts"] += 1
            state["next_attempt_at"] = now + min(RETRY_FIRST_S * 2 ** (state["attempts"] - 1), RETRY_MAX_S)
        Store.set_state(c, STATE_KEY, state)
    if not due:
        return False
    failures = []
    for part in todo:
        graph = engine.graph
        result = graph.set_messenger_profile(part, wanted[part]) if wanted[part] else graph.delete_messenger_profile(part)
        engine.note_limits(result)
        if result.ok:
            if wanted[part]:
                state["sent"][part] = True
            else:
                del state["sent"][part]
            continue
        code, transient = _failure(result)
        log.warning("Meta did not accept %s: %s (code %s/%s)", part, code, result.code, result.subcode)
        failures.append((not transient, code, result.code))
        if transient:
            break                                   # the next call would meet the same obstacle
    _finish(db, state, failures, engine.clock())
    return True


def _finish(db: Store, state: dict, failures: list[tuple[bool, str, int | None]], now: float) -> None:
    if failures:
        permanent, error, meta_code = min(failures, key=lambda failure: failure[0])
        failed = permanent or state["attempts"] >= ATTEMPTS_MAX
        outcome = {"status": "failed" if failed else "pending", "error": error, "meta_code": meta_code}
        if failed:
            outcome["next_attempt_at"] = None
    else:
        outcome = {"status": "applied", "error": None, "meta_code": None, "next_attempt_at": None, "applied_at": now}
    with db.tx() as c:
        current = db.get_state(STATE_KEY)
        if current["revision"] == state["revision"]:
            Store.set_state(c, STATE_KEY, {**state, **outcome})
        else:                                       # saved again meanwhile: that round is still to be sent
            Store.set_state(c, STATE_KEY, {**current, "target": state["target"], "calls": state["calls"],
                                           "sent": dict.fromkeys(state["sent"], False)})
