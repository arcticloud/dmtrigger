"""Tag and custom-field registry for contacts.

Registry writes (`save_tag`, `save_field`, `delete_tag`, `delete_field`) own one
Store transaction each. Connection-taking helpers (`set_tag`, `set_field`,
`unset_field`) participate in the caller's transaction and never start or commit
one. Boolean results mean the stored state actually changed; callers dispatch
events from that result inside the same transaction.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import date
from typing import Any

from .contacts import ContactError
from .store import Store

_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_CONTACT_ID_RE = re.compile(r"[0-9]{1,25}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_FIELD_TYPES = frozenset(("text", "number", "bool", "date", "enum"))
_NAME_CAP = 120
_TEXT_VALUE_CAP = 4096
_OPTIONS_CAP = 100
_BAD_CATEGORIES = frozenset(("Cc", "Cf", "Cs", "Zl", "Zp"))
_MAX_SQLITE_INT = (1 << 63) - 1


def _check_key(key: object) -> str:
    if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
        raise ContactError("invalid_contact", "invalid key")
    return key


def _check_contact_id(contact_id: object) -> str:
    if not isinstance(contact_id, str) or _CONTACT_ID_RE.fullmatch(contact_id) is None:
        raise ContactError("invalid_contact", "invalid contact id")
    return contact_id


def _check_page(limit: object, offset: object) -> tuple[int, int]:
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ContactError("invalid_contact", "limit must be between 1 and 200")
    if type(offset) is not int or not 0 <= offset <= _MAX_SQLITE_INT:
        raise ContactError("invalid_contact", "offset must be between 0 and 2**63-1")
    return limit, offset


def _has_bad_characters(value: str) -> bool:
    return any(unicodedata.category(ch) in _BAD_CATEGORIES for ch in value)


def _validate_name(name: object) -> str:
    if not isinstance(name, str):
        raise ContactError("invalid_contact", "name must be a string")
    if len(name) > _NAME_CAP or not name.strip():
        raise ContactError("invalid_contact", "name must be nonblank and at most 120 characters")
    if _has_bad_characters(name):
        raise ContactError("invalid_contact", "name contains control characters")
    return name


def _validate_field_type(field_type: object) -> str:
    if not isinstance(field_type, str) or field_type not in _FIELD_TYPES:
        raise ContactError("invalid_contact", "unsupported field type")
    return field_type


def _validate_options(field_type: str, options: object) -> list[str]:
    if options is None:
        options = []
    if not isinstance(options, (list, tuple)):
        raise ContactError("invalid_contact", "options must be an array of strings")
    clean: list[str] = []
    seen: set[str] = set()
    for option in options:
        if not isinstance(option, str):
            raise ContactError("invalid_contact", "options must be strings")
        if len(option) > _NAME_CAP or not option.strip():
            raise ContactError("invalid_contact", "option must be nonblank and at most 120 characters")
        if _has_bad_characters(option):
            raise ContactError("invalid_contact", "option contains control characters")
        if option in seen:
            raise ContactError("invalid_contact", "options must be unique")
        seen.add(option)
        clean.append(option)
    if len(clean) > _OPTIONS_CAP:
        raise ContactError("invalid_contact", "at most 100 options are allowed")
    if field_type == "enum":
        if not clean:
            raise ContactError("invalid_contact", "enum fields require at least one option")
    elif clean:
        raise ContactError("invalid_contact", "only enum fields accept options")
    return clean


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _decode_options(raw: object, *, strict: bool) -> list[str]:
    try:
        value = json.loads(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        if strict:
            raise ContactError("conflict", "stored field options are invalid") from None
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        if strict:
            raise ContactError("conflict", "stored field options are invalid")
        return []
    return value


def _tag_shape(row: Any) -> dict[str, Any]:
    return {"key": row[0], "name": row[1]}


def _field_shape(row: Any) -> dict[str, Any]:
    return {
        "key": row[0],
        "name": row[1],
        "type": row[2],
        "options": _decode_options(row[3], strict=False),
    }


def list_tags(db: Store, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    limit, offset = _check_page(limit, offset)
    rows = db.q("SELECT key, name FROM tags ORDER BY key ASC LIMIT ? OFFSET ?", (limit, offset))
    return [_tag_shape(row) for row in rows]


def list_fields(db: Store, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    limit, offset = _check_page(limit, offset)
    rows = db.q(
        "SELECT key, name, type, options FROM custom_fields ORDER BY key ASC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return [_field_shape(row) for row in rows]


def save_tag(db: Store, key: str, name: str, *, create: bool) -> dict[str, Any]:
    key = _check_key(key)
    name = _validate_name(name)
    with db.tx() as c:
        row = c.execute("SELECT 1 FROM tags WHERE key = ?", (key,)).fetchone()
        if create:
            if row is not None:
                raise ContactError("conflict", "tag already exists")
            c.execute("INSERT INTO tags (key, name) VALUES (?, ?)", (key, name))
        else:
            if row is None:
                raise ContactError("not_found", "tag not found")
            c.execute("UPDATE tags SET name = ? WHERE key = ?", (name, key))
    return {"key": key, "name": name}


def save_field(db: Store, key: str, name: str, field_type: str,
               options: Any = None, *, create: bool) -> dict[str, Any]:
    key = _check_key(key)
    name = _validate_name(name)
    field_type = _validate_field_type(field_type)
    clean_options = _validate_options(field_type, options)
    encoded_options = _canonical(clean_options)
    with db.tx() as c:
        row = c.execute(
            "SELECT type, options FROM custom_fields WHERE key = ?", (key,)
        ).fetchone()
        if create:
            if row is not None:
                raise ContactError("conflict", "field already exists")
            c.execute(
                "INSERT INTO custom_fields (key, name, type, options) VALUES (?, ?, ?, ?)",
                (key, name, field_type, encoded_options),
            )
        else:
            if row is None:
                raise ContactError("not_found", "field not found")
            old_type = row[0]
            if old_type != field_type:
                assigned = c.execute(
                    "SELECT 1 FROM contact_fields WHERE field_key = ? LIMIT 1", (key,)
                ).fetchone()
                if assigned is not None:
                    raise ContactError("conflict", "field type cannot change while values exist")
            elif field_type == "enum":
                assigned = c.execute(
                    "SELECT value FROM contact_fields WHERE field_key = ?", (key,)
                ).fetchall()
                for (raw_value,) in assigned:
                    try:
                        existing_value = json.loads(raw_value)
                    except (TypeError, ValueError):
                        raise ContactError("conflict", "existing value is not valid JSON") from None
                    if not isinstance(existing_value, str) or existing_value not in clean_options:
                        raise ContactError(
                            "conflict", "enum options cannot invalidate existing values"
                        )
            c.execute(
                "UPDATE custom_fields SET name = ?, type = ?, options = ? WHERE key = ?",
                (name, field_type, encoded_options, key),
            )
    return {"key": key, "name": name, "type": field_type, "options": list(clean_options)}


def delete_tag(db: Store, key: str) -> bool:
    key = _check_key(key)
    with db.tx() as c:
        c.execute("DELETE FROM contact_tags WHERE tag_key = ?", (key,))
        cur = c.execute("DELETE FROM tags WHERE key = ?", (key,))
        return cur.rowcount == 1


def delete_field(db: Store, key: str) -> bool:
    key = _check_key(key)
    with db.tx() as c:
        c.execute("DELETE FROM contact_fields WHERE field_key = ?", (key,))
        cur = c.execute("DELETE FROM custom_fields WHERE key = ?", (key,))
        return cur.rowcount == 1


def _require_live_contact(c: Any, contact_id: str) -> None:
    row = c.execute("SELECT deleted_at FROM contacts WHERE igsid = ?", (contact_id,)).fetchone()
    if row is None or row[0] is not None:
        raise ContactError("not_found", "contact not found")


def _require_tag(c: Any, key: str) -> None:
    row = c.execute("SELECT 1 FROM tags WHERE key = ?", (key,)).fetchone()
    if row is None:
        raise ContactError("not_found", "tag not found")


def _require_field(c: Any, key: str) -> Any:
    row = c.execute("SELECT type, options FROM custom_fields WHERE key = ?", (key,)).fetchone()
    if row is None:
        raise ContactError("not_found", "field not found")
    return row


def set_tag(c: Any, contact_id: str, key: str, *, present: bool, now: float) -> bool:
    contact_id = _check_contact_id(contact_id)
    key = _check_key(key)
    if not isinstance(present, bool):
        raise ContactError("invalid_contact", "present must be a boolean")
    _require_live_contact(c, contact_id)
    _require_tag(c, key)
    if present:
        cur = c.execute(
            "INSERT INTO contact_tags (contact_id, tag_key, added_at) VALUES (?, ?, ?) "
            "ON CONFLICT(contact_id, tag_key) DO NOTHING",
            (contact_id, key, now),
        )
        return cur.rowcount == 1
    cur = c.execute(
        "DELETE FROM contact_tags WHERE contact_id = ? AND tag_key = ?", (contact_id, key)
    )
    return cur.rowcount == 1


def _validate_field_value(field_type: str, options: list[str], value: Any) -> None:
    if value is None:
        raise ContactError("invalid_contact", "value cannot be null; unset the field instead")
    if field_type == "text":
        if not isinstance(value, str):
            raise ContactError("invalid_contact", "text value must be a string")
        if len(value) > _TEXT_VALUE_CAP:
            raise ContactError("invalid_contact", "text value is too long")
        if any(unicodedata.category(ch) == "Cs" for ch in value):
            raise ContactError("invalid_contact", "text value contains invalid Unicode")
    elif field_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ContactError("invalid_contact", "number value must be a finite int or float")
        if isinstance(value, float) and not math.isfinite(value):
            raise ContactError("invalid_contact", "number value must be finite")
    elif field_type == "bool":
        if not isinstance(value, bool):
            raise ContactError("invalid_contact", "bool value must be a boolean")
    elif field_type == "date":
        if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
            raise ContactError("invalid_contact", "date value must be YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ContactError("invalid_contact", "date value is not a valid calendar date") from None
    elif field_type == "enum":
        if not isinstance(value, str) or value not in options:
            raise ContactError("invalid_contact", "enum value must match a configured option")
    else:
        raise ContactError("conflict", "stored field type is invalid")
    try:
        _canonical(value)
    except (TypeError, ValueError):
        raise ContactError("invalid_contact", "value cannot be serialized as JSON") from None


def _same_value(field_type: str, stored_raw: str, new_value: Any, new_canonical: str) -> bool:
    try:
        stored_value = json.loads(stored_raw)
    except (TypeError, ValueError):
        return stored_raw == new_canonical
    if field_type == "number":
        if type(stored_value) in (int, float) and type(new_value) in (int, float):
            return stored_value == new_value
    try:
        return _canonical(stored_value) == new_canonical
    except (TypeError, ValueError):
        return False


def set_field(c: Any, contact_id: str, key: str, value: Any, *, now: float) -> bool:
    contact_id = _check_contact_id(contact_id)
    key = _check_key(key)
    if value is None:
        raise ContactError("invalid_contact", "value cannot be null; unset the field instead")
    _require_live_contact(c, contact_id)
    definition = _require_field(c, key)
    field_type = definition[0]
    if not isinstance(field_type, str) or field_type not in _FIELD_TYPES:
        raise ContactError("conflict", "stored field type is invalid")
    options = _decode_options(definition[1], strict=True)
    _validate_field_value(field_type, options, value)
    new_canonical = _canonical(value)
    existing = c.execute(
        "SELECT value FROM contact_fields WHERE contact_id = ? AND field_key = ?",
        (contact_id, key),
    ).fetchone()
    if existing is not None:
        if _same_value(field_type, existing[0], value, new_canonical):
            return False
        c.execute(
            "UPDATE contact_fields SET value = ?, updated_at = ? "
            "WHERE contact_id = ? AND field_key = ?",
            (new_canonical, now, contact_id, key),
        )
        return True
    c.execute(
        "INSERT INTO contact_fields (contact_id, field_key, value, updated_at) VALUES (?, ?, ?, ?)",
        (contact_id, key, new_canonical, now),
    )
    return True


def unset_field(c: Any, contact_id: str, key: str) -> bool:
    contact_id = _check_contact_id(contact_id)
    key = _check_key(key)
    _require_live_contact(c, contact_id)
    _require_field(c, key)
    cur = c.execute(
        "DELETE FROM contact_fields WHERE contact_id = ? AND field_key = ?", (contact_id, key)
    )
    return cur.rowcount == 1
