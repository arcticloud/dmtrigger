"""Authenticated REST routes for FlowSpec drafts and published versions.

Routes are injected through ``dmtrigger.api.make_server(..., routes=flow_routes())``
and delegate persistence to ``flow_defs``. Reads require ``read``; every
mutation requires ``write``. List pagination reuses the bounded ASCII decimal
page parser from ``api_contacts``; all other routes reject query parameters,
and delete/publish/stop reject request bodies because they take no input.
"""
from __future__ import annotations

from . import analytics, booking, flow_library, hours, links, payments, variants
from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import (
    DEFAULT_LIMIT,
    DEFAULT_OFFSET,
    MAX_OFFSET,
    _header_values,
    _parse_page_param,
    _reject_unknown_query,
)
from .api_observability import DEFAULT_WINDOW_SECONDS, period_from_query
from .contacts import ContactError
from .flow_defs import (
    FlowError,
    delete_flow,
    get_flow,
    list_flows,
    publish,
    save_flow,
    stop,
    versions,
)
from .flow_share import without_requests
from .flow_spec import ValidationError
from .runtime import simulate

FLOWS_PATH = "/api/v1/flows"
FLOW_PATH = "/api/v1/flows/{flow_id}"
STATS_PATH = "/api/v1/flows/{flow_id}/stats"
VARIANTS_PATH = "/api/v1/flows/{flow_id}/variants/{node_id}"
VERSIONS_PATH = "/api/v1/flows/{flow_id}/versions"
PUBLISH_PATH = "/api/v1/flows/{flow_id}/publish"
STOP_PATH = "/api/v1/flows/{flow_id}/stop"
SIMULATE_FLOW_PATH = "/api/v1/flows/{flow_id}/simulate"
SIMULATE_DRAFT_PATH = "/api/v1/flows/simulate"

TEMPLATES_PATH = "/api/v1/flow-templates"
TEMPLATE_PATH = "/api/v1/flow-templates/{template_id}"

_LIST_QUERY_KEYS = frozenset(("limit", "offset"))
_STATS_QUERY_KEYS = frozenset(("from", "to"))
_VARIANTS_QUERY_KEYS = _STATS_QUERY_KEYS | {"goal"}
_NO_QUERY_KEYS: frozenset[str] = frozenset()
_STATUS_BY_CODE = {
    "not_found": 404,
    "already_exists": 409,
    "conflict": 409,
    "invalid_flow": 422,
}


def _api_error(exc: FlowError) -> APIError:
    code = exc.code if exc.code in _STATUS_BY_CODE else "invalid_flow"
    status = _STATUS_BY_CODE[code]
    message = exc.message or "Invalid flow request"
    return APIError(status, code, message, exc.details)


def _invalid_flow(exc: ContactError) -> FlowError:
    message = str(exc) if str(exc) else "Invalid flow request"
    return FlowError("invalid_flow", message)


def _check_query(req: Request, allowed: frozenset[str]) -> None:
    try:
        _reject_unknown_query(req.query, allowed)
    except ContactError as exc:
        raise _invalid_flow(exc) from None


def _check_no_body(req: Request) -> None:
    if req.body:
        raise FlowError("invalid_flow", "request body must be empty")


def _page_from_query(req: Request) -> tuple[int, int]:
    _check_query(req, _LIST_QUERY_KEYS)
    try:
        limit = (
            _parse_page_param(req.query["limit"], name="limit", minimum=1, maximum=200)
            if "limit" in req.query
            else DEFAULT_LIMIT
        )
        offset = (
            _parse_page_param(req.query["offset"], name="offset", minimum=0, maximum=MAX_OFFSET)
            if "offset" in req.query
            else DEFAULT_OFFSET
        )
    except ContactError as exc:
        raise _invalid_flow(exc) from None
    return limit, offset


def _visible(req: Request, item: dict) -> dict:
    """A flow or a version as this key may see it: requests in full only for those who could change them."""
    if req.caller is not None and req.caller["role"] in ("editor", "owner"):
        return item
    return {**item, **{key: without_requests(item[key]) for key in ("draft", "spec") if key in item}}


