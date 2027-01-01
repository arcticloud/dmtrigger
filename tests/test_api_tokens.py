import hashlib
import json

import pytest

from dmtrigger.api_tokens import (
    MAX_AUTHORIZATION_LEN,
    NAME_MAX,
    KeyKept,
    TokenError,
    authenticate,
    close_key,
    create_session,
    create_token,
    identify,
    list_tokens,
    revoke_token,
)
from dmtrigger.store import Store

@pytest.fixture
def db():
    store = Store(":memory:")
    yield store
    store.close()


def bearer(token):
    return "Bearer " + token


def test_create_token_returns_clear_token_and_safe_record(db):
    out = create_token(db, "  deploy bot  ", ["write", "read", "write"], now=100.0)
    token, record = out["token"], out["record"]

    assert isinstance(token, str) and len(token) >= 43
    assert set(record) == {"id", "name", "scopes", "created_at", "last_used_at", "revoked_at",
                           "shared", "expires_at", "signed_in_from", "accounts"}
    assert record["name"] == "deploy bot"
    assert record["scopes"] == ["read", "write"]
    assert record["created_at"] == 100.0
    assert record["last_used_at"] is None
    assert record["revoked_at"] is None
    assert "token_hash" not in record
    assert token not in json.dumps(record)

    row = db.q1("SELECT * FROM api_tokens WHERE id=?", (record["id"],))
    assert row["token_hash"] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert len(row["token_hash"]) == 64
    assert json.loads(row["scopes"]) == ["read", "write"]
    assert token.encode("utf-8") not in json.dumps(list(row)).encode("utf-8")


def test_admin_scope_is_stored_explicitly_not_expanded(db):
    out = create_token(db, "root", ["admin"], now=1.0)
    assert out["record"]["scopes"] == ["admin"]


def test_tokens_are_unique_and_listed_by_id_without_hashes(db):
    first = create_token(db, "one", ["read"], now=1.0)
    second = create_token(db, "two", ["admin"], now=2.0)
    assert first["token"] != second["token"]

    listed = list_tokens(db)
    assert [t["id"] for t in listed] == [first["record"]["id"], second["record"]["id"]]
    assert [t["name"] for t in listed] == ["one", "two"]
    for item in listed:
        assert "token_hash" not in item
        assert "token" not in item
        assert first["token"] not in json.dumps(item)
        assert second["token"] not in json.dumps(item)


@pytest.mark.parametrize("name", ["", "   ", "\t\n", None, 5, "a\nb", "a\x00b", "x" * (NAME_MAX + 1)])
def test_bad_names_rejected(db, name):
    with pytest.raises(TokenError):
        create_token(db, name, ["read"], now=1.0)
    assert list_tokens(db) == []


@pytest.mark.parametrize(
    "scopes",
    [[], None, "read", ["read", "write ", "delete"], ["*"], ["READ"], [1], {"read": True}],
)
def test_bad_scopes_rejected(db, scopes):
    with pytest.raises(TokenError):
        create_token(db, "bot", scopes, now=1.0)
    assert list_tokens(db) == []


def test_trimmed_name_at_limit_accepted(db):
    out = create_token(db, "  " + "x" * NAME_MAX + "  ", ["read"], now=1.0)
    assert out["record"]["name"] == "x" * NAME_MAX


def test_scope_hierarchy_and_last_used_after_check(db):
    read = create_token(db, "reader", ["read"], now=10.0)
    write = create_token(db, "writer", ["write"], now=20.0)
    admin = create_token(db, "admin", ["admin"], now=30.0)

    assert authenticate(db, bearer(read["token"]), "read", now=100.0)
    assert not authenticate(db, bearer(read["token"]), "write", now=101.0)
    assert not authenticate(db, bearer(read["token"]), "admin", now=102.0)

    assert authenticate(db, bearer(write["token"]), "read", now=103.0)
    assert authenticate(db, bearer(write["token"]), "write", now=104.0)
    assert not authenticate(db, bearer(write["token"]), "admin", now=105.0)

    for required, at in (("read", 106.0), ("write", 107.0), ("admin", 108.0)):
        assert authenticate(db, bearer(admin["token"]), required, now=at)

    by_name = {t["name"]: t for t in list_tokens(db)}
    assert by_name["reader"]["last_used_at"] == 100.0
    assert by_name["writer"]["last_used_at"] == 104.0
    assert by_name["admin"]["last_used_at"] == 108.0


def test_bearer_scheme_case_insensitive(db):
    out = create_token(db, "bot", ["read"], now=1.0)
    assert authenticate(db, "bearer " + out["token"], "read", now=2.0)
    assert authenticate(db, "BEARER " + out["token"], "read", now=3.0)


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        " " + "Bearer",
        "Bearer  " + "x" * 10,
        "Basic abc",
        "Token abc",
        "Bearer\tabc",
        "Bearer abc def",
        "Bearer abc\n",
        " Bearer abc",
        "Bearer abc ",
        "Bearer abc\x00",
        "Bearer " + "a" * 5000,
    ],
)
def test_malformed_or_oversized_authorization_rejected(db, header):
    out = create_token(db, "bot", ["admin"], now=1.0)
    assert authenticate(db, bearer(out["token"]), "read", now=1.5)
    assert not authenticate(db, header, "read", now=2.0)
    assert list_tokens(db)[0]["last_used_at"] == 1.5


