"""Admin token commands and CLI wiring.

The direct dispatch tests use a temporary migrated Store and run everywhere,
including Windows without Unix sockets. The socket integration test is skipped
where the environment does not support Unix stream sockets.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import socketserver
from pathlib import Path

import pytest

from conftest import make_spec
from dmtrigger import admin, api_tokens, cli
from dmtrigger.admin import AdminError, MAX_TOKEN_ID, dispatch, parse_token_id
from dmtrigger.store import Store

_RECORD_KEYS = [
    "id",
    "name",
    "scopes",
    "created_at",
    "last_used_at",
    "revoked_at",
    "shared",
    "expires_at",
    "signed_in_from",
    "accounts",
]


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "admin_tokens.db")
    try:
        yield store
    finally:
        store.close()


def _assert_no_echo(exc, *sensitive):
    text = str(exc)
    for value in sensitive:
        assert value not in text


# ---------------------------------------------------------------------------
# Admin dispatch on a temporary migrated Store
# ---------------------------------------------------------------------------


def test_token_create_returns_plaintext_once_and_persists_only_hash(db):
    before = dispatch(db, {"cmd": "token.list"}, now=1.0)
    assert before == []

    created = dispatch(
        db,
        {
            "cmd": "token.create",
            "name": "  deploy bot  ",
            "scopes": ["write", "read", "write"],
        },
        now=1234.5,
    )

    assert list(created) == ["token", "record"]
    plaintext = created["token"]
    record = created["record"]
    assert isinstance(plaintext, str) and len(plaintext) >= 43
    assert list(record) == _RECORD_KEYS
    assert record == {
        "id": 1,
        "name": "deploy bot",
        "scopes": ["read", "write"],
        "created_at": 1234.5,
        "last_used_at": None,
        "revoked_at": None,
        "shared": False,
        "expires_at": None,
        "signed_in_from": None,
        "accounts": None,
    }

    digest = hashlib.sha256(plaintext.encode("utf-8")).hexdigest()
    row = db.q1("SELECT * FROM api_tokens WHERE id=?", (record["id"],))
    assert row["token_hash"] == digest
    assert row["name"] == "deploy bot"
    assert row["scopes"] == '["read","write"]'
    assert row["created_at"] == 1234.5
    assert row["last_used_at"] is None
    assert row["revoked_at"] is None
    # The database row has a hash column, never the clear token.
    assert plaintext not in json.dumps(dict(row))

    # Subsequent list calls expose the safe record only, never plaintext or hash.
    listed = dispatch(db, {"cmd": "token.list"}, now=9999.0)
    assert listed == [record]
    dumped = json.dumps(listed, ensure_ascii=False)
    assert plaintext not in dumped
    assert digest not in dumped
    assert "token_hash" not in dumped
    assert "token" not in listed[0]
    assert api_tokens.list_tokens(db) == [record]


def test_token_revoke_is_idempotent_and_revoked_token_cannot_replay(db):
    created = dispatch(
        db,
        {"cmd": "token.create", "name": "worker", "scopes": ["admin"]},
        now=10.0,
    )
    token_id = created["record"]["id"]
    bearer = "Bearer " + created["token"]
    assert api_tokens.authenticate(db, bearer, "admin", now=200.0) is True

    revoked = dispatch(db, {"cmd": "token.revoke", "token_id": token_id}, now=300.0)
    assert revoked == {"deleted": True}
    listed = dispatch(db, {"cmd": "token.list"}, now=301.0)
    assert listed == [
        {
            "id": token_id,
            "name": "worker",
            "scopes": ["admin"],
            "created_at": 10.0,
            "last_used_at": 200.0,
            "revoked_at": 300.0,
            "shared": False,
            "expires_at": None,
            "signed_in_from": None,
            "accounts": None,
        }
    ]
    assert "token" not in listed[0] and "token_hash" not in listed[0]

    # A revoked token fails authentication and replayed revocation stays false.
    assert api_tokens.authenticate(db, bearer, "admin", now=400.0) is False
    assert (
        dispatch(db, {"cmd": "token.revoke", "token_id": token_id}, now=500.0)
        == {"deleted": False}
    )
    assert (
        dispatch(db, {"cmd": "token.revoke", "token_id": token_id}, now=600.0)
        == {"deleted": False}
    )
    assert dispatch(db, {"cmd": "token.revoke", "token_id": 999999}, now=700.0) == {
        "deleted": False
    }
    # A failed replay does not rewrite revoked_at or last_used_at.
    assert dispatch(db, {"cmd": "token.list"}, now=800.0)[0] == listed[0]

    # String IDs from the CLI work, leading zeroes are bounded ASCII decimal.
    second = dispatch(
        db,
        {"cmd": "token.create", "name": "second", "scopes": ["read"]},
        now=20.0,
    )
    second_id = second["record"]["id"]
    assert dispatch(db, {"cmd": "token.revoke", "token_id": str(second_id)}, now=30.0) == {
        "deleted": True
    }
    assert (
        dispatch(db, {"cmd": "token.revoke", "token_id": "000" + str(second_id)}, now=40.0)
        == {"deleted": False}
    )


@pytest.mark.parametrize(
    "raw, expected",
    [
        (1, 1),
        (MAX_TOKEN_ID, MAX_TOKEN_ID),
        ("1", 1),
        ("00042", 42),
        (str(MAX_TOKEN_ID), MAX_TOKEN_ID),
    ],
)
def test_parse_token_id_accepts_positive_sqlite_integer(raw, expected):
    assert parse_token_id(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        True,
        False,
        0,
        -1,
        MAX_TOKEN_ID + 1,
        1 << 64,
        1.0,
        1.5,
        None,
        [],
        {},
        "",
        "0",
        "000",
        "-1",
        "+1",
        " 1",
        "1 ",
        "1.0",
        "1e2",
        "0x1",
        "abc",
        "\uff11",  # fullwidth digit one
        "\u0661",  # arabic-indic digit one
        str(MAX_TOKEN_ID + 1),
        str((1 << 64) - 1),
        str(1 << 64),
        "9" * 400,
        "0" * 400,
    ],
)
def test_parse_token_id_rejects_malformed_and_out_of_range(raw):
    with pytest.raises(api_tokens.TokenError) as caught:
        parse_token_id(raw)
    message = str(caught.value)
    assert message in {
        "token_id must be a positive SQLite-range integer",
        "token_id is out of range",
    }
    # Malformed values are never echoed back.
    assert "SECRET" not in message
    if isinstance(raw, str) and raw and len(raw) <= 100:
        assert raw not in message


def test_token_commands_require_exact_fields(db):
    good = dispatch(
        db,
        {"cmd": "token.create", "name": "root", "scopes": ["admin"]},
        now=10.0,
    )
    token_id = good["record"]["id"]
    rows_before = dispatch(db, {"cmd": "token.list"}, now=11.0)

    cases = [
        ({"cmd": "token.create", "name": "missing scopes"}, "missing request field"),
        ({"cmd": "token.create", "scopes": ["read"]}, "missing request field"),
        (
            {
                "cmd": "token.create",
                "name": "SECRET_NAME",
                "scopes": ["read"],
                "extra": "SECRET_EXTRA",
            },
            "unknown request field",
        ),
        (
            {"cmd": "token.create", "name": "x", "scopes": ["read"], "id": 5},
            "unknown request field",
        ),
        ({"cmd": "token.list", "extra": "SECRET_EXTRA"}, "unknown request field"),
        ({"cmd": "token.list", "limit": 10}, "unknown request field"),
        ({"cmd": "token.revoke"}, "missing request field"),
        (
            {"cmd": "token.revoke", "token_id": token_id, "extra": "SECRET_EXTRA"},
            "unknown request field",
        ),
        ({"cmd": "token.revoke", "id": token_id}, "unknown request field"),
    ]
    for req, expected in cases:
        with pytest.raises(AdminError) as caught:
            dispatch(db, req, now=20.0)
        assert str(caught.value) == expected
        _assert_no_echo(caught.value, "SECRET_")

    # No malformed command created or revoked anything.
    assert dispatch(db, {"cmd": "token.list"}, now=21.0) == rows_before
    assert dispatch(db, {"cmd": "token.revoke", "token_id": token_id}, now=22.0) == {
        "deleted": True
    }


@pytest.mark.parametrize(
    "req, expected",
    [
        (
            {"cmd": "token.create", "name": "SECRET_NAME\nNAME", "scopes": ["read"]},
            "name: control characters are not allowed",
        ),
        (
            {"cmd": "token.create", "name": "SECRET_NAME", "scopes": ["SECRET_SCOPE"]},
            "scopes: unknown scope",
        ),
        (
            {"cmd": "token.create", "name": "SECRET_NAME", "scopes": ["read", 7]},
            "scopes: unknown scope",
        ),
        (
            {"cmd": "token.create", "name": "SECRET_NAME", "scopes": []},
            "scopes: must not be empty",
        ),
        (
            {"cmd": "token.create", "name": "SECRET_NAME", "scopes": "read"},
            "scopes: must be a list",
        ),
        (
            {"cmd": "token.create", "name": 123, "scopes": ["read"]},
            "name: must be a string",
        ),
        (
            {"cmd": "token.create", "name": "   ", "scopes": ["read"]},
            "name: must not be empty",
        ),
        (
            {"cmd": "token.create", "name": "x" * (api_tokens.NAME_MAX + 1), "scopes": ["read"]},
            f"name: at most {api_tokens.NAME_MAX} characters",
        ),
    ],
)
def test_token_create_validation_messages_do_not_echo_input(db, req, expected):
    with pytest.raises(AdminError) as caught:
        dispatch(db, req, now=10.0)
    assert str(caught.value) == expected
    _assert_no_echo(caught.value, "SECRET_", "SECRET_NAME", "SECRET_SCOPE", "123")
    assert dispatch(db, {"cmd": "token.list"}, now=11.0) == []


def test_token_revoke_validation_does_not_echo_or_mutate(db):
    created = dispatch(
        db,
        {"cmd": "token.create", "name": "victim", "scopes": ["read"]},
        now=10.0,
    )
    victim_id = created["record"]["id"]
    malformed = [
        0,
        -1,
        MAX_TOKEN_ID + 1,
        True,
        1.5,
        None,
        "",
        "0",
        "-1",
        "+1",
        " 1",
        "1.5",
        "0x1",
        "SECRET_ID",
        "\uff11",
        "9" * 400,
    ]
    for raw in malformed:
        with pytest.raises(AdminError) as caught:
            dispatch(db, {"cmd": "token.revoke", "token_id": raw}, now=20.0)
        _assert_no_echo(caught.value, "SECRET", "SECRET_ID")
        if isinstance(raw, str) and len(raw) <= 100 and raw not in ("", "\uff11"):
            assert raw not in str(caught.value)
        assert str(caught.value) in {
            "token_id must be a positive SQLite-range integer",
            "token_id is out of range",
        }
    # Valid boundary that misses simply returns false.
    assert (
        dispatch(db, {"cmd": "token.revoke", "token_id": MAX_TOKEN_ID}, now=21.0)
        == {"deleted": False}
    )
    assert (
        dispatch(db, {"cmd": "token.revoke", "token_id": str(MAX_TOKEN_ID)}, now=22.0)
        == {"deleted": False}
    )
    # Victim is still live and unmodified by every rejected request.
    assert dispatch(db, {"cmd": "token.revoke", "token_id": victim_id}, now=23.0) == {
        "deleted": True
    }
    records = dispatch(db, {"cmd": "token.list"}, now=24.0)
    assert records[0]["revoked_at"] == 23.0
    assert "token" not in records[0] and "token_hash" not in records[0]


def test_legacy_dispatch_commands_unchanged(db):
    spec = make_spec()
    added = dispatch(db, {"cmd": "word.add", "spec": spec}, now=10.0)
    assert added["key"] == spec["key"]
    assert added["replaced"] is False
    listed = dispatch(db, {"cmd": "word.list"}, now=11.0)
    assert [item["key"] for item in listed] == [spec["key"]]
    assert dispatch(
        db, {"cmd": "word.set_active", "key": spec["key"], "active": False}, now=12.0
    ) == {"key": spec["key"], "active": False}
    replaced = dispatch(
        db, {"cmd": "word.add", "spec": spec, "replace": True}, now=13.0
    )
    assert replaced["replaced"] is True
    status = dispatch(db, {"cmd": "status"}, now=42.0)
    assert status["now"] == 42.0
    assert status["token_blocked"] is False
    assert status["jobs"] == {}
    assert status["flows_24h"] == {}
    assert status["sends_1h"] == {}
    assert status["inbox_errors_24h"] == 0
    assert dispatch(db, {"cmd": "inbox.recent", "limit": 5}, now=43.0) == []
    assert dispatch(db, {"cmd": "flows.recent", "limit": 5}, now=44.0) == []
    with pytest.raises(AdminError, match="unknown command"):
        dispatch(db, {"cmd": "SECRET_COMMAND"}, now=45.0)
    with pytest.raises(AdminError, match="request must be an object"):
        dispatch(db, ["not", "an", "object"], now=46.0)


# ---------------------------------------------------------------------------
# CLI argument and output wiring through admin.call, no real socket needed
# ---------------------------------------------------------------------------


def _fake_call(monkeypatch, response):
    calls = []

    def fake(path, req):
        calls.append((path, req))
        return response

    monkeypatch.setattr(cli.admin, "call", fake)
    return calls


def test_cli_token_create_wiring_output_and_no_logs(monkeypatch, capsys):
    response = {
        "ok": True,
        "result": {
            "token": "plaintext-once",
            "record": {
                "id": 1,
                "name": "deploy bot",
                "scopes": ["admin"],
                "created_at": 1.0,
                "last_used_at": None,
                "revoked_at": None,
                "shared": False,
                "expires_at": None,
                "signed_in_from": None,
                "accounts": None,
            },
        },
    }
    calls = _fake_call(monkeypatch, response)
    sock = "C:/run/dmtrigger/admin.sock"
    rc = cli.main(
        ["--socket", sock, "token", "create", "deploy bot", "--scope", "admin"]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert calls == [
        (
            Path(sock),
            {"cmd": "token.create", "name": "deploy bot", "scopes": ["admin"]},
        )
    ]
    assert captured.out == json.dumps(response, ensure_ascii=False, indent=2) + "\n"
    assert captured.out.count("plaintext-once") == 1
    assert "plaintext-once" not in captured.err


def test_cli_token_create_repeatable_scopes(monkeypatch, capsys):
    response = {"ok": True, "result": {"token": "tok", "record": {"id": 2}}}
    calls = _fake_call(monkeypatch, response)
    rc = cli.main(
        [
            "--socket",
            "/run/dmtrigger/admin.sock",
            "token",
            "create",
            "multi",
            "--scope",
            "read",
            "--scope",
            "admin",
            "--scope",
            "write",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert calls == [
        (
            Path("/run/dmtrigger/admin.sock"),
            {
                "cmd": "token.create",
                "name": "multi",
                "scopes": ["read", "admin", "write"],
            },
        )
    ]
    assert "tok" not in captured.err


def test_cli_token_create_shared(monkeypatch, capsys):
    calls = _fake_call(monkeypatch, {"ok": True, "result": {}})
    assert cli.main(["--socket", "sock", "token", "create", "me", "--scope", "admin", "--shared"]) == 0
    assert calls[-1][1] == {"cmd": "token.create", "name": "me", "scopes": ["admin"], "shared": True}


def test_cli_token_list_and_revoke_wiring(monkeypatch, capsys):
    calls = _fake_call(monkeypatch, {"ok": True, "result": []})
    assert cli.main(["--socket", "sock", "token", "list"]) == 0
    out = capsys.readouterr().out
    assert out == json.dumps({"ok": True, "result": []}, ensure_ascii=False, indent=2) + "\n"
    assert calls[-1] == (Path("sock"), {"cmd": "token.list"})

    calls = _fake_call(monkeypatch, {"ok": True, "result": {"deleted": True}})
    assert cli.main(["--socket", "sock", "token", "revoke", "00042"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out) == {"ok": True, "result": {"deleted": True}}
    assert calls[-1] == (
        Path("sock"),
        {"cmd": "token.revoke", "token_id": "00042"},
    )


def test_cli_returns_nonzero_on_admin_error_envelope(monkeypatch, capsys):
    response = {"ok": False, "error": "token_id must be a positive SQLite-range integer"}
    calls = _fake_call(monkeypatch, response)
    rc = cli.main(["--socket", "sock", "token", "revoke", "SECRET_ID"])
    captured = capsys.readouterr()
    assert rc == 1
    assert calls[-1] == (
        Path("sock"),
        {"cmd": "token.revoke", "token_id": "SECRET_ID"},
    )
    assert json.loads(captured.out) == response


def test_cli_token_arguments_are_validated_before_socket(monkeypatch, capsys):
    calls = _fake_call(monkeypatch, {"ok": True, "result": {}})
    invalid = [
        ["--socket", "sock", "token", "create", "bot"],  # at least one scope
        ["--socket", "sock", "token", "create", "bot", "--scope", "SECRET_SCOPE"],
        ["--socket", "sock", "token"],
        ["--socket", "sock", "token", "revoke"],
        ["token", "list"],  # missing --socket
        ["token", "create", "bot", "--scope", "admin"],
    ]
    for argv in invalid:
        with pytest.raises(SystemExit) as caught:
            cli.main(argv)
        assert caught.value.code == 2
        assert calls == []
    captured = capsys.readouterr()
    assert "SECRET_SCOPE" in captured.err  # argparse choices message, no call made
    assert "--socket is required" in captured.err


def test_cli_legacy_commands_and_options_unchanged(monkeypatch, capsys, tmp_path):
    calls = _fake_call(monkeypatch, {"ok": True, "result": "ok"})
    assert cli.main(["--socket", "sock", "status"]) == 0
    assert cli.main(["--socket", "sock", "word", "list"]) == 0
    assert cli.main(["--socket", "sock", "word", "enable", "gaid"]) == 0
    assert cli.main(["--socket", "sock", "word", "disable", "gaid"]) == 0
    assert cli.main(["--socket", "sock", "inbox", "--limit", "5"]) == 0
    assert cli.main(["--socket", "sock", "flows", "--limit", "3"]) == 0
    assert cli.main(["--socket", "sock", "flows"]) == 0

    spec = make_spec()
    spec_path = tmp_path / "word.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    assert cli.main(["--socket", "sock", "word", "add", str(spec_path)]) == 0
    assert (
        cli.main(
            ["--socket", "sock", "word", "add", str(spec_path), "--replace"]
        )
        == 0
    )

    assert calls == [
        (Path("sock"), {"cmd": "status"}),
        (Path("sock"), {"cmd": "word.list"}),
        (Path("sock"), {"cmd": "word.set_active", "key": "gaid", "active": True}),
        (Path("sock"), {"cmd": "word.set_active", "key": "gaid", "active": False}),
        (Path("sock"), {"cmd": "inbox.recent", "limit": 5}),
        (Path("sock"), {"cmd": "flows.recent", "limit": 3}),
        (Path("sock"), {"cmd": "flows.recent", "limit": 20}),
        (Path("sock"), {"cmd": "word.add", "spec": spec, "replace": False}),
        (Path("sock"), {"cmd": "word.add", "spec": spec, "replace": True}),
    ]


def test_cli_check_remains_offline(monkeypatch, capsys, tmp_path):
    def fail_call(*args, **kwargs):
        raise AssertionError("check must not call the admin socket")

    monkeypatch.setattr(cli.admin, "call", fail_call)
    spec = make_spec()
    spec_path = tmp_path / "word.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    assert cli.main(["check", str(spec_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"ok": True, "key": spec["key"], "aliases": list(spec["aliases"])}


# ---------------------------------------------------------------------------
# Unix-socket envelope integration, runs only where supported
# ---------------------------------------------------------------------------

_HAS_UNIX_SOCKETS = (
    os.name != "nt"
    and hasattr(socket, "AF_UNIX")
    and hasattr(socketserver, "ThreadingUnixStreamServer")
)


@pytest.mark.skipif(not _HAS_UNIX_SOCKETS, reason="Unix admin sockets not supported here")
def test_unix_socket_admin_envelope_for_token_commands(tmp_path):
    tests_db = Store(tmp_path / "socket_tokens.db")
    clock = [1000.0]
    changed = []
    sock_path = tmp_path / "admin.sock"
    try:
        thread = admin.serve(sock_path, tests_db, lambda: clock[0], lambda: changed.append(True))
        try:
            assert thread.is_alive()

            created_env = admin.call(
                sock_path,
                {"cmd": "token.create", "name": "cli admin", "scopes": ["admin"]},
            )
            assert list(created_env) == ["ok", "result"]
            assert created_env["ok"] is True
            plaintext = created_env["result"]["token"]
            record = created_env["result"]["record"]
            assert record["created_at"] == 1000.0
            assert changed == []

            listed_env = admin.call(sock_path, {"cmd": "token.list"})
            assert listed_env == {"ok": True, "result": [record]}
            assert plaintext not in json.dumps(listed_env)
            assert "token_hash" not in json.dumps(listed_env)

            clock[0] = 2000.0
            revoked_env = admin.call(
                sock_path, {"cmd": "token.revoke", "token_id": record["id"]}
            )
            assert revoked_env == {"ok": True, "result": {"deleted": True}}
            assert (
                admin.call(
                    sock_path, {"cmd": "token.revoke", "token_id": str(record["id"])}
                )
                == {"ok": True, "result": {"deleted": False}}
            )

            bad_id = admin.call(
                sock_path, {"cmd": "token.revoke", "token_id": "SECRET_PATH_ID"}
            )
            assert bad_id["ok"] is False
            assert "SECRET_PATH_ID" not in bad_id["error"]
            bad_field = admin.call(
                sock_path,
                {
                    "cmd": "token.create",
                    "name": "SECRET_NAME",
                    "scopes": ["read"],
                    "extra": "SECRET_EXTRA",
                },
            )
            assert bad_field == {"ok": False, "error": "unknown request field"}

            # Legacy status still uses the same envelope and the injected clock.
            status_env = admin.call(sock_path, {"cmd": "status"})
            assert status_env["ok"] is True
            assert status_env["result"]["now"] == 2000.0
        finally:
            # The server thread is daemonized; closing the DB here would race on Unix.
            pass
    finally:
        tests_db.close()


@pytest.mark.skipif(not _HAS_UNIX_SOCKETS, reason="Unix admin sockets not supported here")
def test_unix_socket_cli_token_create_and_revoke(tmp_path, capsys):
    tests_db = Store(tmp_path / "cli_tokens.db")
    sock_path = tmp_path / "admin.sock"
    try:
        admin.serve(sock_path, tests_db, lambda: 555.0, lambda: None)
        rc = cli.main(
            [
                "--socket",
                str(sock_path),
                "token",
                "create",
                "cli-created",
                "--scope",
                "read",
                "--scope",
                "write",
            ]
        )
        assert rc == 0
        created = json.loads(capsys.readouterr().out)
        assert created["ok"] is True
        plaintext = created["result"]["token"]
        record = created["result"]["record"]
        assert record["name"] == "cli-created"
        assert record["scopes"] == ["read", "write"]
        assert record["created_at"] == 555.0

        assert cli.main(["--socket", str(sock_path), "token", "list"]) == 0
        listed = capsys.readouterr().out
        assert plaintext not in listed
        assert json.loads(listed) == {"ok": True, "result": [record]}

        assert (
            cli.main(
                ["--socket", str(sock_path), "token", "revoke", str(record["id"])]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out) == {
            "ok": True,
            "result": {"deleted": True},
        }
        assert (
            cli.main(
                ["--socket", str(sock_path), "token", "revoke", str(record["id"])]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out) == {
            "ok": True,
            "result": {"deleted": False},
        }
        assert (
            cli.main(["--socket", str(sock_path), "token", "revoke", "SECRET_BAD"])
            == 1
        )
        failed = json.loads(capsys.readouterr().out)
        assert failed["ok"] is False
        assert "SECRET_BAD" not in failed["error"]
    finally:
        tests_db.close()
