from __future__ import annotations

import contextlib
import csv
import http.client
import io
import json
import threading
from urllib.parse import quote

import pytest

from dmtrigger.api import make_server
from dmtrigger.api_contacts import contact_routes
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.contact_attributes import save_field, save_tag, set_field, set_tag
from dmtrigger.contacts import (
    create_contact,
    delete_contact,
    get_contact,
)
from dmtrigger.segments import save_segment
from dmtrigger.store import Store

HEADER = ["id", "username", "first_name", "email", "optin", "tags", "fields"]
MAX_OFFSET = (1 << 63) - 1


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = Store(tmp_path / "api_contacts.db")
    try:
        yield database
    finally:
        database.close()


def token(db, name="test", scopes=("read",)):
    return create_token(db, name, list(scopes), now=10.0)


def auth(tok):
    return {"Authorization": "Bearer " + tok["token"]}


@contextlib.contextmanager
def running(db, *, origins=()):
    clock = Clock()
    srv = make_server(
        "127.0.0.1",
        0,
        store=db,
        wake=lambda: None,
        origins=origins,
        clock=clock,
        routes=contact_routes(),
    )
    thread = threading.Thread(
        target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
    )
    thread.start()
    try:
        yield srv.server_address[1], clock
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def request(port, method, target, *, headers=None, body=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, target, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, data
    finally:
        conn.close()


def json_body(data):
    return json.loads(data.decode("utf-8"))


def json_request(port, method, target, *, tok=None, payload=None, raw=None):
    headers = {}
    if tok is not None:
        headers.update(auth(tok))
    if raw is not None:
        body = raw
    else:
        body = json.dumps(payload).encode("utf-8")
    headers["Content-Type"] = "application/json"
    return request(port, method, target, headers=headers, body=body)


def assert_error(status, headers, data, expected_status, expected_code):
    assert status == expected_status
    assert headers["content-type"].startswith("application/json")
    payload = json_body(data)
    assert payload["ok"] is False
    err = payload["error"]
    assert err["code"] == expected_code
    assert isinstance(err["message"], str) and err["message"]
    assert err["details"] == []
    return payload


def setup_registry(db):
    save_tag(db, "vip", "VIP", create=True)
    save_tag(db, "beta", "Beta", create=True)
    save_tag(db, "gamma", "Gamma", create=True)
    save_field(db, "note", "Note", "text", None, create=True)
    save_field(db, "score", "Score", "number", None, create=True)
    save_field(db, "tier", "Tier", "enum", ["gold", "silver"], create=True)


def seed_audience(db):
    setup_registry(db)
    create_contact(
        db,
        "10",
        {"username": "Straße_User", "first_name": "Ёлка", "email": "Foo@Example.com", "optin": "in"},
        now=1.0,
    )
    create_contact(
        db,
        "100",
        {"username": "bob%_x", "first_name": "Bob", "email": "bob@example.com", "optin": "out"},
        now=1.0,
    )
    create_contact(
        db,
        "2",
        {"username": "carol", "first_name": "Carol", "email": "carol@example.com"},
        now=1.0,
    )
    create_contact(
        db,
        "20",
        {"username": "dave", "email": "DAVE@Test.cn", "optin": "in"},
        now=1.0,
    )
    create_contact(
        db,
        "3",
        {"username": "tomb", "first_name": "Tomb", "email": "tomb@example.com", "optin": "in"},
        now=1.0,
    )
    with db.tx() as c:
        set_tag(c, "10", "vip", present=True, now=2.0)
        set_tag(c, "10", "beta", present=True, now=2.0)
        set_tag(c, "100", "vip", present=True, now=2.0)
        set_tag(c, "2", "beta", present=True, now=2.0)
        set_tag(c, "20", "beta", present=True, now=2.0)
        set_tag(c, "20", "gamma", present=True, now=2.0)
        set_tag(c, "3", "vip", present=True, now=2.0)
        set_tag(c, "3", "beta", present=True, now=2.0)
        set_field(c, "10", "tier", "gold", now=2.0)
        set_field(c, "20", "score", 2, now=2.0)
        set_field(c, "20", "note", "Hello world", now=2.0)
        c.execute(
            "UPDATE contacts SET last_user_action_at = ? WHERE igsid IN ('10', '20')",
            (123.5,),
        )
    save_segment(
        db,
        "beta_in",
        "Beta in",
        {"tags": ["beta"], "optin": "in"},
        create=True,
    )
    delete_contact(db, "3", now=3.0)


def csv_body(rows, *, header=HEADER, bom=False):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    text = buf.getvalue()
    if bom:
        text = "\ufeff" + text
    return text.encode("utf-8")


def csv_row(
    igsid,
    *,
    username="",
    first_name="",
    email="",
    optin="unknown",
    tags=(),
    fields=None,
):
    return [
        igsid,
        username,
        first_name,
        email,
        optin,
        json.dumps(list(tags), separators=(",", ":")),
        json.dumps(fields if fields is not None else {}, separators=(",", ":"), sort_keys=True),
    ]


def test_scope_authentication_and_error_separation(db):
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))
    admin = token(db, "admin", ("admin",))
    create_contact(db, "1", {"username": "one"}, now=1.0)

    with running(db) as (port, _):
        for method, target in (
            ("GET", "/api/v1/contacts"),
            ("POST", "/api/v1/contacts"),
            ("GET", "/api/v1/contacts/1"),
            ("PATCH", "/api/v1/contacts/1"),
            ("DELETE", "/api/v1/contacts/1"),
            ("GET", "/api/v1/contacts/export"),
            ("POST", "/api/v1/contacts/import"),
        ):
            status, headers, data = request(port, method, target)
            assert "www-authenticate" in headers
            assert_error(status, headers, data, 401, "unauthorized")

        # A live read token cannot use write routes, even with malformed JSON.
        for method, target in (
            ("POST", "/api/v1/contacts"),
            ("PATCH", "/api/v1/contacts/1"),
            ("DELETE", "/api/v1/contacts/1"),
            ("POST", "/api/v1/contacts/import"),
        ):
            status, headers, data = json_request(
                port, method, target, tok=read, raw=b"{not-json"
            )
            assert_error(status, headers, data, 403, "forbidden")

        # Read scope works for list/get/export; write implies read.
        for tok in (read, write, admin):
            status, _, data = request(port, "GET", "/api/v1/contacts", headers=auth(tok))
            assert status == 200 and json_body(data)["ok"] is True
            status, _, data = request(
                port, "GET", "/api/v1/contacts/1", headers=auth(tok)
            )
            assert status == 200 and json_body(data)["data"]["id"] == "1"
            status, _, data = request(
                port, "GET", "/api/v1/contacts/export", headers=auth(tok)
            )
            assert status == 200 and data.startswith(b"id,username,")

        # Write routes accept write and admin but not read.
        for index, tok in enumerate((write, admin), start=2):
            status, _, data = json_request(
                port,
                "POST",
                "/api/v1/contacts",
                tok=tok,
                payload={"id": str(index), "username": "user" + str(index)},
            )
            assert status == 201 and json_body(data)["data"]["id"] == str(index)

        status, headers, data = json_request(
            port, "DELETE", "/api/v1/contacts/3", tok=read
        )
        assert_error(status, headers, data, 403, "forbidden")

        # Revocation is still 401, not 403.
        admin_id = admin["record"]["id"]
        assert revoke_token(db, admin_id, now=50.0) is True
        status, headers, data = request(
            port, "GET", "/api/v1/contacts", headers=auth(admin)
        )
        assert_error(status, headers, data, 401, "unauthorized")


