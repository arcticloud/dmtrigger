"""Contact CSV export and import.

The CSV header is exactly ``id,username,first_name,email,optin,tags,fields``.
``tags`` and ``fields`` are JSON cells; ``last_user_action_at`` is never
exported or imported. Export reads the saved segment/filters and contact shapes
inside one Store transaction in lexical IGSID order. Null profile columns are
blank cells and a missing consent row is exported as ``unknown``.

Spreadsheet formula guard (profile columns only: ``username``, ``first_name``,
``email``): a value that starts with an apostrophe, or whose first character
after leading whitespace/control characters is one of ``= + - @``, is prefixed
with one apostrophe. On import one leading apostrophe is removed from each
profile cell. Thus ``=1+1`` exports as ``'=1+1`` and imports back as ``=1+1``,
while a genuine leading apostrophe (``'alice``) exports as ``''alice`` and
imports back as ``'alice``. The JSON ``tags``/``fields`` cells are never
escaped.

Import validates the complete file before writing any row, rejects tombstones,
and writes every row in one Store transaction (rolling back the whole batch on
failure). It merges data: nonblank profile cells update existing columns, blank
profile cells and blank/``unknown`` consent leave existing values unchanged,
explicit ``in``/``out`` uses ``set_consent``, except that ``in`` never replaces an
existing ``out`` (also one remembered for an erased person): the rest of such a row
is imported and its id is listed in ``skipped_consent``. Tags and fields from the row are
set without removing omitted ones, and registry entries are never created.
"""
from __future__ import annotations

import csv
import io
import json
import math
import unicodedata
from typing import Any

from .contact_attributes import (
    _FIELD_TYPES,
    _canonical,
    _check_key,
    _decode_options,
    _validate_field_value,
    set_field,
    set_tag,
)
from .contacts import (
    ContactError,
    _check_id,
    _create_contact_conn,
    _load_from_conn,
    _update_contact_conn,
    _validate_profile,
    contact_hash,
)
from .segments import _decode_filters, _query_page, validate_filters
from .store import Store

HEADER = ["id", "username", "first_name", "email", "optin", "tags", "fields"]
_MAX_ROWS = 5000
_EXPORT_BATCH = 200
_PROFILE_COLUMNS = ("username", "first_name", "email")
_BAD_CATEGORIES = frozenset(("Cc", "Cf", "Cs", "Zl", "Zp"))


def _needs_formula_guard(value: str) -> bool:
    for ch in value:
        if ch.isspace() or unicodedata.category(ch) in _BAD_CATEGORIES:
            continue
        return ch in "=+-@"
    return False


