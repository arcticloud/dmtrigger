"""DMTRIGGER_ADMIN_GROUP gives the admin socket to a group (0660), and that group gets only a few commands."""

import ast
import importlib.util
import inspect
import io
import json
import logging
import os
import socket
import socketserver
import struct

import pytest

from dmtrigger import admin
from dmtrigger.admin import _share_socket
from dmtrigger.store import Store

# no grp/os.chown on Windows; admin.py imports grp lazily for this
needs_grp = pytest.mark.skipif(importlib.util.find_spec("grp") is None, reason="no Unix groups here")

GROUP = {"status", "word.add", "word.list", "word.set_active", "flows.recent"}
OWNER_ONLY = {"word.export", "inbox.recent", "inbox.threads", "contacts.list", "runs.list", "flow.save",
              "flow.publish", "flow.export", "token.create", "token.list", "token.revoke"}
OWN_UID = 61200
REFUSED = {"ok": False, "error": "not allowed for this user"}


def _sock(tmp_path):
    """Stand-in for the freshly bound socket: 0600, like created under umask 0077."""
    p = tmp_path / "admin.sock"
    p.touch()
    os.chmod(p, 0o600)
    return p


@needs_grp
def test_group_set_chgrp_and_0660(tmp_path, monkeypatch):
    sock = _sock(tmp_path)
    monkeypatch.setenv("DMTRIGGER_ADMIN_GROUP", "helpers")
    monkeypatch.setattr("grp.getgrnam", lambda name: type("g", (), {"gr_gid": 4242}))
    chown = []
    monkeypatch.setattr(os, "chown", lambda p, uid, gid: chown.append((str(p), uid, gid)))
    _share_socket(sock)
    assert os.stat(sock).st_mode & 0o777 == 0o660
    assert chown == [(str(sock), -1, 4242)]


@needs_grp
def test_group_unset_keeps_0600(tmp_path, monkeypatch):
    sock = _sock(tmp_path)
    monkeypatch.delenv("DMTRIGGER_ADMIN_GROUP", raising=False)
    calls = []
    monkeypatch.setattr("grp.getgrnam", lambda name: calls.append("getgrnam"))
    monkeypatch.setattr(os, "chown", lambda *a: calls.append("chown"))
    _share_socket(sock)
    assert os.stat(sock).st_mode & 0o777 == 0o600
    assert calls == []


@needs_grp
def test_unknown_group_keeps_0600_without_raising(tmp_path, monkeypatch):
    sock = _sock(tmp_path)
    monkeypatch.setenv("DMTRIGGER_ADMIN_GROUP", "nosuchgroup")

    def no_such_group(name):
        raise KeyError(name)

    monkeypatch.setattr("grp.getgrnam", no_such_group)
    chown = []
    monkeypatch.setattr(os, "chown", lambda *a: chown.append(a))
    _share_socket(sock)  # fail closed: logged, not raised
    assert os.stat(sock).st_mode & 0o777 == 0o600
    assert chown == []


class _Peer:
    """A connection as the request handler sees it; ``events`` records the order of what is read."""

    def __init__(self, creds, request=b""):
        self.creds = creds
        self.request = request
        self.events = []
        self.answer = b""

    def getsockopt(self, level, option, size):
        self.events.append("peer")
        if isinstance(self.creds, Exception):
            raise self.creds
        return self.creds

    def settimeout(self, seconds):
        pass

    def makefile(self, mode, buffering):
        events = self.events

        class Reader(io.BytesIO):
            def readline(self, *args):
                events.append("request")
                return super().readline(*args)

        return Reader(self.request)

    def sendall(self, data):
        self.answer += bytes(data)


def _creds(uid):
    return struct.pack("3i", 123, uid, 456)


def _line(req):
    return json.dumps(req).encode("utf-8") + b"\n"


@pytest.fixture
def shared(monkeypatch):
    """A Linux service with a shared socket, also on platforms that have neither call."""
    monkeypatch.setenv("DMTRIGGER_ADMIN_GROUP", "helpers")
    monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)
    monkeypatch.setattr(os, "getuid", lambda: OWN_UID, raising=False)


@pytest.mark.parametrize("creds, trusted", [
    (_creds(0), True),
    (_creds(OWN_UID), True),
    (_creds(OWN_UID + 1), False),
    (_creds(65534), False),  # overflow uid of a foreign user namespace
    (OSError("no peer"), False),
    (b"\0\0\0\0", False),
])
def test_only_root_and_the_service_user_are_trusted(shared, creds, trusted):
    assert admin._trusted(_Peer(creds)) is trusted


