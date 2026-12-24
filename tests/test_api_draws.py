"""REST routes of the draws."""
from __future__ import annotations

import json

from test_api_contacts import auth, request, running, token
from test_draws import PEOPLE, db  # noqa: F401  (fixture)

from dmtrigger.api_draws import draw_routes
from dmtrigger.api_tokens import create_token


def call(port, tok, method, target, body=None, key=None):
    headers = {**auth(tok), **({"Idempotency-Key": key} if key else {})}
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    status, _, data = request(port, method, target, headers=headers, body=payload)
    return status, json.loads(data)


def serve(db, monkeypatch):
    import test_api_contacts

    monkeypatch.setattr(test_api_contacts, "contact_routes", draw_routes)
    return running(db)


def test_draw_read_and_repeat(db, monkeypatch):  # noqa: F811
    writer = token(db, "writer", ("read", "write"))
    with serve(db, monkeypatch) as (port, _):
        status, answer = call(port, writer, "GET", "/api/v1/draws/preview?tag=giveaway")
        assert (status, answer["data"]) == (200, {"participants": 6, "excluded": 0, "web_visitors": 0})
        body = {"tag": "giveaway", "count": 2, "title": "Spring"}
        status, made = call(port, writer, "POST", "/api/v1/draws", body, key="k1")
        assert status == 201 and len(made["data"]["winners"]) == 2
        assert set(made["data"]["winners"][0]) == {
            "place", "id", "username", "first_name", "opted_out", "window_open"}
        status, again = call(port, writer, "POST", "/api/v1/draws", body, key="k1")
        assert status == 201 and again["data"] == made["data"]
        assert call(port, writer, "POST", "/api/v1/draws", {**body, "count": 1}, key="k1")[0] == 409
        status, listed = call(port, writer, "GET", "/api/v1/draws?limit=1")
        assert (status, listed["meta"], listed["data"][0]["title"]) == (200, {"total": 1}, "Spring")
        status, one = call(port, writer, "GET", f"/api/v1/draws/{made['data']['id']}")
        assert one["data"]["winners"] == made["data"]["winners"]
        assert call(port, writer, "GET", "/api/v1/draws/999")[0] == 404
        for method in ("PUT", "PATCH", "DELETE"):
            assert call(port, writer, method, f"/api/v1/draws/{made['data']['id']}")[0] == 405


def test_refusals(db, monkeypatch):  # noqa: F811
    writer = token(db, "writer", ("read", "write"))
    reader = create_token(db, "reader", ["read"], now=10.0)
    body = {"tag": "giveaway", "count": 1}
    with serve(db, monkeypatch) as (port, _):
        assert call(port, reader, "POST", "/api/v1/draws", body, key="k")[0] == 403
        assert call(port, writer, "POST", "/api/v1/draws", body)[0] == 422             # without the key
        assert call(port, writer, "POST", "/api/v1/draws", {**body, "seed": 1}, key="k")[0] == 422
        status, answer = call(port, writer, "POST", "/api/v1/draws", {**body, "count": len(PEOPLE) + 1}, key="k")
        assert (status, answer["error"]["code"]) == (422, "not_enough_participants")
        assert answer["error"]["details"][0]["message"] == str(len(PEOPLE))
        assert call(port, reader, "GET", "/api/v1/draws")[1]["meta"] == {"total": 0}