def test_oversized_header_with_valid_prefix_rejected(db):
    out = create_token(db, "bot", ["read"], now=1.0)
    header = bearer(out["token"]) + " " * 5000
    assert len(header) > MAX_AUTHORIZATION_LEN
    assert not authenticate(db, header, "read", now=2.0)
    assert list_tokens(db)[0]["last_used_at"] is None


def test_unknown_required_scope_and_wrong_token_fail_closed(db):
    out = create_token(db, "bot", ["admin"], now=1.0)
    assert not authenticate(db, bearer(out["token"]), "bogus", now=2.0)
    assert not authenticate(db, bearer(out["token"]), "", now=3.0)
    assert not authenticate(db, bearer(out["token"] + "x"), "admin", now=4.0)
    assert not authenticate(db, "Bearer " + "A" * 43, "admin", now=5.0)
    assert list_tokens(db)[0]["last_used_at"] is None


def test_revoke_retains_record_blocks_auth_and_is_idempotent(db):
    out = create_token(db, "bot", ["admin"], now=10.0)
    token, token_id = out["token"], out["record"]["id"]
    assert authenticate(db, bearer(token), "read", now=20.0)

    assert revoke_token(db, token_id, now=30.0) is True
    assert revoke_token(db, token_id, now=40.0) is False
    assert revoke_token(db, 9999, now=50.0) is False

    assert not authenticate(db, bearer(token), "read", now=60.0)
    assert not authenticate(db, bearer(token), "admin", now=61.0)

    listed = list_tokens(db)
    assert len(listed) == 1
    assert listed[0]["id"] == token_id
    assert listed[0]["revoked_at"] == 30.0
    assert listed[0]["last_used_at"] == 20.0
    assert "token_hash" not in listed[0]

    row = db.q1("SELECT COUNT(*) AS n FROM api_tokens WHERE id=?", (token_id,))
    assert row["n"] == 1


def test_corrupt_stored_scopes_never_authenticate(db):
    out = create_token(db, "bot", ["read"], now=1.0)
    token_id = out["record"]["id"]
    for bad in ("not-json", "[]", '["read","root"]', '"read"', '{"read":true}'):
        with db.tx() as c:
            c.execute("UPDATE api_tokens SET scopes=? WHERE id=?", (bad, token_id))
        assert not authenticate(db, bearer(out["token"]), "read", now=2.0)
        assert list_tokens(db)[0]["scopes"] == []
    assert list_tokens(db)[0]["last_used_at"] is None


def test_a_draft_scope_stands_alone(db):
    assert create_token(db, "bot", ["draft", "draft"], now=1.0)["record"]["scopes"] == ["draft"]
    for level in ("read", "operator", "write", "admin"):
        for scopes in (["draft", level], [level, "draft"]):
            with pytest.raises(TokenError):
                create_token(db, "mixed", scopes, now=1.0)
    assert [record["name"] for record in list_tokens(db)] == ["bot"]


def test_an_agent_key_passes_only_where_agents_may(db):
    key = bearer(create_token(db, "bot", ["draft"], now=1.0)["token"])
    for required in ("read", "operator", "write", "admin"):
        assert identify(db, key, required, now=2.0) is None
        assert identify(db, key, required, now=2.0, agent=1) is None
        assert not authenticate(db, key, required, now=2.0)
    for required in ("draft", "none", "root"):
        assert identify(db, key, required, now=2.0, agent=True) is None
    assert list_tokens(db)[0]["last_used_at"] is None
    assert identify(db, key, "write", now=3.0, agent=True)["role"] == "agent"
    assert list_tokens(db)[0]["last_used_at"] == 3.0


def test_the_mark_for_agents_gives_a_level_key_nothing(db):
    key = bearer(create_token(db, "viewer", ["read"], now=1.0)["token"])
    assert identify(db, key, "write", now=2.0, agent=True) is None
    assert identify(db, key, "read", now=2.0, agent=True)["role"] == "viewer"


def test_a_stored_mixture_with_draft_gives_nothing(db):
    key = bearer(create_token(db, "bot", ["draft"], now=1.0)["token"])
    for stored in ('["draft","admin"]', '["read","draft"]', '["draft","supervisor"]'):
        with db.tx() as c:
            c.execute("UPDATE api_tokens SET scopes=?", (stored,))
        assert list_tokens(db)[0]["scopes"] == []
        assert identify(db, key, "read", now=2.0, agent=True) is None


def test_an_agent_key_is_no_owner(db):
    owner = create_token(db, "owner", ["admin"], now=1.0)["record"]["id"]
    create_token(db, "bot", ["draft"], now=1.0)
    with pytest.raises(KeyKept, match="last_owner_key"):
        close_key(db, owner, now=2.0, visitor=None)


def test_a_sign_in_as_agent_stays_an_agent(db):
    session = create_session(db, name="bot", role="agent", issuer="Shop", issuer_url="https://a.example", issuer_key=1,
                             nonce="n", ticket_expires_at=100.0, now=1.0)
    assert session["record"]["scopes"] == ["draft"]
    assert identify(db, bearer(session["token"]), "read", now=2.0) is None
    assert identify(db, bearer(session["token"]), "read", now=2.0, agent=True)["role"] == "agent"
