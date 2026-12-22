"""REST routes of giveaway draws. There is no way to change or delete a draw."""
from __future__ import annotations

from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import MAX_OFFSET, _api_error, _parse_bool_param, _parse_page_param, _reject_unknown_query
from .contacts import ContactError
from .draws import DrawError, draw, get_draw, list_draws, preview
from .inbox import _check_request_id

DRAWS_PATH = "/api/v1/draws"
_LIST_QUERY_KEYS = frozenset(("limit", "offset"))
_PREVIEW_QUERY_KEYS = frozenset(("tag", "exclude_tag", "exclude_previous"))
_BODY_KEYS = frozenset(("tag", "count", "exclude_tag", "exclude_previous", "title"))
_STATUS = {"not_found": 404, "conflict": 409}


def _draw_error(exc: DrawError) -> APIError:
    return APIError(_STATUS.get(exc.code, 422), exc.code, str(exc), exc.details)


def _list(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _LIST_QUERY_KEYS)
        limit = _parse_page_param(req.query.get("limit", "50"), name="limit", minimum=1, maximum=200)
        offset = _parse_page_param(req.query.get("offset", "0"), name="offset", minimum=0, maximum=MAX_OFFSET)
    except ContactError as exc:
        raise _api_error(exc) from None
    draws, total = list_draws(req.store, limit=limit, offset=offset)
    return json_ok(draws, meta={"total": total})


def _preview(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, _PREVIEW_QUERY_KEYS)
        previous = _parse_bool_param(req.query.get("exclude_previous", "true"), name="exclude_previous")
        return json_ok(preview(req.store, req.query.get("tag"), exclude_tag=req.query.get("exclude_tag"),
                               exclude_previous=previous))
    except ContactError as exc:
        raise _api_error(exc) from None
    except DrawError as exc:
        raise _draw_error(exc) from None


def _create(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, frozenset())
        request_id = _check_request_id(req.headers.get("Idempotency-Key"))
        body = req.json()
        if not isinstance(body, dict) or not _BODY_KEYS >= body.keys() >= {"tag", "count"}:
            raise DrawError("invalid_draw", "expected tag, count and optionally exclude_tag, exclude_previous, title")
        made = draw(req.store, body["tag"], body["count"], exclude_tag=body.get("exclude_tag"),
                    exclude_previous=body.get("exclude_previous", True), title=body.get("title"),
                    now=req.now, request_id=request_id)
        return json_ok(made, status=201)
    except ContactError as exc:
        raise _api_error(exc) from None
    except DrawError as exc:
        raise _draw_error(exc) from None


def _get(req: Request) -> Response:
    try:
        _reject_unknown_query(req.query, frozenset())
        draw_id = _parse_page_param(req.params["draw_id"], name="draw_id", minimum=1, maximum=MAX_OFFSET)
        return json_ok(get_draw(req.store, draw_id, now=req.now))
    except ContactError as exc:
        raise _api_error(exc) from None
    except DrawError as exc:
        raise _draw_error(exc) from None


def draw_routes() -> tuple[Route, ...]:
    return (
        Route("GET", DRAWS_PATH, "read", _list),
        Route("POST", DRAWS_PATH, "write", _create),
        Route("GET", DRAWS_PATH + "/preview", "read", _preview),
        Route("GET", DRAWS_PATH + "/{draw_id}", "read", _get),
    )
