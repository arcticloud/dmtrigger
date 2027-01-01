"""The registry of code words: what the admin socket and the panel do with it.

The tables words, aliases and word_media are what the engine answers with. A draft in word_drafts changes nothing
until it is published over the very word it started from (`base`). Every check that a write depends on runs in the
transaction of that write.
"""
from __future__ import annotations

import json
import re
import sqlite3

from .flow_defs import _revision as revision
from .matching import expand_aliases, normalize
from .store import Store
from .texts import _KEY, KEYS, SpecError, WordSpec, parse_spec

_ADDRESS = re.compile(r"https?://[^\s<>\"'\u00ab\u00bb]+", re.I)


def _draft_revision(draft: sqlite3.Row) -> str:
    """Names the text and what it was written from: the same text over another published word is another draft."""
    return revision(json.dumps([draft["base"], draft["spec"]], ensure_ascii=False))


class WordError(Exception):
    """A refusal with a stable code for the API; the admin socket shows the message alone."""

    def __init__(self, code: str, message: str, details: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = list(details or [])


def problems(c: sqlite3.Connection, spec: WordSpec, own_id: int | None) -> list[str]:
    """What the other words of the account forbid. word.add reports the first one."""
    out = []
    for a in sorted(expand_aliases(list(spec.aliases))):
        row = c.execute("SELECT w.key FROM aliases a JOIN words w ON w.id=a.word_id WHERE a.alias=? AND a.word_id IS NOT ?",
                        (a, own_id)).fetchone()
        if row:
            out.append(f"alias {a!r} already belongs to word {row['key']!r}")
    mine = {normalize(t) for t in spec.all_texts()}
    if spec.profile != "relaxed":
        for row in c.execute("SELECT key, spec FROM words WHERE id IS NOT ?", (own_id,)).fetchall():
            other = json.loads(row["spec"])
            theirs = {normalize(t) for t in [*other["greetings"], other["not_subscribed"], other["material"],
                                             *other["comment_replies"]]}
            dup = mine & theirs
            if dup:
                out.append(f"text repeats word {row['key']!r}: {sorted(dup)[0][:60]!r} (anti-spam rule)")
    return out


def _store(c: sqlite3.Connection, spec: WordSpec, own_id: int | None, now: float) -> int:
    """Write a checked word over `own_id`, which keeps being on or off, or as a new one, which is on."""
    aliases = sorted(expand_aliases(list(spec.aliases)))
    body = json.dumps(spec.to_json(), ensure_ascii=False)
    if own_id:
        c.execute("UPDATE words SET key=?, spec=?, updated_at=? WHERE id=?", (spec.key, body, now, own_id))
        c.execute("DELETE FROM aliases WHERE word_id=?", (own_id,))
        c.execute("DELETE FROM word_media WHERE word_id=?", (own_id,))
        wid = own_id
    else:
        wid = c.execute("INSERT INTO words (key, spec, active, created_at, updated_at) VALUES (?, ?, 1, ?, ?)",
                        (spec.key, body, now, now)).lastrowid
    c.executemany("INSERT INTO aliases (alias, word_id) VALUES (?, ?)", [(a, wid) for a in aliases])
    c.executemany("INSERT INTO word_media (word_id, media_id) VALUES (?, ?)", [(wid, m) for m in spec.media_ids])
    return wid


def _stored_key(c: sqlite3.Connection, key: str) -> str:
    """The key of the word an address means. Earlier versions took a key with a newline at its end, which no address
    can carry: while there is no word of the plain key, that word answers to it."""
    found = {r["key"] for r in c.execute("SELECT key FROM words WHERE key IN (?, ?)", (key, key + "\n"))}
    return key + "\n" if found == {key + "\n"} else key


def add(db: Store, raw_spec: dict, *, replace: bool = False, now: float = 0.0) -> dict:
    try:
        spec = parse_spec(raw_spec)
    except SpecError as e:
        raise WordError("invalid_word", str(e)) from None
    with db.tx() as c:
        key = _stored_key(c, spec.key)
        existing = c.execute("SELECT id FROM words WHERE key=?", (key,)).fetchone()
        if existing and not replace:
            raise WordError("already_exists", f"word {spec.key!r} exists (use replace)")
        own_id = existing["id"] if existing else None
        if found := problems(c, spec, own_id):
            raise WordError("invalid_word", found[0])
        wid = _store(c, spec, own_id, now)
    return {"word_id": wid, "key": spec.key, "aliases": sorted(expand_aliases(list(spec.aliases))),
            "replaced": bool(own_id)}


def list_words(db: Store) -> list[dict]:
    out = []
    for w in db.q("SELECT id, key, active, created_at FROM words ORDER BY id"):
        stats = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM flows WHERE word_id=? GROUP BY state",
                                                   (w["id"],))}
        aliases = [r["alias"] for r in db.q("SELECT alias FROM aliases WHERE word_id=? ORDER BY alias", (w["id"],))]
        out.append({"key": w["key"], "active": bool(w["active"]), "aliases": aliases, "flows": stats})
    return out


