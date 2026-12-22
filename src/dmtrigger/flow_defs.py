"""Flow definitions: drafts and immutable published versions.

Each public write owns one Store transaction. A draft may be unfinished: saving
checks its structure through ``flow_spec.parse_draft`` and every read returns it
with its ``issues``. A stored draft is therefore never safe to run: publishing
puts it through the full ``flow_spec.parse_spec`` and the engine reads only
published versions. Reads decode fresh copies so callers can never mutate stored
state through a returned document. Publishing allocates the next version and
moves ``active_version`` in the same transaction; stopping clears that pointer,
so nothing new can start while runs stay pinned to the version they began with.
Deleting a flow is a soft delete that keeps versions and runs intact while
hiding the definition from reads and preventing future publications/updates.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Callable
from typing import Any

from .flow_spec import ValidationError, dump_spec, parse_draft, parse_spec
from .store import Store

_FLOW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_MAX_OFFSET = (1 << 63) - 1
_MAX_LIMIT = 200

# Before POST /stop existed, the panel stopped a flow by publishing a version without triggers and putting the draft back.
_TRIGGERS = "SELECT json_array_length(v.spec, '$.triggers') FROM flow_versions v WHERE v.flow_id = flow_defs.id"
_STATUS = f"""CASE
 WHEN active_version IS NULL THEN
  CASE WHEN EXISTS (SELECT 1 FROM flow_versions v WHERE v.flow_id = flow_defs.id) THEN 'stopped' ELSE 'draft' END
 WHEN ({_TRIGGERS} AND v.version = active_version) = 0 AND json_array_length(draft, '$.triggers') > 0
  AND ({_TRIGGERS} AND v.version < active_version ORDER BY v.version DESC LIMIT 1) > 0 THEN 'stopped'
 ELSE 'live' END"""
_FLOW_COLUMNS = f"id, name, draft, active_version, created_at, updated_at, {_STATUS} AS status"
Targets = tuple[set[str], set[str]]
_GONE = {"sequence": "this sequence does not exist", "flow_id": "this flow does not exist"}
_VERSION_COLUMNS = "flow_id, version, spec, created_at"


class FlowError(ValueError):
    """Typed flow-definition error with a stable API-safe code and details."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        details: list[dict[str, str]] | None = None,
    ):
        self.code = str(code)
        self.message = str(message) if message is not None else self.code
        self.details = [dict(item) for item in details] if details else []
        # Parser errors use ``errors``; keep the same attribute for validation failures.
        self.errors = self.details
        super().__init__(self.message)


def _check_id(flow_id: object) -> str:
    if not isinstance(flow_id, str) or _FLOW_ID.fullmatch(flow_id) is None:
        raise FlowError("invalid_flow", "invalid flow id")
    return flow_id


def _check_time(now: object) -> float:
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise FlowError("invalid_flow", "now must be a finite Unix timestamp")
    try:
        value = float(now)
    except (OverflowError, ValueError):
        raise FlowError("invalid_flow", "now must be a finite Unix timestamp") from None
    if not math.isfinite(value):
        raise FlowError("invalid_flow", "now must be a finite Unix timestamp")
    return value


def _check_page(limit: object, offset: object) -> tuple[int, int]:
    if type(limit) is not int or not 1 <= limit <= _MAX_LIMIT:
        raise FlowError("invalid_flow", "limit must be between 1 and 200")
    if type(offset) is not int or not 0 <= offset <= _MAX_OFFSET:
        raise FlowError("invalid_flow", "offset must be between 0 and 2**63-1")
    return limit, offset


def _checked(parse: Callable[[object], Any], raw: object) -> Any:
    try:
        return parse(raw)
    except ValidationError as exc:
        raise FlowError("invalid_flow", str(exc), exc.errors) from None


def _issues(draft: object, targets: Targets) -> list[dict[str, Any]]:
    """What is missing in a stored draft. One written by an older release may even be broken: reading it must work."""
    try:
        issues = parse_draft(draft)[1]
    except ValidationError as exc:
        return [{**error, "blocking": True} for error in exc.errors]
    return issues + [{**error, "blocking": True} for error in _dead_ends(draft, targets)]


def _targets(c: sqlite3.Connection) -> Targets:
    """Sequences and flows an action can point to."""
    return ({row[0] for row in c.execute("SELECT key FROM sequences WHERE deleted_at IS NULL")},
            {row[0] for row in c.execute("SELECT id FROM flow_defs WHERE deleted_at IS NULL")})


