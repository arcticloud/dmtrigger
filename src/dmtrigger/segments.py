"""Saved contact segments and contact filtering.

Registry writes (`save_segment`, `delete_segment`) own one Store transaction.
`contacts_page` reads the saved segment, the total, matching contact IDs, and
loaded contact rows inside one Store transaction so profile, tag and consent
views are consistent. `matching_contact_ids` participates in the caller's connection and
never starts or commits a transaction.
"""
from __future__ import annotations

import json
import math
import unicodedata
from collections.abc import Mapping
from typing import Any

from .contact_attributes import (
    _canonical,
    _check_contact_id,
    _check_key,
    _check_page,
    _validate_name,
)
from .contacts import ContactError, _load_many
from .store import Store

_FILTER_KEYS = frozenset(("q", "tags", "optin", "fields"))
_OPTINS = frozenset(("in", "out", "unknown"))
_Q_CAP = 120
_TAGS_CAP = 20
_FIELDS_CAP = 20
_VALUE_TEXT_CAP = 4096
_FEW = 1000
_SORTS = {
    None: "contacts.igsid {0}",
    "last_activity": "contacts.last_user_action_at {0} NULLS LAST, contacts.igsid {0}",
    "name": "contacts.sort_name {0} NULLS LAST, contacts.igsid {0}",
    "created": "a.at {0} NULLS LAST, a.id {0}",
}
SORTS = frozenset(filter(None, _SORTS))


def _check_scalar(value: object) -> Any:
    if value is None:
        raise ContactError("invalid_contact", "field filter value cannot be null")
    if type(value) is bool:
        return value
    if type(value) is int:
        try:
            _canonical(value)
        except (TypeError, ValueError):
            raise ContactError("invalid_contact", "field filter integer is too large") from None
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ContactError("invalid_contact", "field filter number must be finite")
        return value
    if isinstance(value, str):
        if len(value) > _VALUE_TEXT_CAP:
            raise ContactError("invalid_contact", "field filter string is too long")
        if any(unicodedata.category(ch) == "Cs" for ch in value):
            raise ContactError("invalid_contact", "field filter string contains invalid Unicode")
        return value
    raise ContactError("invalid_contact", "field filter values must be JSON scalars")


