"""Read-only status of published flow runs."""
from __future__ import annotations

from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import DEFAULT_LIMIT, MAX_OFFSET, _parse_page_param, _reject_unknown_query
from .contacts import ContactError, _check_id
from .flow_runs import _check_flow_id

_COLUMNS = ("id, flow_id, (SELECT name FROM flow_defs d WHERE d.id = flow_id) AS flow_name, flow_version, contact_id, "
            "state, current_node, steps, next_due_at, error, created_at, updated_at")
_FILTERS = ("flow_id", "contact_id", "state")
_STATES = frozenset({"running", "waiting", "delayed", "paused", "done", "failed", "cancelled"})


def list_runs(store, *, limit: int, offset: int = 0, filters=None) -> list[dict]:
    filters = filters or {}
    keys = [key for key in _FILTERS if key in filters]
    where = " WHERE " + " AND ".join(f"{key}=?" for key in keys) if keys else ""
    rows = store.q(f"SELECT {_COLUMNS} FROM flow_runs{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                   (*(filters[key] for key in keys), limit, offset))
    return [dict(row) for row in rows]


def _list_runs(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, frozenset(("limit", "offset", *_FILTERS)))
        limit = _parse_page_param(req.query.get("limit", str(DEFAULT_LIMIT)),
                                  name="limit", minimum=1, maximum=200)
        offset = _parse_page_param(req.query.get("offset", "0"), name="offset",
                                   minimum=0, maximum=MAX_OFFSET)
        if "flow_id" in req.query:
            _check_flow_id(req.query["flow_id"])
        if "contact_id" in req.query:
            _check_id(req.query["contact_id"])
        if "state" in req.query and req.query["state"] not in _STATES:
            raise ContactError("invalid_query", "Invalid run state")
    except ContactError as exc:
        raise APIError(400, "invalid_query", str(exc)) from None
    return json_ok(list_runs(req.store, limit=limit, offset=offset, filters=req.query))


def _get_run(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, frozenset())
        run_id = _parse_page_param(req.params["run_id"], name="run_id", minimum=1, maximum=MAX_OFFSET)
    except ContactError as exc:
        raise APIError(400, "invalid_request", str(exc)) from None
    row = req.store.q1(f"SELECT {_COLUMNS} FROM flow_runs WHERE id=?", (run_id,))
    if row is None:
        raise APIError(404, "not_found", "Run not found")
    return json_ok(dict(row))


def run_routes() -> tuple[Route, ...]:
    return (Route("GET", "/api/v1/runs", "read", _list_runs),
            Route("GET", "/api/v1/runs/{run_id}", "read", _get_run))