def _dead_ends(spec: Any, targets: Targets) -> list[dict[str, str]]:
    """Actions of a well-formed document that name a sequence or a flow which does not exist. Empty names are gaps already."""
    sequences, flows = targets
    out = []
    for node_id, node in spec["nodes"].items():
        for index, action in enumerate(node["actions"] if node["type"] == "action" else ()):
            path = f"/nodes/{node_id}/actions/{index}"
            if action["type"] in ("subscribe_sequence", "unsubscribe_sequence"):
                if action["sequence"] and action["sequence"] not in sequences:
                    out.append({"path": f"{path}/sequence", "message": _GONE["sequence"]})
            elif action["type"] == "start_flow" and action["flow_id"] and action["flow_id"] not in flows:
                out.append({"path": f"{path}/flow_id", "message": _GONE["flow_id"]})
    return out


def _decode(raw: object) -> dict[str, Any]:
    return json.loads(raw)  # type: ignore[arg-type]


def _flow_shape(row: Any, targets: Targets) -> dict[str, Any]:
    draft = _decode(row[2])
    return {
        "id": row[0],
        "name": row[1],
        "draft": draft,
        "revision": _revision(row[2]),
        "issues": _issues(draft, targets),
        "status": row[6],
        "active_version": row[3],
        "created_at": row[4],
        "updated_at": row[5],
    }


def _version_shape(row: Any) -> dict[str, Any]:
    return {
        "flow_id": row[0],
        "version": row[1],
        "spec": _decode(row[2]),
        "created_at": row[3],
    }


def _revision(stored: str) -> str:
    """Names the content of a draft: it changes with every real edit and survives publishing and stopping."""
    return hashlib.sha256(stored.encode("utf-8")).hexdigest()[:32]


def _live_row(c: sqlite3.Connection, flow_id: str) -> sqlite3.Row | None:
    return c.execute(
        f"SELECT {_FLOW_COLUMNS} FROM flow_defs WHERE id = ? AND deleted_at IS NULL",
        (flow_id,),
    ).fetchone()


