"""_share_socket: DMTRIGGER_ADMIN_GROUP gives the admin socket to a group (0660), fail closed."""

import os

import pytest

pytest.importorskip("grp")  # no grp/os.chown on Windows; admin.py imports grp lazily for this

from dmtrigger.admin import _share_socket  # noqa: E402


def _sock(tmp_path):
    """Stand-in for the freshly bound socket: 0600, like created under umask 0077."""
    p = tmp_path / "admin.sock"
    p.touch()
    os.chmod(p, 0o600)
    return p


def test_group_set_chgrp_and_0660(tmp_path, monkeypatch):
    sock = _sock(tmp_path)
    monkeypatch.setenv("DMTRIGGER_ADMIN_GROUP", "helpers")
    monkeypatch.setattr("grp.getgrnam", lambda name: type("g", (), {"gr_gid": 4242}))
    chown = []
    monkeypatch.setattr(os, "chown", lambda p, uid, gid: chown.append((str(p), uid, gid)))
    _share_socket(sock)
    assert os.stat(sock).st_mode & 0o777 == 0o660
    assert chown == [(str(sock), -1, 4242)]


def test_group_unset_keeps_0600(tmp_path, monkeypatch):
    sock = _sock(tmp_path)
    monkeypatch.delenv("DMTRIGGER_ADMIN_GROUP", raising=False)
    calls = []
    monkeypatch.setattr("grp.getgrnam", lambda name: calls.append("getgrnam"))
    monkeypatch.setattr(os, "chown", lambda *a: calls.append("chown"))
    _share_socket(sock)
    assert os.stat(sock).st_mode & 0o777 == 0o600
    assert calls == []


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
