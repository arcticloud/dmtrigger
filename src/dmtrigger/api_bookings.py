"""REST routes for services a person can book, for the bookings and for the calendar address."""
from __future__ import annotations

from typing import Any, Callable

from . import booking, booking_feed
from .api import APIError, Request, Response, Route, json_ok
from .api_contacts import MAX_OFFSET, _api_error, _parse_page_param, _reject_unknown_query
from .contacts import ContactError
from .flow_spec import ValidationError

SERVICES_PATH = "/api/v1/booking-services"
BOOKINGS_PATH = "/api/v1/bookings"
FEED_PATH = BOOKINGS_PATH + "/feed"
DAY = 86400
_LIST_QUERY = frozenset(("from", "to", "service", "state", "order", "limit", "offset"))


def _handler(work: Callable[[Request], Response], query: frozenset[str] = frozenset()) -> Callable[[Request], Response]:
    def handle(req: Request) -> Response:
        try:
            _reject_unknown_query(req.query, query)
            return work(req)
        except ContactError as exc:
            raise _api_error(exc) from None
        except ValidationError as exc:
            raise APIError(422, "invalid_service", "The service is not valid", exc.errors) from None
        except booking.BookingError as exc:
            raise APIError(exc.status, exc.code, str(exc), exc.details) from None
    return handle


def _number(req: Request, name: str, default: float) -> int:
    return _parse_page_param(req.query.get(name, str(int(default))), name=name, minimum=0, maximum=MAX_OFFSET)


def _services(req: Request) -> Response:
    # Bookings outlive their service, and the panel shows them as long as there are any.
    kept = req.store.q1("SELECT EXISTS(SELECT 1 FROM bookings)")[0]
    return json_ok(booking.list_services(req.store, now=req.now), meta={"has_bookings": bool(kept)})


def _create_service(req: Request) -> Response:
    return json_ok(booking.create_service(req.store, req.json(), now=req.now), status=201)


def _update_service(req: Request) -> Response:
    return json_ok(booking.update_service(req.store, req.params["service_id"], req.json(), now=req.now))


def _delete_service(req: Request) -> Response:
    booking.delete_service(req.store, req.params["service_id"], now=req.now)
    return json_ok({"deleted": True})


def _list(req: Request) -> Response:
    state = req.query.get("state")
    if state is not None and not set(state.split(",")) <= set(booking.STATES):
        raise APIError(422, "invalid_query", f"state must be one or several of {', '.join(booking.STATES)}")
    order = req.query.get("order", "asc")
    if order not in ("asc", "desc"):
        raise APIError(422, "invalid_query", "order must be asc or desc")
    since = _number(req, "from", req.now - DAY)
    rows, total = booking.list_bookings(
        req.store, now=req.now, since=since, until=_number(req, "to", since + 32 * DAY), state=state,
        limit=_parse_page_param(req.query.get("limit", "200"), name="limit", minimum=1, maximum=200),
        offset=_number(req, "offset", 0), service=req.query.get("service"), newest=order == "desc")
    return json_ok(rows, meta={"total": total})


def _create(req: Request) -> Response:
    return json_ok(booking.create_booking(req.store, req.json(), now=req.now), status=201)


def _decide(state: str) -> Callable[[Request], Response]:
    def work(req: Request) -> Response:
        booking_id = _parse_page_param(req.params["booking_id"], name="booking_id", minimum=1, maximum=MAX_OFFSET)
        out: dict[str, Any] = booking.decide(req.store, booking_id, state, now=req.now)
        req.wake()
        return json_ok(out)
    return work


def booking_routes(public_url: str = "") -> tuple[Route, ...]:
    def feed(change: Callable[[Any], None] | None = None) -> Callable[[Request], Response]:
        def work(req: Request) -> Response:
            if change is not None:
                change(req.store)
            return json_ok(booking_feed.view(req.store, public_url), headers={"Cache-Control": "no-store"})
        return _handler(work)

    return (
        Route("GET", SERVICES_PATH, "read", _handler(_services)),
        Route("POST", SERVICES_PATH, "write", _handler(_create_service), log="settings"),
        Route("PUT", SERVICES_PATH + "/{service_id}", "write", _handler(_update_service), log="settings"),
        Route("DELETE", SERVICES_PATH + "/{service_id}", "write", _handler(_delete_service), log="settings"),
        Route("GET", BOOKINGS_PATH, "read", _handler(_list, _LIST_QUERY)),
        Route("POST", BOOKINGS_PATH, "operator", _handler(_create)),
        Route("POST", BOOKINGS_PATH + "/{booking_id}/confirm", "operator", _handler(_decide("confirmed"))),
        Route("POST", BOOKINGS_PATH + "/{booking_id}/cancel", "operator", _handler(_decide("cancelled"))),
        Route("GET", FEED_PATH, "write", feed()),         # the address opens the calendar to whoever has it
        Route("POST", FEED_PATH, "write", feed(booking_feed.replace), log="settings"),
        Route("DELETE", FEED_PATH, "write", feed(booking_feed.turn_off), log="settings"),
    )