def list_flows(db: Store, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """Return live flows ordered by id, bounded by validated pagination."""
    limit, offset = _check_page(limit, offset)
    with db.tx() as c:
        rows = c.execute(
            f"SELECT {_FLOW_COLUMNS} FROM flow_defs "
            "WHERE deleted_at IS NULL ORDER BY id ASC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        targets = _targets(c)
    return [_flow_shape(row, targets) for row in rows]


def get_flow(db: Store, flow_id: str) -> dict[str, Any]:
    """Return one live flow with its current draft and active version pointer."""
    flow_id = _check_id(flow_id)
    with db.tx() as c:
        row = _live_row(c, flow_id)
        if row is None:
            raise FlowError("not_found", "flow not found")
        return _flow_shape(row, _targets(c))


def save_flow(
    db: Store, spec: dict, *, create: bool, now: float, revision: str | None = None
) -> dict[str, Any]:
    """Create a flow or update a live flow's draft and name. The draft may be unfinished but not broken.

    With `revision` an update succeeds only over that very draft, or when the same content is already stored, which
    makes a repeated request harmless."""
    if type(create) is not bool:
        raise FlowError("invalid_flow", "create must be a boolean")
    timestamp = _check_time(now)
    normalized, _ = _checked(parse_draft, spec)
    flow_id = _check_id(normalized["id"])
    name = normalized["name"]
    encoded = dump_spec(normalized)

    with db.tx() as c:
        if create:
            existing = c.execute(
                "SELECT id FROM flow_defs WHERE id = ?", (flow_id,)
            ).fetchone()
            if existing is not None:
                raise FlowError("already_exists", "flow already exists")
            try:
                c.execute(
                    "INSERT INTO flow_defs "
                    "(id, name, draft, active_version, created_at, updated_at, deleted_at) "
                    "VALUES (?, ?, ?, NULL, ?, ?, NULL)",
                    (flow_id, name, encoded, timestamp, timestamp),
                )
            except sqlite3.IntegrityError:
                raise FlowError("already_exists", "flow already exists") from None
        else:
            row = c.execute(
                "SELECT deleted_at, draft FROM flow_defs WHERE id = ?", (flow_id,)
            ).fetchone()
            if row is None or row[0] is not None:
                raise FlowError("not_found", "flow not found")
            if revision is not None and _revision(row[1]) != revision and row[1] != encoded:
                raise FlowError("conflict", "the draft was changed since this revision")
            cur = c.execute(
                "UPDATE flow_defs SET name = ?, draft = ?, updated_at = ? "
                "WHERE id = ? AND deleted_at IS NULL",
                (name, encoded, timestamp, flow_id),
            )
            if cur.rowcount != 1:
                raise FlowError("not_found", "flow not found")
        row = _live_row(c, flow_id)
        assert row is not None
        return _flow_shape(row, _targets(c))


def delete_flow(db: Store, flow_id: str, *, now: float) -> None:
    """Soft-delete a live flow without cascading to versions or runs."""
    flow_id = _check_id(flow_id)
    timestamp = _check_time(now)
    with db.tx() as c:
        cur = c.execute(
            "UPDATE flow_defs SET deleted_at = ?, updated_at = ? "
            "WHERE id = ? AND deleted_at IS NULL",
            (timestamp, timestamp, flow_id),
        )
        if cur.rowcount != 1:
            raise FlowError("not_found", "flow not found")


def versions(db: Store, flow_id: str) -> list[dict[str, Any]]:
    """Return immutable published versions of a live flow in ascending order."""
    flow_id = _check_id(flow_id)
    with db.tx() as c:
        exists = c.execute(
            "SELECT 1 FROM flow_defs WHERE id = ? AND deleted_at IS NULL",
            (flow_id,),
        ).fetchone()
        if exists is None:
            raise FlowError("not_found", "flow not found")
        rows = c.execute(
            f"SELECT {_VERSION_COLUMNS} FROM flow_versions "
            "WHERE flow_id = ? ORDER BY version ASC",
            (flow_id,),
        ).fetchall()
        return [_version_shape(row) for row in rows]


def publish(db: Store, flow_id: str, *, now: float) -> dict[str, Any]:
    """Atomically snapshot the draft as the next immutable version and activate it.

    This is the gate between a draft and the engine: an unfinished draft, or one that leads to a sequence or a flow
    which does not exist, is refused with everything that is wrong."""
    flow_id = _check_id(flow_id)
    timestamp = _check_time(now)
    with db.tx() as c:
        flow = c.execute(
            "SELECT draft FROM flow_defs WHERE id = ? AND deleted_at IS NULL",
            (flow_id,),
        ).fetchone()
        if flow is None:
            raise FlowError("not_found", "flow not found")
        draft = _decode(flow[0])
        errors = [(issue["path"], issue["message"]) for issue in _issues(draft, _targets(c))
                  if issue["message"] in _GONE.values()]
        try:
            spec = dump_spec(parse_spec(draft))
        except ValidationError as exc:
            errors = [(error["path"], error["message"]) for error in exc.errors] + errors
        if errors:
            refusal = ValidationError(errors)
            raise FlowError("invalid_flow", str(refusal), refusal.errors)
        row = c.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM flow_versions WHERE flow_id = ?",
            (flow_id,),
        ).fetchone()
        assert row is not None
        version = int(row[0])
        c.execute(
            "INSERT INTO flow_versions (flow_id, version, spec, created_at) "
            "VALUES (?, ?, ?, ?)",
            (flow_id, version, spec, timestamp),
        )
        cur = c.execute(
            "UPDATE flow_defs SET active_version = ?, updated_at = ? "
            "WHERE id = ? AND deleted_at IS NULL",
            (version, timestamp, flow_id),
        )
        if cur.rowcount != 1:
            raise FlowError("not_found", "flow not found")
        version_row = c.execute(
            f"SELECT {_VERSION_COLUMNS} FROM flow_versions "
            "WHERE flow_id = ? AND version = ?",
            (flow_id, version),
        ).fetchone()
        assert version_row is not None
        return _version_shape(version_row)


def stop(db: Store, flow_id: str, *, now: float) -> dict[str, Any]:
    """Start no new runs until the next publication. Repeating it changes nothing.

    Runs already going keep their pinned version to the end: messages after a pause, buttons and answers still work."""
    flow_id = _check_id(flow_id)
    timestamp = _check_time(now)
    with db.tx() as c:
        c.execute(
            "UPDATE flow_defs SET active_version = NULL, updated_at = ? "
            "WHERE id = ? AND deleted_at IS NULL AND active_version IS NOT NULL",
            (timestamp, flow_id),
        )
        row = _live_row(c, flow_id)
        if row is None:
            raise FlowError("not_found", "flow not found")
        return _flow_shape(row, _targets(c))