def _switch(c: sqlite3.Connection, key: str, active: bool) -> None:
    if not c.execute("UPDATE words SET active=? WHERE key=?", (int(active), _stored_key(c, key))).rowcount:
        raise WordError("not_found", f"no word {key!r}")


def set_active(db: Store, key: str, active: bool) -> dict:
    with db.tx() as c:
        _switch(c, key, active)
    return {"key": key, "active": active}


def export(db: Store) -> list[dict]:
    """The published specs, for whoever compares new words with what is live."""
    return [{"key": w["key"], "active": bool(w["active"]), "revision": revision(w["spec"]), "spec": json.loads(w["spec"])}
            for w in db.q("SELECT key, spec, active FROM words ORDER BY id")]


def _rows(c: sqlite3.Connection, key: str) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
    """The published word and the draft under this key."""
    return (c.execute("SELECT * FROM words WHERE key=?", (_stored_key(c, key),)).fetchone(),
            c.execute("SELECT * FROM word_drafts WHERE key=?", (key,)).fetchone())


def _examine(c: sqlite3.Connection, raw: dict, own_id: int | None) -> tuple[WordSpec | None, list[dict[str, str]]]:
    """A draft as a spec, and everything that keeps it from being published."""
    try:
        spec = parse_spec(raw)
    except ValueError as exc:           # SpecError, or urlsplit on a broken address of a button
        # "material_buttons[0].title: empty" points at /material_buttons/0/title
        label = str(exc).split(":")[0] if isinstance(exc, SpecError) else "material_buttons"
        return None, [{"path": "/" + re.sub(r"\[(\d+)\]", r"/\1", label).replace(".", "/"), "message": str(exc)}]
    issues = [{"path": "/aliases" if m.startswith("alias ") else "/texts", "message": m}
              for m in problems(c, spec, own_id)]
    if len(set(spec.media_ids)) != len(spec.media_ids):     # the table refuses it
        issues.append({"path": "/media_ids", "message": "media_ids: the same post twice"})
    return spec, issues


def _strings(value: object, name: str = ""):
    """Every string of a spec with the key it is the value of, "" for an item of a list."""
    if isinstance(value, str):
        yield name, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, key)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _links(spec: dict) -> list[str]:
    found = {}                          # a dict keeps the order
    for name, text in _strings(spec):
        if name == "url":               # an address by itself: its last mark is a part of it, not of a sentence
            if _ADDRESS.match(text.strip()):
                found[text.strip()] = None
            continue
        for url in _ADDRESS.findall(text):
            url = url.rstrip(".,;:!?")
            # A closing bracket without its pair belongs to the sentence. Counted once: a draft may hold a million.
            extra = min(url.count(")") - url.count("("), len(url) - len(url.rstrip(")")))
            found[url[:len(url) - max(extra, 0)]] = None
    return list(found)


def _card(spec: dict) -> dict:
    """What a list shows of a spec. A draft may hold anything under any key."""
    def strings(name: str) -> list[str]:
        value = spec.get(name)
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    greetings, button = strings("greetings"), spec.get("greeting_button")
    return {"words": strings("aliases"), "media_ids": strings("media_ids"), "greeting": greetings[0] if greetings else "",
            "button": button if isinstance(button, str) else "", "links": _links(spec)}


def _results(c: sqlite3.Connection) -> dict[int, dict[str, int]]:
    return {r["word_id"]: {"started": r["started"], "delivered": r["delivered"]} for r in c.execute(
        "SELECT word_id, COUNT(*) AS started, COUNT(delivered_at) AS delivered FROM flows GROUP BY word_id")}


def _shape(c: sqlite3.Connection, key: str, word: sqlite3.Row | None, draft: sqlite3.Row | None,
           results: dict, *, full: bool) -> dict:
    """A word as the contract shows it: the published one, or the draft where nothing is published yet."""
    live = None if word is None else json.loads(word["spec"])
    if word is not None and word["key"] != key:
        live["key"] = key               # the plain key, so that the editor can send the spec back
    written = None if draft is None else json.loads(draft["spec"])
    live_revision = None if word is None else revision(word["spec"])
    item = {
        "key": key,
        "active": None if word is None else bool(word["active"]),
        "live": word is not None,
        **_card(written if word is None else live),
        "revision": live_revision,
        "created_at": draft["updated_at"] if word is None else word["created_at"],
        "updated_at": draft["updated_at"] if word is None else word["updated_at"],
        "results": results.get(None if word is None else word["id"], {"started": 0, "delivered": 0}),
        "draft": None,
    }
    if full:
        item["spec"] = live
    if draft is None:
        return item
    issues = _examine(c, written, None if word is None else word["id"])[1]
    item["draft"] = {
        "revision": _draft_revision(draft),
        "agent": None if draft["agent_at"] is None else {"name": draft["agent_name"], "at": draft["agent_at"]},
        "updated_at": draft["updated_at"],
        "issues": issues if full else len(issues),
    }
    if full:
        item["draft"].update(spec=written, base=draft["base"], outdated=draft["base"] != live_revision)
    return item


