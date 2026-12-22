from __future__ import annotations

import pytest

from dmtrigger import cli, knowledge
from dmtrigger.api_knowledge import KNOWLEDGE_PATH as PATH, knowledge_routes
from dmtrigger.contacts import create_contact
from dmtrigger.erasure import erase_account, erase_contact
from test_api_saved_replies import db, running as _running      # noqa: F401  the database and the HTTP server


@pytest.fixture
def running(monkeypatch):
    monkeypatch.setattr("test_api_saved_replies.saved_reply_routes", knowledge_routes)
    return _running


def text(title="Delivery", body="Two days."):
    return {"title": title, "body": body}


def test_create_list_update_delete(db, running):
    with running(db) as call:
        status, made = call("POST", payload=text("  Доставка ", "Два дня.\r\n\r\nПо Москве."), target=PATH)
        first = made["data"]
        assert status == 201 and first == {"id": first["id"], "title": "Доставка", "body": "Два дня.\n\nПо Москве.",
                                           "updated_at": 1000.0}
        call("POST", payload=text("адрес"), target=PATH)
        assert [row["title"] for row in call("GET", PATH)[1]["data"]] == ["адрес", "Доставка"]
        item = f"{PATH}/{first['id']}"
        assert call("PATCH", item, {"body": "Три дня."})[1]["data"] == {**first, "body": "Три дня."}
        assert call("DELETE", item) == (200, {"ok": True, "data": {"deleted": True}})
        assert call("DELETE", item)[0] == call("PATCH", item, {"body": "x"})[0] == call("DELETE", PATH + "/x")[0] == 404


@pytest.mark.parametrize("payload,path", [
    ([], ""), ({}, "/title"), (text(title=" "), "/title"), (text(title="a" * 121), "/title"),
    (text(title="a\nb"), "/title"),
    (text(body=""), "/body"), (text(body="a" * 10_001), "/body"), (text(body="a\x00"), "/body"),
    (text(body=5), "/body"),
    (text(body="\u202e"), "/body"), ({**text(), "id": 5}, "/id")])
def test_bad_texts(db, running, payload, path):
    with running(db) as call:
        status, answer = call("POST", PATH, payload)
        error = answer["error"]
        assert (status, error["code"], error["details"][0]["path"]) == (422, "invalid_knowledge", path)


def test_limits_scopes_and_query(db, running):
    with running(db) as call:
        assert call("POST", PATH, text(body="ы" * 10_000))[0] == 201
        assert call("GET", PATH + "?a=1")[0] == 422
    with db.tx() as c:
        c.executemany("INSERT INTO knowledge (title, body, updated_at) VALUES ('t', 'b', 1)", [()] * 199)
    with running(db) as call:
        assert call("POST", PATH, text())[0] == 422
    with running(db, scopes=("read",)) as call:
        assert call("GET", PATH)[0] == 200 and call("POST", PATH, text())[0] == 403


def test_texts_survive_erasing_people(db):
    knowledge.create_text(db, text(), now=1)
    create_contact(db, "1001", {}, now=1)
    erase_contact(db, "1001", now=2)
    erase_account(db, now=3)
    assert len(knowledge.list_texts(db)) == 1


def test_routes_are_mounted():
    assert {(r.method, r.path) for r in knowledge_routes()} <= {(r.method, r.path) for r in cli._control_routes()}
