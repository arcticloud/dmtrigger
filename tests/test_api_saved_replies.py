from __future__ import annotations

import contextlib
import http.client
import json
import threading

import pytest

from dmtrigger import cli
from dmtrigger.api import make_server
from dmtrigger.api_saved_replies import saved_reply_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.contacts import create_contact
from dmtrigger.erasure import erase_account, erase_contact
from dmtrigger.store import Store

PATH = "/api/v1/saved-replies"


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "saved_replies.db")
    try:
        yield database
    finally:
        database.close()


@contextlib.contextmanager
def running(db, scopes=("write",)):
    srv = make_server("127.0.0.1", 0, store=db, wake=lambda: None, origins=(), clock=lambda: 1000.0,
                      routes=saved_reply_routes())
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    token = create_token(db, "test-" + "-".join(scopes), list(scopes), now=10.0)["token"]

    def call(method, target=PATH, payload=None, raw=None):
        body = raw if raw is not None else None if payload is None else json.dumps(payload).encode()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        try:
            conn.request(method, target, body=body,
                         headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    try:
        yield call
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def reply(title="Price", body="Our prices"):
    return {"title": title, "body": body}


def test_create_list_update_delete(db):
    with running(db) as call:
        assert call("GET") == (200, {"ok": True, "data": []})
        status, made = call("POST", payload=reply("  Цена ", "Привет, {{first_name}}!\r\nВот цены."))
        assert status == 201
        first = made["data"]
        assert first == {"id": first["id"], "title": "Цена", "body": "Привет, {{first_name}}!\nВот цены.",
                         "updated_at": 1000.0}
        call("POST", payload=reply("адрес"))
        call("POST", payload=reply("Бонус"))
        assert [r["title"] for r in call("GET")[1]["data"]] == ["адрес", "Бонус", "Цена"]
        item = f"{PATH}/{first['id']}"
        status, changed = call("PATCH", item, {"body": "Новые цены"})
        assert (status, changed["data"]["title"], changed["data"]["body"]) == (200, "Цена", "Новые цены")
        # Renaming itself to another case is not a conflict.
        assert call("PATCH", item, {"title": "ЦЕНА"})[1]["data"]["title"] == "ЦЕНА"
        assert call("DELETE", item) == (200, {"ok": True, "data": {"deleted": True}})
        assert call("DELETE", item)[0] == 404


def test_body_limit_counts_bytes(db):
    with running(db) as call:
        assert call("POST", payload=reply("latin", "a" * 1000))[0] == 201
        assert call("POST", payload=reply("cyrillic", "я" * 500))[0] == 201
        for body in ("a" * 1001, "я" * 500 + "a", "😀" * 251):
            status, answer = call("POST", payload=reply("over", body))
            assert status == 422
            assert answer["error"]["details"][0]["path"] == "/body"


def test_title_limits_and_control_characters(db):
    with running(db) as call:
        assert call("POST", payload=reply("я" * 60))[0] == 201
        bad = [("title", reply(title)) for title in ("", "   ", "я" * 61, "a\nb", "a\tb", "a‮b", 5)]
        bad += [("body", reply("ok", body)) for body in ("", " \n ", "a\tb", "a\x00b", None, "\ud800")]
        for field, payload in bad:
            status, answer = call("POST", payload=payload)
            assert status == 422, payload
            assert answer["error"]["details"][0]["path"] == "/" + field


def test_duplicate_title_in_another_case(db):
    with running(db) as call:
        call("POST", payload=reply("Доставка"))
        other = call("POST", payload=reply("Оплата"))[1]["data"]
        for status, answer in (call("POST", payload=reply(" ДОСТАВКА ")),
                               call("PATCH", f"{PATH}/{other['id']}", {"title": "доставка"})):
            assert (status, answer["error"]["code"]) == (409, "conflict")


def test_unknown_id_fields_and_shapes(db):
    with running(db) as call:
        made = call("POST", payload=reply())[1]["data"]
        for target in (PATH + "/999", PATH + "/abc", PATH + "/0", PATH + "/" + "9" * 30):
            assert call("PATCH", target, {"body": "x"})[0] == 404
            assert call("DELETE", target)[0] == 404
        item = f"{PATH}/{made['id']}"
        for method, target, payload in (("POST", PATH, {**reply("b"), "extra": 1}), ("POST", PATH, {"title": "b"}),
                                        ("POST", PATH, []), ("PATCH", item, {"id": 3}), ("PATCH", item, {})):
            assert call(method, target, payload)[0] == 422, payload
        assert call("GET", PATH + "?limit=1")[0] == 422
        assert call("POST", raw=b"{")[0] == 400


def test_at_most_200(db):
    with running(db) as call:
        with db.tx() as c:
            c.executemany("INSERT INTO saved_replies (title, body, updated_at) VALUES (?, 'x', 1)",
                          [(f"r{i}",) for i in range(200)])
        assert call("POST", payload=reply())[0] == 422


def test_read_scope_cannot_write(db):
    with running(db) as call:
        made = call("POST", payload=reply())[1]["data"]
    with running(db, ("read",)) as call:
        assert call("GET")[0] == 200
        assert call("POST", payload=reply("b"))[0] == 403
        assert call("PATCH", f"{PATH}/{made['id']}", {"body": "y"})[0] == 403
        assert call("DELETE", f"{PATH}/{made['id']}")[0] == 403


def test_replies_survive_erasure(db):
    with running(db) as call:
        call("POST", payload=reply())
    create_contact(db, "123", {"first_name": "Ann"}, now=1.0)
    erase_contact(db, "123", now=2.0)
    erase_account(db, now=3.0)
    assert db.q1("SELECT COUNT(*) FROM saved_replies")[0] == 1


def test_cli_mounts_saved_reply_routes():
    assert {(r.method, r.path) for r in saved_reply_routes()} <= {(r.method, r.path) for r in cli._control_routes()}
