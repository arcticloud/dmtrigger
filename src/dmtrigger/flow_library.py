"""Ready funnels: `templates/*.json` turned into complete FlowSpec documents.

A template file holds only its own conversation. Everything that keeps an account safe is added here, the
same way for every template: 20 different greetings with the person's handle, a sentence in the first message
that an automated assistant writes (Meta asks for it), one button and no link in the first message, 12 different replies under the comment that name the way back in, and a pause of 5 to 15 seconds
after the tap. Texts are picked by the flow id, so two flows of one account do not repeat each other.

Strings in a template are `{"ru": ..., "en": ...}`; `[[key]]` is a parameter the owner fills in. A template that
writes its first messages itself puts `[[assistant_1]]`, `[[assistant_2]]` and so on into them.
"""
from __future__ import annotations

import json
import re
import zlib
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from .flow_check import FIRST_MESSAGE_MAX
from .flow_spec import ValidationError, parse_spec

DIR = Path(__file__).with_name("templates")
LANGS = ("ru", "en")
GREETINGS = 20
REPLIES = 12
PAUSE = (5, 15)                         # seconds between the tap and the answer
_NAME = "{{contact.username}}"
_PARAM = re.compile(r"\[\[([a-z0-9_]+)\]\]")
_TEXT_MAX = 200


class LibraryError(ValueError):
    """A template, language or parameter that does not fit; the text is meant for the person who asked."""


@lru_cache(maxsize=None)
def _file(name: str) -> str:
    return (DIR / f"{name}.json").read_text(encoding="utf-8")


@lru_cache(maxsize=None)
def ids() -> tuple[str, ...]:
    return tuple(json.loads(_file("_order")))


def _pick(value, lang: str):
    """The same JSON with every `{"ru", "en"}` pair replaced by one language."""
    if isinstance(value, dict):
        if value.keys() == set(LANGS):
            return value[lang]
        return {key: _pick(item, lang) for key, item in value.items()}
    return [_pick(item, lang) for item in value] if isinstance(value, list) else value


def template(template_id: str, lang: str = "en") -> dict:
    if lang not in LANGS:
        raise LibraryError(f"lang must be one of {', '.join(LANGS)}")
    if template_id not in ids():
        raise LibraryError(f"unknown template {template_id!r}; available: {', '.join(ids())}")
    return _pick(json.loads(_file(template_id)), lang)


def catalogue(lang: str = "en") -> list[dict]:
    """What a person needs to choose: no graph, only the purpose, the call to action and the parameters."""
    out = []
    for template_id in ids():
        item = template(template_id, lang)
        out.append({key: item[key] for key in ("id", "title", "text", "goal", "post", "params")})
    return out


def _values(item: dict, given: dict) -> dict[str, str]:
    known = {param["key"]: param for param in item["params"]}
    unknown = sorted(set(given) - set(known))
    if unknown:
        raise LibraryError(f"unknown parameter {unknown[0]!r}; this template takes: {', '.join(known)}")
    values = {}
    for key, param in known.items():
        value = given.get(key, param["default"])
        if not isinstance(value, str) or not value.strip():
            raise LibraryError(f"{key}: must be a nonblank string")
        value = value.strip()
        if "[[" in value or len(value) > (2000 if param["kind"] == "url" else _TEXT_MAX):
            raise LibraryError(f"{key}: too long or contains '[['")
        if param["kind"] == "url":
            try:
                parts = urlsplit(value)
                fits = parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc
            except ValueError:
                fits = False
            if not fits:
                raise LibraryError(f"{key}: must be an https:// link")
        values[key] = value
    return values


def _words(raw: str) -> list[str]:
    words = [word.strip() for word in raw.split(",") if word.strip()]
    if not words:
        raise LibraryError("word: write at least one code word")
    return list(dict.fromkeys(words))


def _fill(value, values: dict[str, str]):
    if isinstance(value, dict):
        return {key: _fill(item, values) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill(item, values) for item in value]
    return _PARAM.sub(lambda m: values[m[1]], value) if isinstance(value, str) else value


def _texts(texts: list[str]) -> dict:
    first, *others = dict.fromkeys(texts)
    return {"type": "text", "text": first, **({"variants": others} if others else {})}


