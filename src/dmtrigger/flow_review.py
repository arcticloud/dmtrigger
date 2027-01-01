"""What a person looks at before publishing a draft: the difference to the live version and the findings about it.

`clean` is what the key may see of a document (api_flows.py). It is applied to the draft and to the live version first,
and everything of an answer is made from those copies.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlsplit

from . import flow_check, hours, links, next_media, payments
from .contacts import is_stop
from .flow import home_hit, known_home, live_aliases, media_ok
from .flow_defs import FlowError, _agent_mark, _check_id, _decode, _issues, _revision, _targets, same_content
from .flow_spec import parse_draft, parse_spec
from .matching import find, normalize
from .store import Store
from .triggers import _normalize as _as_compared
from .words import _links

Clean = Callable[[dict], dict]
_WORD_LISTS = ("whole_word", "contains", "equals", "starts_with")
# Triggers whose event makes the engine ask the registry first: on_comment (not for a live comment) and on_direct.
_ASKED_AFTER_REGISTRY = ("comment_keyword", "dm_keyword", "welcome", "default_reply", "story_reply", "story_mention")
_HIDDEN_ISSUE = "the flow is not finished in a part that this key does not see"
_TAKEN = {"en": 'The word "{word}" is already answered by the code word {by}, which answers instead of this flow.',
          "ru": "На слово «{word}» уже отвечает кодовое слово {by}, и оно ответит вместо этого сценария."}


def _row(c: sqlite3.Connection, flow_id: str) -> sqlite3.Row:
    row = c.execute("SELECT draft, active_version, agent_name, agent_at FROM flow_defs "
                    "WHERE id = ? AND deleted_at IS NULL", (flow_id,)).fetchone()
    if row is None:
        raise FlowError("not_found", "flow not found")
    return row


def shown_issues(c: sqlite3.Connection, copy: dict, issues: list[dict]) -> list[dict]:
    """The issues of a draft as a key that sees only `copy` may read them: a message can quote what the copy hides.
    What the copy lacks by itself, like a removed value, is no issue of the flow, so only those of the draft stay."""
    return [issue for issue in _issues(copy, _targets(c)) if issue in issues]


def _part(value: Any, key: str, kind: type) -> Any:
    """`value[key]` when it is of this kind, else an empty one: a draft of an older release may hold anything."""
    found = value.get(key) if isinstance(value, dict) else None
    return found if isinstance(found, kind) else kind()


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True)            # unlike ==, it tells true from 1


def _drawn(node: Any) -> str:
    """A step without its place on the canvas."""
    return _canon({key: item for key, item in node.items() if key != "ui"} if isinstance(node, dict) else node)


def _without_places(doc: dict) -> dict:
    nodes = doc.get("nodes")
    if not isinstance(nodes, dict):
        return doc
    return {**doc, "nodes": {name: {key: item for key, item in node.items() if key != "ui"} if isinstance(node, dict)
                             else node for name, node in nodes.items()}}


def _same_flow(a: dict, b: dict) -> bool:
    """Equal but for the places of the steps on the canvas."""
    return same_content(_without_places(a), _without_places(b))


def _steps(before: dict, after: dict) -> list[dict]:
    out = []
    for node_id in sorted(before.keys() | after.keys()):
        if node_id not in before:
            change = "added"
        elif node_id not in after:
            change = "removed"
        elif _drawn(before[node_id]) != _drawn(after[node_id]):
            change = "changed"
        else:
            continue
        out.append({"id": node_id, "change": change, "before": before.get(node_id), "after": after.get(node_id)})
    return out


def _words(triggers: list, compared: Callable[[str], str]) -> set[str]:
    """The words of the triggers, each as `compared` writes it."""
    found = set()
    for trigger in triggers:
        for key in _WORD_LISTS:
            values = _part(_part(trigger, "match", dict), key, list)
            found |= {compared(word) for word in values if isinstance(word, str)}
    return {word for word in found if word.strip()}


def _addresses(value: Any) -> Iterator[str]:
    """An address field as it is written; in prose the punctuation around an address is not part of it."""
    if isinstance(value, str):
        yield from _links(value)
    elif isinstance(value, list):
        for item in value:
            yield from _addresses(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in ("url", "image_url") and isinstance(item, str):
                if item:
                    yield item
            else:
                yield from _addresses(item)


def _request_hosts(doc: dict) -> Iterator[str]:
    """Where the requests of the action steps go. A variable or a body may hold what only looks like a request."""
    for node in _part(doc, "nodes", dict).values():
        if not isinstance(node, dict) or node.get("type") != "action":
            continue
        for action in _part(node, "actions", list):
            if not isinstance(action, dict) or action.get("type") != "http_request":
                continue
            url = action.get("url")
            try:
                host = urlsplit(url).netloc.rpartition("@")[2] if isinstance(url, str) else ""
            except ValueError:
                host = ""
            if host:
                yield host


def _answering(query: Callable[..., list], text: str, aliases: dict[str, int], posts: set) -> set[int]:
    """The code words that answer this comment under one of `posts`, none of them meaning any post. None in `posts`
    stands for a post that is not out yet."""
    exact = find(text, aliases)
    if not posts:
        return {exact[0]} if exact else set()
    found = set()
    for post in posts:
        hit = exact
        if not hit:
            home = known_home(query, post)[1]       # a caption that was never read is not asked for here
            hit = home_hit(text, aliases, home) if home else None
        if hit and media_ok(query, hit[0], post):
            found.add(hit[0])
    return found


def _taken(c: sqlite3.Connection, flow_id: str, triggers: list) -> list[dict]:
    """Trigger words that a live code word answers instead, decided by what the engine decides with: it asks the
    registry first. A comment is answered only under the posts of the word, a direct message wherever it comes from
    unless it is a command to stop."""
    def query(sql: str, args: tuple = ()) -> list:
        return c.execute(sql, args).fetchall()

    aliases = live_aliases(query)
    keys = {row["id"]: row["key"] for row in query("SELECT id, key FROM words")}
    found = set()
    for trigger in triggers:
        kind = trigger.get("type") if isinstance(trigger, dict) else None
        if kind not in _ASKED_AFTER_REGISTRY:
            continue
        match = _part(trigger, "match", dict)
        posts: set = set()
        if kind == "comment_keyword" and match.get("next_media"):
            posts = {next_media.bound(c, flow_id, _part(trigger, "id", str), math.inf)}
        elif kind == "comment_keyword":
            posts = {media_id for media_id in _part(match, "media_ids", list) if isinstance(media_id, str)}
        for text in _words([trigger], str):         # as a person would type it
            if kind == "comment_keyword":
                hits = _answering(query, text, aliases, posts)
            else:
                hit = None if is_stop(text) else find(text, aliases)
                hits = {hit[0]} if hit else set()
            found |= {(normalize(text), keys[word_id]) for word_id in hits}
    return [{"word": word, "by": by} for word, by in sorted(found)]


def _bound_posts(c: sqlite3.Connection, flow_ids: list[str]) -> dict[tuple[str, str], str]:
    """The post of each `next_media` trigger that has got one, by flow and trigger."""
    return {(flow_id, state["trigger_id"]): state["media_id"]
            for flow_id in flow_ids for state in next_media.states(c, flow_id) if state["media_id"]}


def review(db: Store, flow_id: str, clean: Clean) -> dict:
    flow_id = _check_id(flow_id)
    with db.tx() as c:
        row = _row(c, flow_id)
        stored = c.execute("SELECT spec FROM flow_versions WHERE flow_id = ? AND version = ?",
                           (flow_id, row[1])).fetchone()
        draft, live = _decode(row[0]), None if stored is None else _decode(stored[0])
        after, before = clean(draft), None if live is None else clean(live)
        taken = _taken(c, flow_id, _part(after, "triggers", list))

    same = live is not None and same_content(draft, live)
    triggers = {"before": _part(before, "triggers", list), "after": _part(after, "triggers", list)}
    steps = _steps(_part(before, "nodes", dict), _part(after, "nodes", dict))
    words = {side: _words(found, _as_compared) for side, found in triggers.items()}       # not as the registry does
    urls = {side: set(_addresses(doc)) for side, doc in (("before", before), ("after", after))}
    settings = {side: None if doc is None else {key: item for key, item in doc.items()
                                                if key not in ("id", "triggers", "nodes")}
                for side, doc in (("before", before), ("after", after))}
    return {
        "revision": _revision(row[0]),
        "agent": _agent_mark(row[2], row[3]),
        "live_version": None if live is None else row[1],
        "same": same,
        "hidden_changes": live is not None and not _same_flow(draft, live) and _same_flow(before, after),
        "triggers": triggers,
        "steps": steps,
        "settings": settings,
        "summary": {
            "words_added": sorted(words["after"] - words["before"]),
            "words_removed": sorted(words["before"] - words["after"]),
            "links_added": sorted(urls["after"] - urls["before"]),
            "links_removed": sorted(urls["before"] - urls["after"]),
            "request_hosts": sorted(set(_request_hosts(after))),
            "actions": sorted({action["type"] for step in steps for action in _part(step["after"], "actions", list)
                               if isinstance(action, dict) and isinstance(action.get("type"), str)}),
        },
        "taken_words": taken,
    }


def _readable(draft: Any) -> dict | None:
    """A stored draft in the shape the check reads; None for a broken one of an older release."""
    try:
        return parse_draft(draft)[0]
    except ValueError:
        return None


def check(db: Store, flow_id: str, clean: Clean, *, lang: str, ready: set[str] | None,
          revision: str | None = None) -> list[dict]:
    """What `flow_check.check` finds with what this account has set up. `ready` names the payment services that have a
    secret, None counts all of them. `revision` names the draft that is asked about: another one is refused."""
    flow_id = _check_id(flow_id)
    with db.tx() as c:
        stored_draft = _row(c, flow_id)[0]
        if revision is not None and _revision(stored_draft) != revision:
            raise FlowError("conflict", "the draft was changed since this revision")
        draft = _decode(stored_draft)
        blocking = [issue for issue in _issues(draft, _targets(c)) if issue["blocking"]]
        if blocking:
            shown = shown_issues(c, clean(draft), blocking) or [{"path": "", "message": _HIDDEN_ISSUE}]
            return [{"level": "error", "rule": "unfinished", "text": f"{issue['path']}: {issue['message']}"}
                    for issue in shown]
        stored = [row[0] for row in c.execute("SELECT draft FROM flow_defs WHERE deleted_at IS NULL ORDER BY id")]
        running = c.execute("SELECT d.id, v.spec FROM flow_defs d JOIN flow_versions v ON v.flow_id = d.id "
                            "AND v.version = d.active_version WHERE d.deleted_at IS NULL ORDER BY d.id").fetchall()
        bound = _bound_posts(c, sorted({flow_id, *(row[0] for row in running)}))
        products = [] if ready is None else payments.list_products(db)        # the same connection, so this snapshot
        hours_set = db.get_state(hours.STATE_KEY) is not None
        links_counted = db.get_state(links.STATE_KEY) is not None
        taken = _taken(c, flow_id, draft.get("triggers", []))
    # Only reading holds the database: the engine waits for it to answer people.
    others = [clean(other) for raw in stored if (other := _readable(_decode(raw)))]
    live = [clean(other) for row in running if (other := _readable(_decode(row[1])))]
    found = flow_check.check(parse_spec(draft), others, live=live, bound=bound, lang=lang, hours_set=hours_set,
                             links_counted=links_counted,
                             unpaid=[item["id"] for item in products if item["provider"] not in ready])
    found += [{"level": "warn", "rule": "taken_word", "text": _TAKEN[lang].format(**item)} for item in taken]
    order = {"error": 0, "warn": 1, "tip": 2}
    return sorted(found, key=lambda item: order[item["level"]])