def _list_flows(req: Request) -> Response:
    try:
        limit, offset = _page_from_query(req)
        flows = list_flows(req.store, limit=limit, offset=offset)
        stats = analytics.flow_totals(
            req.store, [flow["id"] for flow in flows],
            since=req.now - DEFAULT_WINDOW_SECONDS, until=req.now,
        )
        return json_ok([{**_visible(req, flow), "stats": stats[flow["id"]]} for flow in flows])
    except FlowError as exc:
        raise _api_error(exc) from None


def _flow_stats(req: Request) -> Response:
    try:
        _check_query(req, _STATS_QUERY_KEYS)
        flow_id = req.params["flow_id"]
        get_flow(req.store, flow_id)
        try:
            since, until = period_from_query(req)
            return json_ok(analytics.flow_stats(req.store, flow_id, since=since, until=until))
        except ContactError as exc:
            raise _invalid_flow(exc) from None
    except FlowError as exc:
        raise _api_error(exc) from None


def _flow_variants(req: Request) -> Response:
    """The branches of one random split side by side."""
    try:
        _check_query(req, _VARIANTS_QUERY_KEYS)
        flow = get_flow(req.store, req.params["flow_id"])
        try:
            since, until = period_from_query(req)
            found = variants.compare(req.store, flow, req.params["node_id"], req.query.get("goal"),
                                     since=since, until=until)
        except ContactError as exc:
            raise _invalid_flow(exc) from None
        if found is None:
            raise FlowError("not_found", "the flow has no such random split")
        return json_ok(found)
    except FlowError as exc:
        raise _api_error(exc) from None


