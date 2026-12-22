"""Resolve the FlowSpec template and predicate paths against JSON context."""
from __future__ import annotations

import json
import operator
import re

_TEMPLATE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
_NAME = r"\{\{\s*(contact\.(?:first_name|username))\s*\}\}"
_NAME_FIRST = re.compile(rf"^([^\S\n]*){_NAME}\s*,\s*(\S?)", re.MULTILINE)
_NAME_AFTER_COMMA = re.compile(rf"\s*,\s*{_NAME}")
_FIELD_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
_CONTEXT_KEYS = {
    "contact": frozenset(("username", "first_name", "email", "ig_id", "tags", "optin", "is_follower")),
    "message": frozenset(("text",)),
    "trigger": frozenset(("media_id", "ref", "ad_id")),
    "account": frozenset(("is_open",)),
}
_MISSING = object()
_ORDER = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}


def _resolve(path: str, context: dict) -> object:
    if path == "now":
        return context.get(path, _MISSING)
    root, separator, key = path.partition(".")
    if not separator:
        return _MISSING
    if root in ("field", "flow"):
        allowed = _FIELD_KEY.fullmatch(key) is not None
    elif root in ("link", "booking", "payment"):
        allowed = True                          # `link` and `payment` are filled for conditions only; the validator knows the paths
    else:
        allowed = key in _CONTEXT_KEYS.get(root, ())
    values = context.get(root)
    if allowed and isinstance(values, dict):
        return values.get(key, _MISSING)
    return _MISSING


def render(template: str, context: dict) -> str:
    def replace(match: re.Match[str]) -> str:
        value = _resolve(match[1], context)
        if value is _MISSING or value is None:
            return ""
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    return _TEMPLATE.sub(replace, template)


def render_text(template: str, context: dict) -> str:
    """`render` for what a person reads. Not every messenger tells the name, so the comma beside an unknown one goes too:
    "{{contact.first_name}}, what next?" becomes "What next?", and "Hi, {{contact.first_name}}!" becomes "Hi!"."""
    def known(path: str) -> bool:
        return _resolve(path, context) not in (_MISSING, None, "")

    template = _NAME_FIRST.sub(lambda m: m[0] if known(m[2]) else m[1] + m[3].upper(), template)
    return render(_NAME_AFTER_COMMA.sub(lambda m: m[0] if known(m[1]) else "", template), context)


def complete(template: str, context: dict) -> bool:
    """Whether everything the template mentions is known, so the text has no holes."""
    return all(_resolve(match[1], context) not in (_MISSING, None, "") for match in _TEMPLATE.finditer(template))


def _number(value: object) -> bool:
    return type(value) in (int, float)


def _equal(left: object, right: object) -> bool:
    if _number(left) and _number(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal(left[key], right[key]) for key in left)
    return left == right


def matches(predicate: dict, context: dict) -> bool:
    path, op = predicate.get("field"), predicate.get("op")
    if not isinstance(path, str) or not isinstance(op, str):
        return False
    value = _resolve(path, context)
    if value is _MISSING:
        return False
    if op == "exists":
        return True
    if op == "is_true":
        return value is True
    if op == "is_false":
        return value is False

    other = predicate.get("value", _MISSING)
    if other is _MISSING:
        return False
    if op == "eq":
        return _equal(value, other)
    if op == "neq":
        return not _equal(value, other)
    if op in _ORDER:
        comparable = (_number(value) and _number(other)) or (isinstance(value, str) and isinstance(other, str))
        return comparable and _ORDER[op](value, other)
    if op == "contains":
        if isinstance(value, str) and isinstance(other, str):
            return other in value
        return isinstance(value, list) and any(_equal(item, other) for item in value)
    if op in ("in", "not_in") and isinstance(other, list):
        contained = any(_equal(value, item) for item in other)
        return contained if op == "in" else not contained
    return False