def test_missing_so_peercred_is_untrusted_only_for_a_shared_socket(shared, monkeypatch):
    monkeypatch.delattr(socket, "SO_PEERCRED")
    assert admin._trusted(_Peer(_creds(0))) is False
    monkeypatch.delenv("DMTRIGGER_ADMIN_GROUP")
    assert admin._trusted(_Peer(_creds(OWN_UID + 1))) is True


def _dispatch_commands():
    """Every string that dispatch() compares ``cmd`` with."""
    found = set()
    for node in ast.walk(ast.parse(inspect.getsource(admin.dispatch))):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "cmd":
            for part in node.comparators:
                found |= {c.value for c in ast.walk(part) if isinstance(c, ast.Constant)}
    return found


def test_every_command_is_listed_as_group_or_owner_only():
    assert admin.GROUP_COMMANDS == GROUP
    assert _dispatch_commands() == GROUP | OWNER_ONLY  # a new command has to be sorted into one of the two


def test_untrusted_peer_gets_the_group_commands_only():
    for cmd in GROUP:
        admin._authorize({"cmd": cmd}, False)
    refused = [{"cmd": cmd} for cmd in OWNER_ONLY | {"nope", "", None}]
    refused += [{}, [], "status", None, {"cmd": ["status"]}, {"cmd": {"status": 1}}]
    for req in refused:
        with pytest.raises(admin.AdminError, match="not allowed for this user"):
            admin._authorize(req, False)
    for cmd in OWNER_ONLY:
        admin._authorize({"cmd": cmd}, True)


def _serve_one(monkeypatch, tmp_path, db, peer):
    """Run the real request handler of serve() on a fake connection; returns (answer, on_change calls)."""
    handlers = []

    class Server:
        def __init__(self, address, handler):
            handlers.append(handler)

        def serve_forever(self):
            pass

    monkeypatch.setattr(socketserver, "ThreadingUnixStreamServer", Server, raising=False)
    changed = []
    admin.serve(tmp_path / "admin.sock", db, lambda: 100.0, lambda: changed.append(True))
    handlers[0](peer, "", None)
    return json.loads(peer.answer), changed


@pytest.mark.parametrize("cmd", ["token.create", "word.export"])
def test_handler_refuses_before_dispatch_and_logs_no_request_contents(shared, tmp_path, monkeypatch, caplog, cmd):
    db = Store(tmp_path / "a.db")
    try:
        peer = _Peer(_creds(OWN_UID + 1), _line({"cmd": cmd, "name": "SECRET_NAME", "scopes": ["admin"]}))
        with caplog.at_level(logging.WARNING, "dmtrigger.admin"):
            answer, changed = _serve_one(monkeypatch, tmp_path, db, peer)
        assert answer == REFUSED
        assert changed == []  # on_change would run for word.* if the command got through
        assert admin.token_list(db) == []
        assert peer.events == ["peer", "request"]  # read once, before the request
        refusals = [r.getMessage() for r in caplog.records if r.name == "dmtrigger.admin" and "refused" in r.msg]
        assert refusals == [f"admin socket: refused command {cmd!r} for uid {OWN_UID + 1}"]
        assert "SECRET_NAME" not in caplog.text
    finally:
        db.close()


@pytest.mark.parametrize("uid, cmd", [(OWN_UID + 1, "word.list"), (OWN_UID, "token.list"), (0, "token.list")])
def test_handler_lets_the_allowed_commands_through(shared, tmp_path, monkeypatch, uid, cmd):
    db = Store(tmp_path / "a.db")
    try:
        answer, _ = _serve_one(monkeypatch, tmp_path, db, _Peer(_creds(uid), _line({"cmd": cmd})))
        assert answer == {"ok": True, "result": []}
    finally:
        db.close()


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED") or not hasattr(os, "getuid") or os.getuid() == 0,
                    reason="needs Linux SO_PEERCRED and a user other than root")
def test_real_socket_reads_the_peer_uid(tmp_path, monkeypatch):
    monkeypatch.setenv("DMTRIGGER_ADMIN_GROUP", "nosuchgroup")  # the socket stays 0600, the peer is still checked
    db = Store(tmp_path / "a.db")
    path = tmp_path / "admin.sock"
    handle = admin.serve(path, db, lambda: 100.0, lambda: None)
    try:
        assert admin.call(path, {"cmd": "token.list"}) == {"ok": True, "result": []}
        other = os.getuid() + 1
        monkeypatch.setattr(os, "getuid", lambda: other)  # now the peer is somebody else
        assert admin.call(path, {"cmd": "token.list"}) == REFUSED
        assert admin.call(path, {"cmd": "status"})["ok"] is True
    finally:
        handle.close(timeout=5)
        db.close()
