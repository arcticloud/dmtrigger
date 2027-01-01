"""REST routes that turn a flow into a file and a file into a new draft. The format lives in `flow_share`."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from . import flow_share
from .api import APIError, Request, Response, Route, json_ok
from .flow_defs import FlowError, get_flow, save_flow, versions
from .flow_spec import ValidationError

EXPORT_PATH = "/api/v1/flows/{flow_id}/export"
IMPORT_PATH = "/api/v1/flows/import"
_VERSION = re.compile(r"[1-9][0-9]{0,8}")


def _spec(req: Request) -> dict:
    """The current draft, or the published version named in the query."""
    flow_id, wanted = req.params["flow_id"], req.query.get("version")
    if wanted is None:
        return get_flow(req.store, flow_id)["draft"]
    if not _VERSION.fullmatch(wanted):
        raise APIError(422, "invalid_query", "version must be a positive integer")
    for item in versions(req.store, flow_id):
        if item["version"] == int(wanted):
            return item["spec"]
    raise FlowError("not_found", "version not found")


def flow_share_routes(messenger: Callable[[], Mapping[str, Any]] | None = None) -> tuple[Route, ...]:
    """`messenger` answers like `GET /channel`; without it the server is taken for Instagram."""
    about = messenger or (lambda: {})

    def handler(work: Callable[[Request], Response], query: frozenset[str]) -> Callable[[Request], Response]:
        def handle(req: Request) -> Response:
            if req.query.keys() - query:
                raise APIError(422, "invalid_query", "unknown query parameter")
            try:
                return work(req)
            except ValidationError as exc:
                raise APIError(422, "invalid_flow", str(exc), exc.errors) from None
            except FlowError as exc:
                status = {"not_found": 404, "already_exists": 409}.get(exc.code, 422)
                raise APIError(status, exc.code, exc.message, exc.details) from None
        return handle

    def export(req: Request) -> Response:
        return json_ok(flow_share.export_flow(_spec(req), channel=about().get("channel", "instagram")))

    def import_(req: Request) -> Response:
        spec, needs = flow_share.import_flow(
            req.json(), messenger=about(),
            tags={row["key"] for row in req.store.q("SELECT key FROM tags")},
            fields={row["key"] for row in req.store.q("SELECT key FROM custom_fields")})
        return json_ok({"flow": save_flow(req.store, spec, create=True, now=req.now), "needs": needs}, status=201)

    return (Route("GET", EXPORT_PATH, "read", handler(export, frozenset(("version",)))),
            Route("POST", IMPORT_PATH, "write", handler(import_, frozenset()), log="flow.import"))