def _guard_profile_cell(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    if value.startswith("'") or _needs_formula_guard(value):
        return "'" + value
    return value


def _export_row(contact: dict[str, Any]) -> list[str]:
    return [
        contact["id"],
        _guard_profile_cell(contact.get("username")),
        _guard_profile_cell(contact.get("first_name")),
        _guard_profile_cell(contact.get("email")),
        contact["optin"],
        _canonical(contact["tags"]),
        _canonical(contact["fields"]),
    ]


def export_contacts(db: Store, *, filters: dict | None = None,
                    segment: str | None = None) -> str:
    inline = validate_filters(filters) if filters is not None else None
    segment_key = _check_key(segment) if segment is not None else None
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(HEADER)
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
        after: str | None = None
        while True:
            page = _query_page(c, groups, after=after, limit=_EXPORT_BATCH, offset=0)
            if not page:
                break
            for igsid in page:
                loaded = _load_from_conn(c, igsid)
                if loaded is not None:
                    writer.writerow(_export_row(loaded))
            after = page[-1]
    return out.getvalue()


def _reject_json_constant(token: str) -> Any:
    raise ValueError("invalid JSON constant: " + token)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON member")
        out[key] = value
    return out


def _parse_json_cell(cell: str, *, label: str, row_number: int) -> Any:
    try:
        return json.loads(
            cell, object_pairs_hook=_unique_object, parse_constant=_reject_json_constant
        )
    except (TypeError, ValueError, RecursionError):
        raise ContactError(
            "invalid_contact", f"row {row_number}: invalid {label} JSON"
        ) from None


def _parse_row(cells: list[str], row_number: int) -> dict[str, Any]:
    if len(cells) != len(HEADER):
        raise ContactError(
            "invalid_contact", f"row {row_number}: expected {len(HEADER)} columns"
        )
    igsid = _check_id(cells[0])

    profile: dict[str, Any] = {}
    for index, key in enumerate(_PROFILE_COLUMNS, start=1):
        cell = cells[index]
        if cell.startswith("'"):
            cell = cell[1:]
        if cell == "":
            continue
        profile[key] = cell
    optin_cell = cells[4]
    if optin_cell not in ("", "unknown", "in", "out"):
        raise ContactError(
            "invalid_contact", f"row {row_number}: optin must be in, out, unknown or blank"
        )
    if optin_cell in ("in", "out"):
        profile["optin"] = optin_cell
    profile = _validate_profile(profile)

    raw_tags = _parse_json_cell(cells[5], label="tags", row_number=row_number)
    if not isinstance(raw_tags, list):
        raise ContactError("invalid_contact", f"row {row_number}: tags must be a JSON array")
    tags: list[str] = []
    seen_tags: set[str] = set()
    for item in raw_tags:
        if not isinstance(item, str):
            raise ContactError(
                "invalid_contact", f"row {row_number}: tags must contain strings"
            )
        try:
            tag = _check_key(item)
        except ContactError:
            raise ContactError(
                "invalid_contact", f"row {row_number}: invalid tag key"
            ) from None
        if tag in seen_tags:
            raise ContactError(
                "invalid_contact", f"row {row_number}: duplicate tag in tags"
            )
        seen_tags.add(tag)
        tags.append(tag)

    raw_fields = _parse_json_cell(cells[6], label="fields", row_number=row_number)
    if not isinstance(raw_fields, dict):
        raise ContactError(
            "invalid_contact", f"row {row_number}: fields must be a JSON object"
        )
    fields: dict[str, Any] = {}
    for key, value in raw_fields.items():
        try:
            key = _check_key(key)
        except ContactError:
            raise ContactError(
                "invalid_contact", f"row {row_number}: invalid field key"
            ) from None
        if value is None or not isinstance(value, (str, int, float, bool)):
            raise ContactError(
                "invalid_contact", f"row {row_number}: field values must be JSON scalars"
            )
        if isinstance(value, float) and not math.isfinite(value):
            raise ContactError(
                "invalid_contact", f"row {row_number}: field numbers must be finite"
            )
        fields[key] = value

    return {"id": igsid, "profile": profile, "tags": tags, "fields": fields}


def _parse_import(text: object) -> list[dict[str, Any]]:
    if not isinstance(text, str):
        raise ContactError("invalid_contact", "CSV input must be text")
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    try:
        header = next(reader, None)
        if header != HEADER:
            raise ContactError("invalid_contact", "unexpected CSV header")
        for row_number, cells in enumerate(reader, start=2):
            if len(rows) >= _MAX_ROWS:
                raise ContactError(
                    "invalid_contact", "CSV may contain at most 5000 data rows"
                )
            row = _parse_row(cells, row_number)
            if row["id"] in seen_ids:
                raise ContactError(
                    "conflict", f"row {row_number}: duplicate contact id"
                )
            seen_ids.add(row["id"])
            rows.append(row)
    except csv.Error:
        raise ContactError("invalid_contact", "malformed CSV") from None
    return rows


def _validate_import_rows(c, rows: list[dict[str, Any]]) -> set[str]:
    existing: set[str] = set()
    for row in rows:
        igsid = row["id"]
        contact_row = c.execute(
            "SELECT deleted_at FROM contacts WHERE igsid = ?", (igsid,)
        ).fetchone()
        if contact_row is not None:
            if contact_row[0] is not None:
                raise ContactError("not_found", "contact not found")
            existing.add(igsid)
        for tag in row["tags"]:
            if c.execute("SELECT 1 FROM tags WHERE key = ?", (tag,)).fetchone() is None:
                raise ContactError("not_found", "tag not found")
        for key, value in row["fields"].items():
            definition = c.execute(
                "SELECT type, options FROM custom_fields WHERE key = ?", (key,)
            ).fetchone()
            if definition is None:
                raise ContactError("not_found", "field not found")
            field_type = definition[0]
            if not isinstance(field_type, str) or field_type not in _FIELD_TYPES:
                raise ContactError("conflict", "stored field type is invalid")
            options = _decode_options(definition[1], strict=True)
            _validate_field_value(field_type, options, value)
    return existing


def _said_stop(c, igsid: str) -> bool:
    return c.execute(
        "SELECT 1 FROM contact_optins WHERE contact_id = ? AND optin = 'out' "
        "UNION SELECT 1 FROM erased_contacts WHERE id_hash = ? AND opted_out = 1", (igsid, contact_hash(igsid)),
    ).fetchone() is not None


def import_contacts(db: Store, text: str, *, now: float) -> dict[str, Any]:
    rows = _parse_import(text)
    if not rows:
        return {"created": 0, "updated": 0, "skipped_consent": []}
    with db.tx() as c:
        existing = _validate_import_rows(c, rows)
        created = 0
        updated = 0
        skipped: list[str] = []
        for row in rows:
            igsid = row["id"]
            profile = row["profile"]
            if profile.get("optin") == "in" and _said_stop(c, igsid):
                del profile["optin"]
                skipped.append(igsid)
            if igsid in existing:
                _update_contact_conn(c, igsid, profile, now=now)
                updated += 1
            else:
                _create_contact_conn(c, igsid, profile, now=now)
                created += 1
            for tag in row["tags"]:
                set_tag(c, igsid, tag, present=True, now=now)
            for key, value in row["fields"].items():
                set_field(c, igsid, key, value, now=now)
        return {"created": created, "updated": updated, "skipped_consent": skipped}
