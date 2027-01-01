"""REST routes for what is sold in conversations. The notifications of payment services arrive elsewhere: payments.py."""
from __future__ import annotations

from typing import Callable

from . import payments
from .api import APIError, Request, Response, Route, json_ok

PAYMENTS_PATH = "/api/v1/payments"
PRODUCTS_PATH = "/api/v1/payment-products"


def _handler(work: Callable[[Request], object], status: int = 200) -> Callable[[Request], Response]:
    def handle(req: Request) -> Response:
        if req.query:
            raise APIError(422, "invalid_query", "unknown query parameter")
        try:
            return json_ok(work(req), status, headers={"Cache-Control": "no-store"})
        except payments.PaymentError as exc:
            raise APIError(exc.status, exc.code, str(exc), exc.details) from None
    return handle


def _update(req: Request) -> dict:
    body = req.json()
    if not isinstance(body, dict) or body.get("id") != req.params["product_id"]:
        raise payments.PaymentError("invalid_product", "id must match the address", "id")
    return payments.save_product(req.store, body, create=False, now=req.now)


def _delete(req: Request) -> dict:
    if not payments.delete_product(req.store, req.params["product_id"]):
        raise payments.PaymentError("not_found", "product not found", status=404)
    return {"deleted": True}


def _sort_out(req: Request) -> dict:
    if req.json() != {}:
        raise payments.PaymentError("invalid_payment", "expected an empty object")
    return payments.sort_out(req.store, req.params["payment_id"])


def payment_routes(service: payments.Payments) -> tuple[Route, ...]:
    one = PRODUCTS_PATH + "/{product_id}"
    return (
        Route("GET", PAYMENTS_PATH, "read", _handler(lambda req: service.view())),
        Route("GET", PAYMENTS_PATH + "/recent", "operator", _handler(lambda req: service.recent())),
        Route("POST", PAYMENTS_PATH + "/{payment_id}/sorted", "write", _handler(_sort_out), log="settings"),
        Route("GET", PRODUCTS_PATH, "read", _handler(lambda req: payments.list_products(req.store))),
        Route("POST", PRODUCTS_PATH, "write", _handler(
            lambda req: payments.save_product(req.store, req.json(), create=True, now=req.now), 201), log="settings"),
        Route("PUT", one, "write", _handler(_update), log="settings"),
        Route("DELETE", one, "write", _handler(_delete), log="settings"),
    )