def validate_filters(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ContactError("invalid_contact", "filters must be an object")
    for key in raw:
        if not isinstance(key, str) or key not in _FILTER_KEYS:
            raise ContactError("invalid_contact", "unknown filter key")

    out: dict[str, Any] = {}
    if "q" in raw:
        q = raw["q"]
        if not isinstance(q, str):
            raise ContactError("invalid_contact", "q must be a string")
        if len(q) > _Q_CAP:
            raise ContactError("invalid_contact", "q must be at most 120 characters")
        if any(unicodedata.category(ch) == "Cs" for ch in q):
            raise ContactError("invalid_contact", "q contains invalid Unicode")
        out["q"] = q

    if "tags" in raw:
        tags = raw["tags"]
        if not isinstance(tags, list):
            raise ContactError("invalid_contact", "tags must be an array of keys")
        unique: list[str] = []
        seen: set[str] = set()
        for tag in tags:
            tag = _check_key(tag)
            if tag not in seen:
                seen.add(tag)
                unique.append(tag)
        if len(unique) > _TAGS_CAP:
            raise ContactError("invalid_contact", "at most 20 unique tags are allowed")
        out["tags"] = unique

    if "optin" in raw:
        optin = raw["optin"]
        if not isinstance(optin, str) or optin not in _OPTINS:
            raise ContactError("invalid_contact", "optin must be in, out or unknown")
        out["optin"] = optin

    if "fields" in raw:
        fields = raw["fields"]
        if not isinstance(fields, Mapping):
            raise ContactError("invalid_contact", "fields must be an object")
        if len(fields) > _FIELDS_CAP:
            raise ContactError("invalid_contact", "at most 20 field filters are allowed")
        clean_fields: dict[str, Any] = {}
        for key, value in fields.items():
            key = _check_key(key)
            clean_fields[key] = _check_scalar(value)
        out["fields"] = clean_fields

    return out


def _decode_filters(raw: object) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ContactError("conflict", "stored segment filters are invalid") from None
    if not isinstance(parsed, dict):
        raise ContactError("conflict", "stored segment filters are invalid")
    try:
        return validate_filters(parsed)
    except ContactError:
        raise ContactError("conflict", "stored segment filters are invalid") from None


def _segment_shape(row: Any) -> dict[str, Any]:
    return {"key": row[0], "name": row[1], "filters": _decode_filters(row[2])}


def list_segments(db: Store, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    limit, offset = _check_page(limit, offset)
    rows = db.q(
        "SELECT key, name, filters FROM segments ORDER BY key ASC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return [_segment_shape(row) for row in rows]


def get_segment(db: Store, key: str) -> dict[str, Any] | None:
    key = _check_key(key)
    row = db.q1("SELECT key, name, filters FROM segments WHERE key = ?", (key,))
    return _segment_shape(row) if row is not None else None


def save_segment(db: Store, key: str, name: str, filters: dict, *,
                 create: bool) -> dict[str, Any]:
    key = _check_key(key)
    name = _validate_name(name)
    normalized = validate_filters(filters)
    encoded = _canonical(normalized)
    with db.tx() as c:
        row = c.execute(
            "SELECT name, filters FROM segments WHERE key = ?", (key,)
        ).fetchone()
        if create:
            if row is not None:
                raise ContactError("conflict", "segment already exists")
            c.execute(
                "INSERT INTO segments (key, name, filters) VALUES (?, ?, ?)",
                (key, name, encoded),
            )
        else:
            if row is None:
                raise ContactError("not_found", "segment not found")
            if row[0] != name or row[1] != encoded:
                c.execute(
                    "UPDATE segments SET name = ?, filters = ? WHERE key = ?",
                    (name, encoded, key),
                )
    return {"key": key, "name": name, "filters": normalized}


def delete_segment(db: Store, key: str) -> bool:
    key = _check_key(key)
    with db.tx() as c:
        cur = c.execute("DELETE FROM segments WHERE key = ?", (key,))
        return cur.rowcount == 1


def _field_condition(key: str, value: Any) -> tuple[str, list[Any]]:
    prefix = (
        "EXISTS (SELECT 1 FROM contact_fields cf "
        "WHERE cf.contact_id = contacts.igsid AND cf.field_key = ? AND "
    )
    if type(value) is bool:
        return (
            prefix + "json_valid(cf.value) AND json_type(cf.value, '$') = ?)",
            [key, "true" if value else "false"],
        )
    if isinstance(value, str):
        return (
            prefix
            + "json_valid(cf.value) AND json_type(cf.value, '$') = 'text' "
            "AND json_extract(cf.value, '$') = ?)",
            [key, value],
        )
    if type(value) is int:
        conditions = ["(json_type(cf.value, '$') = 'integer' AND cf.value = ?)"]
        inner: list[Any] = [str(value)]
        try:
            as_float = float(value)
        except OverflowError:
            as_float = None
        if as_float is not None and math.isfinite(as_float) and value == as_float:
            conditions.append(
                "(json_type(cf.value, '$') = 'real' AND json_extract(cf.value, '$') = ?)"
            )
            inner.append(as_float)
        return (
            prefix + "json_valid(cf.value) AND (" + " OR ".join(conditions) + "))",
            [key, *inner],
        )
    conditions = ["(json_type(cf.value, '$') = 'real' AND json_extract(cf.value, '$') = ?)"]
    inner = [value]
    if value.is_integer():
        conditions.append("(json_type(cf.value, '$') = 'integer' AND cf.value = ?)")
        inner.append(str(int(value)))
    return (
        prefix + "json_valid(cf.value) AND (" + " OR ".join(conditions) + "))",
        [key, *inner],
    )


def _build_sql_filters(groups: list[dict[str, Any]]) -> tuple[list[str], list[Any]]:
    clauses = ["contacts.deleted_at IS NULL"]
    params: list[Any] = []
    for filters in groups:
        q = filters.get("q")
        if q:
            clauses.append("instr(contacts.search, ?)")
            params.append(q.casefold())
        tags = filters.get("tags")
        for tag in tags or ():
            clauses.append(
                "EXISTS (SELECT 1 FROM contact_tags ct "
                "WHERE ct.contact_id = contacts.igsid AND ct.tag_key = ?)"
            )
            params.append(tag)
        optin = filters.get("optin")
        if optin == "in" or optin == "out":
            clauses.append(
                "EXISTS (SELECT 1 FROM contact_optins o "
                "WHERE o.contact_id = contacts.igsid AND o.optin = ?)"
            )
            params.append(optin)
        elif optin == "unknown":
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM contact_optins o "
                "WHERE o.contact_id = contacts.igsid)"
            )
        fields = filters.get("fields")
        if fields:
            for key, value in fields.items():
                sql, args = _field_condition(key, value)
                clauses.append(sql)
                params.extend(args)
    return clauses, params


def _query_page(c: Any, groups: list[dict[str, Any]], *, after: str | None,
                limit: int, offset: int, contact_id: str | None = None) -> list[str]:
    clauses, params = _build_sql_filters(groups)
    if after is not None:
        clauses.append("contacts.igsid > ?")
        params.append(after)
    if contact_id is not None:
        clauses.append("contacts.igsid = ?")
        params.append(contact_id)
    rows = c.execute(
        "SELECT contacts.igsid FROM contacts WHERE " + " AND ".join(clauses)
        + " ORDER BY contacts.igsid ASC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    return [row[0] for row in rows]


def _page_sql(clauses: list[str], sort: str | None, descending: bool, *, few: bool) -> str:
    """One ordered page of ids. An index gives the order; a few matches are faster to scan and sort."""
    direction = "DESC" if descending else "ASC"
    source = "contacts NOT INDEXED" if few else "contacts"
    if sort == "created":
        # driven by the arrivals index: every contact has exactly one arrival
        source = (source + " CROSS JOIN contact_arrivals a ON a.contact_id = contacts.igsid" if few else
                  "contact_arrivals a CROSS JOIN contacts ON contacts.igsid = a.contact_id")
    return (
        f"SELECT contacts.igsid FROM {source} WHERE " + " AND ".join(clauses)
        + " ORDER BY " + _SORTS[sort].format(direction) + " LIMIT ? OFFSET ?"
    )


def contacts_page(db: Store, *, filters: dict | None = None, segment: str | None = None,
                  sort: str | None = None, order: str | None = None,
                  limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    """One page of matching contacts and how many match in total, from one transaction."""
    limit, offset = _check_page(limit, offset)
    if sort is not None and (not isinstance(sort, str) or sort not in SORTS):
        raise ContactError("invalid_contact", "sort must be last_activity, name or created")
    if order is not None and order not in ("asc", "desc"):
        raise ContactError("invalid_contact", "order must be asc or desc")
    if order is not None and sort is None:
        raise ContactError("invalid_contact", "order needs sort")
    descending = order == "desc" if order is not None else sort in ("last_activity", "created")
    inline = validate_filters(filters) if filters is not None else None
    segment_key = _check_key(segment) if segment is not None else None
    with db.tx() as c:
        groups: list[dict[str, Any]] = []
        if segment_key is not None:
            row = c.execute(
                "SELECT filters FROM segments WHERE key = ?", (segment_key,)
            ).fetchone()
            if row is None:
                raise ContactError("not_found", "segment not found")
            groups.append(_decode_filters(row[0]))
        if inline is not None:
            groups.append(inline)
        clauses, params = _build_sql_filters(groups)
        filtered = len(clauses) > 1
        total = c.execute(
            f"SELECT COUNT(*) FROM contacts{' NOT INDEXED' if filtered else ''} WHERE " + " AND ".join(clauses),
            params,
        ).fetchone()[0]
        if offset >= total:
            return [], total
        sql = _page_sql(clauses, sort, descending, few=filtered and total <= _FEW)
        ids = [row[0] for row in c.execute(sql, (*params, limit, offset)).fetchall()]
        return _load_many(c, ids), total


def list_contacts(db: Store, **query: Any) -> list[dict[str, Any]]:
    return contacts_page(db, **query)[0]


def matching_contact_ids(c: Any, filters: dict, *, after: str | None = None,
                         limit: int = 200) -> list[str]:
    normalized = validate_filters(filters)
    limit, _ = _check_page(limit, 0)
    if after is not None:
        after = _check_contact_id(after)
    return _query_page(c, [normalized], after=after, limit=limit, offset=0)


def matches_contact(c: Any, filters: dict, contact_id: str) -> bool:
    return bool(_query_page(c, [validate_filters(filters)], after=None, limit=1, offset=0,
                            contact_id=_check_contact_id(contact_id)))