def summaries(db: Store) -> list[dict]:
    """Every published word and every draft of a new one, by key."""
    with db.tx() as c:
        words = {r["key"]: r for r in c.execute("SELECT * FROM words")}
        drafts = {r["key"]: r for r in c.execute("SELECT * FROM word_drafts")}
        for key in list(words):         # listed under the address that reaches it, see _stored_key
            if key.endswith("\n") and key[:-1] not in words:
                words[key[:-1]] = words.pop(key)
        results = _results(c)
        return [_shape(c, key, words.get(key), drafts.get(key), results, full=False)
                for key in sorted(words.keys() | drafts.keys())]


def get(db: Store, key: str, *, full: bool = True) -> dict:
    with db.tx() as c:
        word, draft = _rows(c, key)
        if word is None and draft is None:
            raise WordError("not_found", f"no word {key!r}")
        return _shape(c, key, word, draft, _results(c), full=full)


def _draft_text(key: str, spec: object) -> str:
    """The text a draft is stored as. It may be unfinished, but it has to be a word, under this key, and storable."""
    if not isinstance(spec, dict) or spec.keys() - set(KEYS):
        raise WordError("invalid_word", "spec must be an object with the keys of a word only")
    if spec.get("key") != key or not _KEY.fullmatch(key):
        raise WordError("invalid_word", "spec.key must be the key of the address: latin lowercase, digits, dash, 2-32 chars")
    try:
        body = json.dumps(spec, ensure_ascii=False, allow_nan=False)
        body.encode("utf-8")            # half of a surrogate pair cannot be written
    except (ValueError, TypeError, RecursionError):
        raise WordError("invalid_word", "spec cannot be stored as JSON") from None
    return body


def save_draft(db: Store, key: str, spec: object, draft_revision: str | None, live: str | None, *,
               agent: str | None, now: float) -> dict:
    """`draft_revision` names the draft being replaced, `live` the published word a new draft was written from."""
    body = _draft_text(key, spec)
    with db.tx() as c:
        word, draft = _rows(c, key)
        if draft_revision != (None if draft is None else _draft_revision(draft)):
            raise WordError("conflict", "the draft was changed since this revision")
        if draft is None and live != (None if word is None else revision(word["spec"])):
            raise WordError("word_changed", "the word was changed since it was read")
        base = live if draft is None else draft["base"]
        if agent is not None:
            mark = (agent, now)
        else:
            mark = (None, None) if draft is None else (draft["agent_name"], draft["agent_at"])
        c.execute("INSERT OR REPLACE INTO word_drafts (key, spec, base, agent_name, agent_at, updated_at) "
                  "VALUES (?, ?, ?, ?, ?, ?)", (key, body, base, *mark, now))
        word, draft = _rows(c, key)
        return _shape(c, key, word, draft, _results(c), full=True)


def delete_draft(db: Store, key: str, draft_revision: str) -> None:
    """Discard the draft that was read, not one saved since."""
    with db.tx() as c:
        draft = _rows(c, key)[1]
        if draft is None:
            raise WordError("not_found", f"no draft of {key!r}")
        if _draft_revision(draft) != draft_revision:
            raise WordError("conflict", "the draft was changed since this revision")
        c.execute("DELETE FROM word_drafts WHERE key=?", (key,))


def switch(db: Store, key: str, active: bool) -> dict:
    """set_active for the panel: the answer is the word as this very change left it."""
    with db.tx() as c:
        _switch(c, key, active)
        return _shape(c, key, *_rows(c, key), _results(c), full=False)


def publish(db: Store, key: str, draft_revision: str, *, now: float) -> dict:
    """What `word add --replace` does, with the draft the person has looked at."""
    with db.tx() as c:
        word, draft = _rows(c, key)
        if word is None and draft is None:
            raise WordError("not_found", f"no word {key!r}")
        if draft is None or _draft_revision(draft) != draft_revision:
            raise WordError("conflict", "the draft was changed since this revision")
        if draft["base"] != (None if word is None else revision(word["spec"])):
            raise WordError("word_changed", "the word was changed since the draft was started")
        own_id = None if word is None else word["id"]
        spec, issues = _examine(c, json.loads(draft["spec"]), own_id)
        if issues:
            raise WordError("invalid_word", "the draft cannot be published yet", issues)
        _store(c, spec, own_id, now)
        c.execute("DELETE FROM word_drafts WHERE key=?", (key,))
        word, draft = _rows(c, key)
        return _shape(c, key, word, draft, _results(c), full=True)