def _create_flow(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        flow = save_flow(req.store, req.json(), create=True, now=req.now)
        return json_ok(flow, status=201)
    except FlowError as exc:
        raise _api_error(exc) from None


def _get_flow(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        flow = get_flow(req.store, req.params["flow_id"])
        return json_ok(_visible(req, flow))
    except FlowError as exc:
        raise _api_error(exc) from None


def _expected_revision(req: Request) -> str | None:
    """The revision in If-Match, bare or quoted like an ETag. Without the header, or with `*`, any draft is replaced."""
    values = _header_values(req.headers, "If-Match")
    if len(values) > 1:
        raise FlowError("invalid_flow", "If-Match must be provided once")
    value = values[0].strip() if values else "*"
    return None if value == "*" else value.strip('"')


def _update_flow(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        payload = req.json()
        flow_id = req.params["flow_id"]
        if isinstance(payload, dict) and "id" in payload and payload["id"] != flow_id:
            raise FlowError(
                "invalid_flow",
                "body id must match URL flow id",
                [{"path": "/id", "message": "must match URL flow id"}],
            )
        flow = save_flow(req.store, payload, create=False, now=req.now, revision=_expected_revision(req))
        return json_ok(flow)
    except FlowError as exc:
        raise _api_error(exc) from None


def _delete_flow(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        delete_flow(req.store, req.params["flow_id"], now=req.now)
        return json_ok({"deleted": True})
    except FlowError as exc:
        raise _api_error(exc) from None


def _versions(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        return json_ok([_visible(req, item) for item in versions(req.store, req.params["flow_id"])])
    except FlowError as exc:
        raise _api_error(exc) from None


def _publish_flow(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        version = publish(req.store, req.params["flow_id"], now=req.now)
        return json_ok(version, status=201)
    except FlowError as exc:
        raise _api_error(exc) from None


def _stop_flow(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        _check_no_body(req)
        return json_ok(stop(req.store, req.params["flow_id"], now=req.now))
    except FlowError as exc:
        raise _api_error(exc) from None


def _simulate(req: Request, spec: object, inputs: object) -> dict:
    """With what this account has set up: working hours, counted links, services, the times that are taken and products."""
    now = inputs.get("now", 0) if isinstance(inputs, dict) else 0
    if type(now) not in (int, float):
        now = 0                                     # simulate() names the mistake
    elif not -booking.LATEST < now < booking.LATEST:
        raise ValidationError([("/now", "now must be a Unix timestamp before the year 3000")])
    with req.store.tx() as c:
        desk = booking.load_desk(c, now=now)
    return simulate(spec, inputs, schedule=req.store.get_state(hours.STATE_KEY),
                    tracking=req.store.get_state(links.STATE_KEY),
                    products=payments.example_links(req.store), desk=desk)


def _simulate_flow(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        flow = get_flow(req.store, req.params["flow_id"])
        return json_ok(_simulate(req, flow["draft"], req.json() if req.body else {}))
    except ValidationError as exc:
        raise APIError(422, "invalid_flow", str(exc), exc.errors) from None
    except FlowError as exc:
        raise _api_error(exc) from None


def _simulate_draft(req: Request) -> Response:
    try:
        _check_query(req, _NO_QUERY_KEYS)
        payload = req.json()
        if not isinstance(payload, dict) or "spec" not in payload or payload.keys() - {"spec", "inputs"}:
            raise FlowError("invalid_flow", "request must contain spec and optional inputs")
        return json_ok(_simulate(req, payload["spec"], payload.get("inputs", {})))
    except ValidationError as exc:
        raise APIError(422, "invalid_flow", str(exc), exc.errors) from None
    except FlowError as exc:
        raise _api_error(exc) from None


def _templates(req: Request) -> Response:
    """Ready flows to choose from. `spec` is a short preview with one greeting."""
    try:
        _check_query(req, frozenset(("lang",)))
        lang = req.query.get("lang", "en")
        return json_ok([{**item, "spec": flow_library.build(item["id"], lang=lang, greetings=1)["spec"]}
                        for item in flow_library.catalogue(lang)])
    except flow_library.LibraryError as exc:
        raise APIError(422, "invalid_flow", str(exc)) from None
    except FlowError as exc:
        raise _api_error(exc) from None


def _build_template(req: Request) -> Response:
    """A complete flow from a template. Nothing is saved: send `spec` to POST /flows."""
    try:
        _check_query(req, _NO_QUERY_KEYS)
        payload = req.json() if req.body else {}
        if not isinstance(payload, dict) or payload.keys() - {"lang", "params", "id", "name", "greetings"}:
            raise FlowError("invalid_flow", "allowed keys: lang, params, id, name, greetings")
        template_id = req.params["template_id"]
        if template_id not in flow_library.ids():
            raise FlowError("not_found", "unknown template")
        for key in ("lang", "id", "name"):
            if key in payload and not isinstance(payload[key], str):
                raise FlowError("invalid_flow", f"{key} must be a string")
        return json_ok(flow_library.build(
            template_id, lang=payload.get("lang", "en"), params=payload.get("params"), flow_id=payload.get("id"),
            name=payload.get("name"), greetings=payload.get("greetings", flow_library.GREETINGS)))
    except flow_library.LibraryError as exc:
        raise APIError(422, "invalid_flow", str(exc)) from None
    except FlowError as exc:
        raise _api_error(exc) from None


def flow_routes() -> tuple[Route, ...]:
    """Return authenticated FlowSpec draft, publication and simulation routes."""
    return (
        Route("GET", FLOWS_PATH, "read", _list_flows),
        Route("POST", FLOWS_PATH, "write", _create_flow),
        Route("GET", FLOW_PATH, "read", _get_flow),
        Route("PUT", FLOW_PATH, "write", _update_flow),
        Route("DELETE", FLOW_PATH, "write", _delete_flow),
        Route("GET", STATS_PATH, "read", _flow_stats),
        Route("GET", VARIANTS_PATH, "read", _flow_variants),
        Route("GET", VERSIONS_PATH, "read", _versions),
        Route("POST", PUBLISH_PATH, "write", _publish_flow),
        Route("POST", STOP_PATH, "write", _stop_flow),
        Route("POST", SIMULATE_FLOW_PATH, "read", _simulate_flow),
        Route("POST", SIMULATE_DRAFT_PATH, "read", _simulate_draft),
        Route("GET", TEMPLATES_PATH, "read", _templates),
        Route("POST", TEMPLATE_PATH, "read", _build_template),
    )