def _assistant(lang: str, salt: int) -> list[str]:
    """The sentences that say an automated assistant writes, in the order of this flow."""
    lines = _pick(json.loads(_file("_greetings")), lang)["assistant"]
    return [lines[(salt // 3 + i) % len(lines)] for i in range(len(lines))]


def _greeting(opening: str, closers: list[str], at: int) -> str:
    """The greeting with the closer at `at`, or with the next one that keeps the first message short."""
    texts = [f"{opening} {closers[(at + i) % len(closers)]}" for i in range(len(closers))]
    return next((text for text in texts if len(text) <= FIRST_MESSAGE_MAX), texts[0])


def _opening(hello: dict, lang: str, word: str, salt: int, greetings: int, public: bool) -> dict:
    """Nodes from `start` to the first step of the template, including the replies under the comment."""
    pool = _pick(json.loads(_file("_greetings")), lang)
    openers, closers = pool["openers"], pool["closers"][hello["close"]][hello["tone"]]
    starts, ways = pool["replies"], pool["fallbacks"][hello["tone"]]
    assistant = _assistant(lang, salt)
    # one step through the openers, another through the closers: neither repeats next to itself
    greets = [_greeting(f"{openers[(salt + i) % len(openers)].replace('@N', '@' + _NAME)} "
                        f"{assistant[i % len(assistant)]} {hello['offer']}", closers, salt // 7 + i * 3)
              for i in range(greetings)]
    # a direct message does not carry the handle, and "Hi @!" looks broken: then this one is sent
    greets.append(_greeting(f"{pool['plain']} {assistant[-1]} {hello['offer']}", closers, salt))
    nodes = {
        "start": {"type": "start", "next": "hello"},
        "hello": {"type": "message", "blocks": [_texts(greets), {"type": "buttons", "buttons": [
            {"id": "go", "type": "postback", "title": hello["button"], "next": "pause"}]}],
            **({"next": "reply"} if public else {})},
    }
    if public:
        nodes["reply"] = {"type": "message", "delivery": "comment_reply", "when": {"source": "comment"}, "next": "end",
                          "blocks": [_texts([f"{starts[(salt + i) % len(starts)]} {ways[(salt // 5 + i) % len(ways)]}"
                                             .replace("[[word]]", word) for i in range(min(REPLIES, greetings))])]}
    nodes["pause"] = {"type": "delay", "seconds": PAUSE[0], "seconds_max": PAUSE[1], "next": hello["next"]}
    return nodes


def _targets(node: dict) -> list[str]:
    out = [node.get("next"), node.get("else"), node.get("target")]
    out += [item.get("next") for item in node.get("branches", []) + node.get("variants", [])]
    for block in node.get("blocks", []):
        rows = [block] + block.get("cards", [])
        out += [item.get("next") for row in rows for item in row.get("buttons", []) + row.get("replies", [])]
    return [item for item in out if item]


def _place(nodes: dict) -> None:
    """Canvas coordinates: a column for every step from the start, `end` in the last one."""
    column, todo = {"start": 0}, ["start"]
    for node_id in todo:
        for target in _targets(nodes[node_id]):
            if target not in column:
                column[target] = column[node_id] + 1
                todo.append(target)
    column["end"] = max(column.values()) + 1
    rows: dict[int, int] = {}
    for node_id, x in column.items():
        nodes[node_id]["ui"] = {"x": x * 320, "y": rows.get(x, 0) * 200}
        rows[x] = rows.get(x, 0) + 1


def build(template_id: str, *, lang: str = "en", params: dict | None = None, flow_id: str | None = None,
          name: str | None = None, greetings: int = GREETINGS) -> dict:
    """A validated flow with everything it needs: `{spec, tags, fields, post, inputs}`.

    `tags` and `fields` have to exist before the flow runs; `inputs` walk the main path in the simulator.
    """
    if type(greetings) is not int or not 1 <= greetings <= GREETINGS:
        raise LibraryError(f"greetings must be between 1 and {GREETINGS}")
    if params is not None and not isinstance(params, dict):
        raise LibraryError("params must be an object")
    item = template(template_id, lang)
    values = _values(item, params or {})
    words = _words(values["word"]) if "word" in values else []
    if words:
        values["word"] = words[0]
    flow_id = flow_id or template_id
    salt = zlib.crc32(flow_id.encode())
    values |= {f"assistant_{i}": line for i, line in enumerate(_assistant(lang, salt), 1)}
    item = _fill(item, values)
    triggers = item["triggers"]
    for trigger in triggers:
        if trigger.get("match", {}).get("whole_word") == ["*"]:
            trigger["match"]["whole_word"] = words
    nodes = {}
    if "hello" in item:
        public = any(trigger["type"] == "comment_keyword" for trigger in triggers)
        nodes = _opening(item["hello"], lang, words[0], salt, greetings, public)
    else:
        nodes["start"] = {"type": "start", "next": item["first"]}
    nodes |= item["nodes"]
    nodes["end"] = {"type": "end"}
    _place(nodes)
    try:
        spec = parse_spec({"schema": 1, "id": flow_id, "name": name or item["title"], "entry": "start",
                           "variables": {}, "triggers": triggers, "nodes": nodes})
    except ValidationError as exc:
        raise LibraryError(f"the texts do not fit: {exc}") from None
    return {"spec": spec, "tags": item["tags"], "fields": item["fields"], "post": item["post"],
            "inputs": item["inputs"]}