def test_crud_json_contract_errors_and_tombstone(db):
    setup_registry(db)
    tok = token(db, "writer", ("write",))
    with running(db) as (port, _):
        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/contacts",
            tok=tok,
            payload={
                "id": "1001",
                "username": "alice",
                "first_name": "Alice",
                "email": "alice@example.com",
                "optin": "in",
            },
        )
        assert status == 201
        assert headers["content-type"].startswith("application/json")
        body = json_body(data)
        assert body["ok"] is True
        contact = body["data"]
        assert contact == {
            "id": "1001",
            "username": "alice",
            "first_name": "Alice",
            "email": "alice@example.com",
            "last_user_action_at": None,
            "optin": "in",
            "tags": [],
            "fields": {},
        }

        # last_user_action_at is never settable or changed by profile/consent updates.
        with db.tx() as c:
            c.execute(
                "UPDATE contacts SET last_user_action_at = ? WHERE igsid = ?",
                (777.0, "1001"),
            )

        status, _, data = request(
            port, "GET", "/api/v1/contacts/1001", headers=auth(tok)
        )
        assert status == 200 and json_body(data)["data"]["last_user_action_at"] == 777.0

        status, _, data = json_request(
            port,
            "PATCH",
            "/api/v1/contacts/1001",
            tok=tok,
            payload={"first_name": "Alicia", "email": None, "optin": "out"},
        )
        assert status == 200
        patched = json_body(data)["data"]
        assert patched["first_name"] == "Alicia"
        assert patched["email"] is None
        assert patched["optin"] == "out"
        assert patched["last_user_action_at"] == 777.0

        # Create splits id from the profile; unknown fields and duplicate bodies fail.
        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/contacts",
            tok=tok,
            payload={"id": "1002", "id": "1003", "username": "dup"},
            raw=b'{"id":"1002","id":"1003"}',
        )
        assert_error(status, headers, data, 400, "invalid_json")

        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/contacts",
            tok=tok,
            payload={"username": "no-id"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"no-id" not in data

        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/contacts",
            tok=tok,
            payload={"id": "1004", "username": "x", "extra": "SECRET-INPUT"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-INPUT" not in data

        status, headers, data = json_request(
            port, "POST", "/api/v1/contacts", tok=tok, payload=[]
        )
        assert_error(status, headers, data, 422, "invalid_contact")

        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/contacts",
            tok=tok,
            payload={"id": "bad-id", "username": "x"},
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"bad-id" not in data

        status, headers, data = json_request(
            port,
            "POST",
            "/api/v1/contacts",
            tok=tok,
            payload={"id": "1001", "username": "SECRET-USER", "email": "SECRET@EXAMPLE"},
        )
        assert_error(status, headers, data, 409, "conflict")
        assert b"SECRET-USER" not in data and b"SECRET@EXAMPLE" not in data

        # PATCH permits only ContactInput fields, not id/tags/fields.
        for payload, marker in (
            ({"id": "1001"}, b"1001"),
            ({"tags": ["vip"]}, b"vip"),
            ({"fields": {"note": "SECRET"}}, b"SECRET"),
            ({"unknown": "SECRET"}, b"SECRET"),
        ):
            status, headers, data = json_request(
                port,
                "PATCH",
                "/api/v1/contacts/1001",
                tok=tok,
                payload=payload,
            )
            assert_error(status, headers, data, 422, "invalid_contact")
            assert marker not in data

        status, headers, data = json_request(
            port, "PATCH", "/api/v1/contacts/1001", tok=tok, payload=[]
        )
        assert_error(status, headers, data, 422, "invalid_contact")

        status, headers, data = json_request(
            port,
            "PATCH",
            "/api/v1/contacts/9999",
            tok=tok,
            payload={"first_name": "Nobody"},
        )
        assert_error(status, headers, data, 404, "not_found")

        status, headers, data = request(
            port, "GET", "/api/v1/contacts/9999", headers=auth(tok)
        )
        assert_error(status, headers, data, 404, "not_found")

        status, headers, data = request(
            port, "GET", "/api/v1/contacts/bad-id-SECRET", headers=auth(tok)
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"bad-id-SECRET" not in data

        status, headers, data = request(
            port, "DELETE", "/api/v1/contacts/bad-id-SECRET", headers=auth(tok)
        )
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"bad-id-SECRET" not in data

        # DELETE tombstones the profile and repeated DELETE reports false.
        status, _, data = request(
            port, "DELETE", "/api/v1/contacts/1001", headers=auth(tok)
        )
        assert status == 200 and json_body(data) == {"ok": True, "data": {"deleted": True}}
        status, _, data = request(
            port, "DELETE", "/api/v1/contacts/1001", headers=auth(tok)
        )
        assert status == 200 and json_body(data)["data"] == {"deleted": False}
        for method, payload in (("GET", None), ("PATCH", {"first_name": "X"})):
            if method == "GET":
                status, headers, data = request(
                    port, "GET", "/api/v1/contacts/1001", headers=auth(tok)
                )
            else:
                status, headers, data = json_request(
                    port, "PATCH", "/api/v1/contacts/1001", tok=tok, payload=payload
                )
            assert_error(status, headers, data, 404, "not_found")
        assert get_contact(db, "1001") is None
        with db.tx() as c:
            row = c.execute(
                "SELECT username, first_name, email, deleted_at FROM contacts WHERE igsid='1001'"
            ).fetchone()
        assert row[0] is None and row[1] is None and row[2] is None and row[3] is not None

        status, _, data = request(port, "GET", "/api/v1/contacts", headers=auth(tok))
        assert status == 200 and json_body(data)["data"] == []


def test_list_filters_tag_segment_and_bounded_pagination(db):
    seed_audience(db)
    tok = token(db, "reader", ("read",))
    with running(db) as (port, _):
        def list_ids(query=""):
            target = "/api/v1/contacts" + (("?" + query) if query else "")
            status, headers, data = request(port, "GET", target, headers=auth(tok))
            if status != 200:
                return status, headers, data
            body = json_body(data)
            assert body["ok"] is True
            return status, headers, [c["id"] for c in body["data"]]

        status, _, ids = list_ids()
        assert status == 200 and ids == ["10", "100", "2", "20"]

        status, _, ids = list_ids("limit=2&offset=1")
        assert status == 200 and ids == ["100", "2"]
        status, _, ids = list_ids("limit=001&offset=000")
        assert status == 200 and ids == ["10"]
        status, _, ids = list_ids("limit=200")
        assert status == 200 and ids == ["10", "100", "2", "20"]
        status, _, ids = list_ids(f"offset={MAX_OFFSET}")
        assert status == 200 and ids == []

        # Filters: q, singular tag -> tags:[tag], optin and saved segment.
        status, _, ids = list_ids("q=carol")
        assert status == 200 and ids == ["2"]
        status, _, ids = list_ids("tag=vip")
        assert status == 200 and ids == ["10", "100"]
        status, _, ids = list_ids("optin=unknown")
        assert status == 200 and ids == ["2"]
        status, _, ids = list_ids("optin=out")
        assert status == 200 and ids == ["100"]
        status, _, ids = list_ids("tag=beta&optin=in&q=da")
        assert status == 200 and ids == ["20"]
        status, _, ids = list_ids("segment=beta_in")
        assert status == 200 and ids == ["10", "20"]
        status, _, ids = list_ids("segment=beta_in&tag=gamma")
        assert status == 200 and ids == ["20"]
        status, _, ids = list_ids("segment=beta_in&tag=vip")
        assert status == 200 and ids == ["10"]
        status, _, ids = list_ids("tag=vip,beta")
        assert status == 200 and ids == ["10"]
        status, _, ids = list_ids("fields=" + quote('{"tier": "gold"}'))
        assert status == 200 and ids == ["10"]
        status, _, ids = list_ids("fields=%7B%7D&sort=name&order=desc&limit=1")
        assert status == 200 and len(ids) == 1
        status, _, data = request(port, "GET", "/api/v1/contacts?optin=in&limit=1&offset=1", headers=auth(tok))
        body = json_body(data)
        assert list(body) == ["ok", "data", "meta"]
        assert [c["id"] for c in body["data"]] == ["20"] and body["meta"] == {"total": 2}

        # Full contact shape and tombstones excluded.
        status, _, data = request(
            port, "GET", "/api/v1/contacts?tag=vip&optin=in", headers=auth(tok)
        )
        assert status == 200
        contacts = json_body(data)["data"]
        assert contacts == [
            {
                "id": "10",
                "username": "Straße_User",
                "first_name": "Ёлка",
                "email": "Foo@Example.com",
                "last_user_action_at": 123.5,
                "optin": "in",
                "tags": ["beta", "vip"],
                "fields": {"tier": "gold"},
            }
        ]

        invalid_queries = [
            "limit=0",
            "limit=201",
            "limit=-1",
            "limit=+1",
            "limit=1.0",
            "limit=1e2",
            "limit=abc",
            "limit=",
            "limit=%D9%A1",
            "limit=" + ("9" * 5000),
            "offset=-1",
            f"offset={MAX_OFFSET + 1}",
            "offset=1.5",
            "offset=",
            "offset=" + ("9" * 5000),
            "foo=1",
            "fields=",
            "fields=%5B%5D",
            "fields=%7B%22tier%22%3Anull%7D",
            "fields=%7B%22tier%22%3ANaN%7D",
            "fields=" + "%5B" * 3000,
            "sort=email",
            "sort=",
            "sort=name&order=up",
            "order=desc",
            "tag=vip,,beta",
            "unknown=SECRET-VALUE",
            "q=" + quote("x" * 121),
            "tag=bad%20key",
            "tag=",
            "optin=maybe",
        ]
        for query in invalid_queries:
            status, headers, data = list_ids(query)
            assert_error(status, headers, data, 422, "invalid_contact")
            assert b"SECRET-VALUE" not in data
            assert b"5000" not in data

        status, headers, data = list_ids("segment=missing")
        assert_error(status, headers, data, 404, "not_found")
        status, headers, data = list_ids("segment=bad%20key")
        assert_error(status, headers, data, 422, "invalid_contact")


def test_export_csv_headers_filters_and_path_precedence(db):
    seed_audience(db)
    # Add formula-leading and apostrophe-leading profile values.
    create_contact(
        db,
        "40",
        {
            "username": "=1+1",
            "first_name": "'alice",
            "email": " +cmd@example.com",
            "optin": "in",
        },
        now=1.0,
    )
    with db.tx() as c:
        set_tag(c, "40", "vip", present=True, now=2.0)
    read = token(db, "reader", ("read",))
    write = token(db, "writer", ("write",))

    with running(db) as (port, _):
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/export", headers=auth(read)
        )
        assert status == 200
        assert headers["content-type"] == "text/csv; charset=utf-8"
        assert headers["content-disposition"].startswith("attachment")
        assert "contacts.csv" in headers["content-disposition"]
        text = data.decode("utf-8")
        assert not text.startswith("\ufeff")
        rows = list(csv.reader(io.StringIO(text, newline="")))
        assert rows[0] == HEADER
        by_id = {row[0]: row for row in rows[1:]}
        assert list(by_id) == ["10", "100", "2", "20", "40"]
        assert "3" not in by_id
        assert by_id["40"][1:4] == ["'=1+1", "''alice", "' +cmd@example.com"]
        assert rows[1][0] == "10" and rows[1][4] == "in"
        assert json.loads(rows[1][5]) == ["beta", "vip"]
        assert json.loads(rows[1][6]) == {"tier": "gold"}

        # Filters match list semantics; pagination keys are not documented here.
        status, _, data = request(
            port,
            "GET",
            "/api/v1/contacts/export?tag=vip&optin=in",
            headers=auth(read),
        )
        assert status == 200
        exported = list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))
        assert [row[0] for row in exported[1:]] == ["10", "40"]

        status, _, data = request(
            port,
            "GET",
            "/api/v1/contacts/export?segment=beta_in&q=dave",
            headers=auth(read),
        )
        assert status == 200
        exported = list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))
        assert [row[0] for row in exported[1:]] == ["20"]

        for query in ("limit=10", "offset=1", "foo=bar", "optin=bad", "tag=bad%20key"):
            status, headers, data = request(
                port, "GET", "/api/v1/contacts/export?" + query, headers=auth(read)
            )
            assert_error(status, headers, data, 422, "invalid_contact")
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/export?segment=missing", headers=auth(read)
        )
        assert_error(status, headers, data, 404, "not_found")

        # Static export/import paths win over the dynamic contact_id route.
        status, headers, data = request(
            port, "POST", "/api/v1/contacts/export", headers=auth(write), body=b"{}"
        )
        assert_error(status, headers, data, 405, "method_not_allowed")
        assert headers.get("allow") == "GET"
        status, headers, data = request(
            port, "GET", "/api/v1/contacts/import", headers=auth(read)
        )
        assert_error(status, headers, data, 405, "method_not_allowed")
        assert headers.get("allow") == "POST"
        status, headers, data = request(
            port, "PUT", "/api/v1/contacts/import", headers=auth(write), body=b"x"
        )
        assert_error(status, headers, data, 405, "method_not_allowed")
        assert headers.get("allow") == "POST"

        # Export is read scope only.
        status, headers, data = request(port, "GET", "/api/v1/contacts/export")
        assert_error(status, headers, data, 401, "unauthorized")


def test_import_content_type_bom_round_trip_and_all_or_nothing(db):
    seed_audience(db)
    write = token(db, "writer", ("write",))
    create_contact(
        db,
        "50",
        {"username": "keep", "first_name": "Keep", "email": "keep@example.com", "optin": "in"},
        now=1.0,
    )
    create_contact(
        db,
        "40",
        {"username": "=1+1", "first_name": "'alice", "optin": "in"},
        now=1.0,
    )
    with db.tx() as c:
        set_tag(c, "40", "vip", present=True, now=2.0)
        c.execute(
            "UPDATE contacts SET last_user_action_at = ? WHERE igsid = ?", (222.0, "50")
        )

    def do_import(port, body, *, tok=write, content_type="text/csv"):
        headers = {} if tok is None else auth(tok)
        if content_type is not None:
            headers["Content-Type"] = content_type
        return request(
            port, "POST", "/api/v1/contacts/import", headers=headers, body=body
        )

    with running(db) as (port, _):
        # Missing/incorrect media types are rejected before parsing CSV.
        for ct in (None, "application/json", "text/plain", "text/csv; charset=utf-16", "multipart/form-data"):
            status, headers, data = do_import(
                port, csv_body([csv_row("60", username="x")]), content_type=ct
            )
            assert_error(status, headers, data, 415, "unsupported_media_type")
            assert b"60" not in data
        # Case-insensitive media type and explicit utf-8 charset are accepted.
        status, headers, data = do_import(
            port,
            csv_body([], header=HEADER, bom=True),
            content_type="Text/CSV; charset=UTF-8",
        )
        assert status == 200 and json_body(data) == {"ok": True, "data": {"created": 0, "updated": 0, "skipped_consent": []}}

        # Invalid UTF-8, UTF-16 and double BOM are all rejected without writing.
        bad_utf8 = b"id,username,first_name,email,optin,tags,fields\n61,\xff,,,unknown,[],{}\n"
        status, headers, data = do_import(port, bad_utf8)
        assert_error(status, headers, data, 422, "invalid_contact")
        assert get_contact(db, "61") is None
        utf16 = csv_body([csv_row("62", username="x")]).decode("utf-8").encode("utf-16")
        status, headers, data = do_import(port, utf16)
        assert_error(status, headers, data, 422, "invalid_contact")
        assert get_contact(db, "62") is None
        double_bom = b"\xef\xbb\xbf\xef\xbb\xbf" + csv_body([])
        status, headers, data = do_import(port, double_bom)
        assert_error(status, headers, data, 422, "invalid_contact")

        # Imports merge data; blank profile/consent cells leave existing values.
        rows = [
            csv_row(
                "50",
                username="",
                first_name="Merged",
                email="",
                optin="out",
                tags=("vip",),
                fields={"note": "updated"},
            ),
            csv_row(
                "60",
                username="'=Evil",
                first_name="New",
                email="new@example.com",
                optin="in",
                tags=("beta",),
                fields={"score": 7, "tier": "silver"},
            ),
        ]
        body = csv_body(rows, bom=True)
        status, headers, data = do_import(port, body)
        assert status == 200
        assert json_body(data) == {"ok": True, "data": {"created": 1, "updated": 1, "skipped_consent": []}}

        status, _, data = request(port, "GET", "/api/v1/contacts/50", headers=auth(write))
        c50 = json_body(data)["data"]
        assert c50["username"] == "keep"
        assert c50["first_name"] == "Merged"
        assert c50["email"] == "keep@example.com"
        assert c50["optin"] == "out"
        assert c50["tags"] == ["vip"]
        assert c50["fields"] == {"note": "updated"}
        assert c50["last_user_action_at"] == 222.0

        status, _, data = request(port, "GET", "/api/v1/contacts/60", headers=auth(write))
        c60 = json_body(data)["data"]
        assert c60["username"] == "=Evil"
        assert c60["first_name"] == "New"
        assert c60["email"] == "new@example.com"
        assert c60["optin"] == "in"
        assert c60["tags"] == ["beta"]
        assert c60["fields"] == {"score": 7, "tier": "silver"}
        assert c60["last_user_action_at"] is None

        # Export then import round-trips formula-guarded profile values.
        status, _, exported = request(
            port, "GET", "/api/v1/contacts/export", headers=auth(write)
        )
        assert status == 200
        status, headers, data = do_import(port, exported)
        assert status == 200
        result = json_body(data)["data"]
        assert result["created"] == 0 and result["updated"] >= 2
        status, _, data = request(port, "GET", "/api/v1/contacts/40", headers=auth(write))
        assert json_body(data)["data"]["username"] == "=1+1"
        assert json_body(data)["data"]["first_name"] == "'alice"

        # All-or-nothing: later missing tag/field rolls back earlier valid rows.
        bad_batch = csv_body(
            [
                csv_row("70", username="should-rollback", optin="in"),
                csv_row("71", username="bad", tags=("missing-tag",)),
            ]
        )
        status, headers, data = do_import(port, bad_batch)
        assert_error(status, headers, data, 404, "not_found")
        assert b"should-rollback" not in data and b"missing-tag" not in data
        assert get_contact(db, "70") is None
        assert get_contact(db, "71") is None
        status, _, data = request(port, "GET", "/api/v1/contacts/50", headers=auth(write))
        assert json_body(data)["data"]["first_name"] == "Merged"

        # A later invalid field value also rolls back the whole batch.
        bad_field = csv_body(
            [
                csv_row("72", username="rollback"),
                csv_row("73", fields={"tier": "platinum"}),
            ]
        )
        status, headers, data = do_import(port, bad_field)
        assert_error(status, headers, data, 422, "invalid_contact")
        assert get_contact(db, "72") is None

        # Duplicate ids in a file conflict before any write.
        dup = csv_body([csv_row("74"), csv_row("74")])
        status, headers, data = do_import(port, dup)
        assert_error(status, headers, data, 409, "conflict")
        assert get_contact(db, "74") is None

        # Tombstoned contacts cannot be resurrected by import.
        tomb = csv_body([csv_row("3", username="RESURRECT")])
        status, headers, data = do_import(port, tomb)
        assert_error(status, headers, data, 404, "not_found")
        assert b"RESURRECT" not in data
        assert get_contact(db, "3") is None

        # Malformed CSV and invalid rows never echo raw cells.
        malformed = b'id,username,first_name,email,optin,tags,fields\n"SECRET-CELL\n'
        status, headers, data = do_import(port, malformed)
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-CELL" not in data
        bad_row = csv_body([csv_row("75", optin="SECRET-OPTIN")])
        status, headers, data = do_import(port, bad_row)
        assert_error(status, headers, data, 422, "invalid_contact")
        assert b"SECRET-OPTIN" not in data

        # Import requires write scope.
        status, headers, data = do_import(
            port, csv_body([csv_row("76")]), tok=None
        )
        assert_error(status, headers, data, 401, "unauthorized")
        read = token(db, "reader2", ("read",))
        status, headers, data = do_import(
            port, csv_body([csv_row("76")]), tok=read
        )
        assert_error(status, headers, data, 403, "forbidden")
        assert get_contact(db, "76") is None


def test_cors_and_mounted_routes_keep_transport_behavior(db):
    read = token(db, "reader", ("read",))
    with running(db, origins=("https://app.example",)) as (port, _):
        status, headers, _ = request(
            port,
            "GET",
            "/api/v1/contacts",
            headers={**auth(read), "Origin": "https://app.example"},
        )
        assert status == 200
        assert headers["access-control-allow-origin"] == "https://app.example"
        status, headers, _ = request(
            port,
            "GET",
            "/api/v1/contacts",
            headers={**auth(read), "Origin": "https://evil.example"},
        )
        assert status == 200
        assert "access-control-allow-origin" not in headers
