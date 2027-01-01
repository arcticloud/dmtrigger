"""Admin commands (word registry, status). Served on a Unix socket: root, the service user and, when
DMTRIGGER_ADMIN_GROUP is set, that group (mode 0660) for another program on the server, which may only run
GROUP_COMMANDS: root and the service user keep every command.

Protocol: one JSON object per connection, one JSON answer. No network listener, no auth tokens to leak.
"""
from __future__ import annotations

import functools
import json
import logging
import os
import re
import socket
import socketserver
import struct
import threading
from pathlib import Path

from . import audit, words
from .api_tokens import TokenError, create_token, list_tokens, revoke_token
from .api_runs import list_runs
from .flow_defs import FlowError, get_flow, publish, save_flow
from .inbox import list_threads
from .segments import list_contacts
from .store import Store

log = logging.getLogger("dmtrigger.admin")
MAX_REQ = 256 * 1024
MAX_TOKEN_ID = (1 << 63) - 1
_ASCII_DECIMAL = re.compile(r"[0-9]+")
_TOKEN_CREATE_KEYS = frozenset(("cmd", "name", "scopes"))
_TOKEN_LIST_KEYS = frozenset(("cmd",))
_TOKEN_REVOKE_KEYS = frozenset(("cmd", "token_id"))
# What another program in the admin group needs. Everything else, new commands included, is for the owner.
GROUP_COMMANDS = frozenset(("status", "word.add", "word.list", "word.set_active", "flows.recent"))


class AdminError(Exception):
    pass


def word_add(db: Store, raw_spec: dict, *, replace: bool = False, now: float = 0.0) -> dict:
    try:
        return words.add(db, raw_spec, replace=replace, now=now)
    except words.WordError as exc:
        raise AdminError(exc.message) from None


def word_list(db: Store) -> list[dict]:
    return words.list_words(db)


def word_set_active(db: Store, key: str, active: bool) -> dict:
    try:
        return words.set_active(db, key, active)
    except words.WordError as exc:
        raise AdminError(exc.message) from None


def _check_exact_fields(req: dict, allowed: frozenset[str]) -> None:
    for key in req:
        if key not in allowed:
            raise AdminError("unknown request field")
    for key in allowed:
        if key not in req:
            raise AdminError("missing request field")


def parse_token_id(raw: object) -> int:
    """Return a positive signed-64-bit SQLite integer from an int or ASCII decimal string."""
    if isinstance(raw, bool):
        raise TokenError("token_id must be a positive SQLite-range integer")
    if isinstance(raw, int):
        if raw < 1:
            raise TokenError("token_id must be a positive SQLite-range integer")
        if raw > MAX_TOKEN_ID:
            raise TokenError("token_id is out of range")
        return raw
    if isinstance(raw, str) and _ASCII_DECIMAL.fullmatch(raw) is not None:
        digits = raw.lstrip("0") or "0"
        bound = str(MAX_TOKEN_ID)
        if len(digits) > len(bound) or (len(digits) == len(bound) and digits > bound):
            raise TokenError("token_id is out of range")
        value = int(digits)
        if value < 1:
            raise TokenError("token_id must be a positive SQLite-range integer")
        return value
    raise TokenError("token_id must be a positive SQLite-range integer")


def token_create(db: Store, name: object, scopes: object, *, now: float, shared: object = False) -> dict:
    try:
        return create_token(db, name, scopes, now=now, shared=shared)
    except TokenError as exc:
        raise AdminError(str(exc)) from None


def token_list(db: Store) -> list[dict]:
    return list_tokens(db)


def token_revoke(db: Store, raw_id: object, *, now: float, tell=None) -> dict:
    try:
        token_id = parse_token_id(raw_id)
    except TokenError as exc:
        raise AdminError(str(exc)) from None
    deleted = bool(revoke_token(db, token_id, now=now))
    elsewhere = tell(db, token_id, now) if tell else None
    return {"deleted": deleted, **({"open_elsewhere": elsewhere} if elsewhere else {})}


def status(db: Store, now: float) -> dict:
    return {
        "pause_all_until": db.get_state("pause_all_until", 0),
        "pause_private_until": db.get_state("pause_private_until", 0),
        "pause_messages_until": db.get_state("pause_messages_until", 0),
        "private_ramp": db.get_state("private_ramp"),
        "token_blocked": bool(db.get_state("token_blocked")),
        "now": now,
        "last_webhook_at": (db.q1("SELECT MAX(received_at) t FROM inbox") or {"t": None})["t"],
        "inbox_errors_24h": db.q1("SELECT COUNT(*) n FROM inbox WHERE error IS NOT NULL AND received_at>?",
                                  (now - 86400,))["n"],
        "jobs": {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")},
        "flows_24h": {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM flows WHERE created_at>? "
                                                       "GROUP BY state", (now - 86400,))},
        "sends_1h": {r["kind"]: r["n"] for r in db.q("SELECT kind, COUNT(*) n FROM sends WHERE ok=1 AND at>? "
                                                     "GROUP BY kind", (now - 3600,))},
    }


def recent_flows(db: Store, limit: int = 20) -> list[dict]:
    rows = db.q("SELECT f.id, w.key, f.source, f.username, f.state, f.greeting_idx, f.created_at, f.delivered_at "
                "FROM flows f JOIN words w ON w.id=f.word_id ORDER BY f.id DESC LIMIT ?", (max(1, min(limit, 200)),))
    return [dict(r) for r in rows]


def inbox_recent(db: Store, limit: int = 20) -> list[dict]:
    """Shape of recent webhooks without message texts: which fields Meta actually sends."""
    out = []
    for r in db.q("SELECT id, received_at, error, body FROM inbox ORDER BY id DESC LIMIT ?", (max(1, min(limit, 100)),)):
        shape = []
        try:
            env = json.loads(bytes(r["body"]).decode("utf-8"))
            for e in env.get("entry") or []:
                for k in ("changes", "messaging", "standby"):
                    for item in e.get(k) or []:
                        if k == "changes":
                            shape.append(f"changes:{item.get('field')}")
                        else:
                            kinds = [x for x in ("message", "postback", "read", "reaction", "referral") if x in item]
                            pb = (item.get("postback") or {}).get("payload", "")
                            echo = bool((item.get("message") or {}).get("is_echo"))
                            shape.append(f"{k}:{','.join(kinds)}{':echo' if echo else ''}{':' + pb[:40] if pb else ''}")
        except Exception as exc:
            shape.append(type(exc).__name__)
        out.append({"id": r["id"], "at": r["received_at"], "error": r["error"], "shape": shape})
    return out


# What the journal calls the commands that change something, and what each of them changed.
_JOURNAL = {
    "word.add": ("word.publish", lambda req, out: out["key"]),
    "word.set_active": ("word.switch", lambda req, out: out["key"]),
    "flow.save": ("flow.save", lambda req, out: out["id"]),
    "flow.publish": ("flow.publish", lambda req, out: req["id"]),
    "token.create": ("key.create", lambda req, out: out["record"]["id"]),
    "token.revoke": ("key.close", lambda req, out: parse_token_id(req["token_id"])),
}
_SERVER = {"name": "server", "role": "server"}


def _journalled(run):
    """Write down what the command changed, once it has succeeded."""
    @functools.wraps(run)
    def dispatch(db: Store, req: dict, now: float, *, tell=None) -> object:
        result = run(db, req, now, tell=tell)
        if req["cmd"] in _JOURNAL:
            action, object_of = _JOURNAL[req["cmd"]]
            audit.note(db, _SERVER, action, lambda: object_of(req, result), now)
        return result
    return dispatch


@_journalled
def dispatch(db: Store, req: dict, now: float, *, tell=None) -> object:
    """``tell``: api_accounts.closing()."""
    if not isinstance(req, dict):
        raise AdminError("request must be an object")
    cmd = req.get("cmd")
    if cmd == "status":
        return status(db, now)
    if cmd == "word.add":
        return word_add(db, req.get("spec") or {}, replace=bool(req.get("replace")), now=now)
    if cmd == "word.list":
        return word_list(db)
    if cmd == "word.export":
        _check_exact_fields(req, frozenset({"cmd"}))
        return words.export(db)
    if cmd == "word.set_active":
        return word_set_active(db, str(req.get("key")), bool(req.get("active")))
    if cmd == "inbox.recent":
        return inbox_recent(db, int(req.get("limit") or 20))
    if cmd == "flows.recent":
        return recent_flows(db, int(req.get("limit") or 20))
    if cmd in ("contacts.list", "runs.list", "inbox.threads"):
        limit = max(1, min(int(req.get("limit", 20)), 100))
        inspect = {"contacts.list": list_contacts, "runs.list": list_runs,
                   "inbox.threads": list_threads}[cmd]
        return inspect(db, limit=limit)
    if cmd == "flow.save":
        _check_exact_fields(req, frozenset({"cmd", "spec", "replace"}))
        if type(req["replace"]) is not bool:
            raise AdminError("replace must be a boolean")
        try:
            return save_flow(db, req["spec"], create=not req["replace"], now=now)
        except FlowError as exc:
            raise AdminError(exc.message) from None
    if cmd in ("flow.publish", "flow.export"):
        _check_exact_fields(req, frozenset({"cmd", "id"}))
        try:
            if cmd == "flow.export":
                return get_flow(db, req["id"])["draft"]
            return publish(db, req["id"], now=now)
        except FlowError as exc:
            raise AdminError(exc.message) from None
    if cmd == "token.create":
        _check_exact_fields(req, _TOKEN_CREATE_KEYS | ({"shared"} & req.keys()))
        return token_create(db, req["name"], req["scopes"], now=now, shared=req.get("shared", False))
    if cmd == "token.list":
        _check_exact_fields(req, _TOKEN_LIST_KEYS)
        return token_list(db)
    if cmd == "token.revoke":
        _check_exact_fields(req, _TOKEN_REVOKE_KEYS)
        return token_revoke(db, req["token_id"], now=now, tell=tell)
    raise AdminError(f"unknown command {cmd!r}")


def _share_socket(path: Path) -> None:
    """Give the group named in DMTRIGGER_ADMIN_GROUP access to the admin socket (chgrp + 0660).

    Fail closed: any error keeps the socket at 0600 and the service running. grp is imported
    lazily so this module still imports on Windows (no grp, no os.chown there).
    """
    name = os.environ.get("DMTRIGGER_ADMIN_GROUP", "")
    if not name:
        return
    try:
        import grp

        gid = grp.getgrnam(name).gr_gid
        os.chown(path, -1, gid)
        os.chmod(path, 0o660)
    except Exception:
        log.exception("admin socket: cannot share with group %r, keeping 0600", name)


def _trusted(connection, seen: list | None = None) -> bool:
    """May the peer run every command? ``seen`` receives its uid for the log.

    Without DMTRIGGER_ADMIN_GROUP the socket is 0600, so only its owner and root get here. With it, whatever cannot
    be read means no. Only the two exact uids count: a peer from another user namespace shows up as 65534.
    """
    if not os.environ.get("DMTRIGGER_ADMIN_GROUP"):
        return True
    try:
        creds = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        uid = struct.unpack("3i", creds)[1]  # pid, uid, gid
        if seen is not None:
            seen.append(uid)
        return uid in (0, os.getuid())
    except Exception:
        return False


def _authorize(req: object, trusted: bool, uid: int | None = None) -> None:
    if trusted:
        return
    cmd = req.get("cmd") if isinstance(req, dict) else None
    if isinstance(cmd, str) and cmd in GROUP_COMMANDS:  # a list or a dict is unhashable
        return
    log.warning("admin socket: refused command %s for uid %s",
                repr(cmd[:40]) if isinstance(cmd, str) else "(none)", uid)
    raise AdminError("not allowed for this user")


class AdminServer:
    """Stoppable handle for the admin Unix-socket server.

    Keeps the legacy ``is_alive()`` interface of the server thread while
    allowing the serve loop to be stopped, joined, closed and its socket path
    removed on Unix.
    """

    def __init__(self, path: Path, srv: socketserver.BaseServer, thread: threading.Thread) -> None:
        self.path = path
        self._srv = srv
        self._thread = thread
        self._lock = threading.Lock()
        self._shutdown_called = False
        self._closed = False

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def shutdown(self) -> None:
        with self._lock:
            if self._shutdown_called:
                return
            self._shutdown_called = True
        self._srv.shutdown()

    def join(self, timeout: float | None = None) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout)

    def server_close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._srv.server_close()
        finally:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                log.exception("admin socket: cannot remove %s", self.path)

    def close(self, timeout: float | None = None) -> None:
        self.shutdown()
        self.join(timeout)
        self.server_close()


def serve(path: Path, db: Store, clock, on_change, *, tell=None) -> AdminServer:
    path = Path(path)
    if path.exists():
        path.unlink()

    class H(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.request.settimeout(10)
            seen: list[int] = []
            trusted = _trusted(self.request, seen)
            raw = self.rfile.readline(MAX_REQ)
            try:
                req = json.loads(raw.decode("utf-8"))
                _authorize(req, trusted, seen[0] if seen else None)
                out = {"ok": True, "result": dispatch(db, req, clock(), tell=tell)}
                if str(req.get("cmd", "")).startswith("word."):
                    on_change()
            except AdminError as e:
                out = {"ok": False, "error": str(e)}
            except Exception as e:
                log.exception("admin command failed")
                out = {"ok": False, "error": type(e).__name__}
            self.wfile.write(json.dumps(out, ensure_ascii=False).encode("utf-8") + b"\n")

    old = os.umask(0o177)  # the socket is 0600 from the start
    try:
        srv = socketserver.ThreadingUnixStreamServer(str(path), H)
    finally:
        os.umask(old)
    # Request handlers are drained by server_close() before the Store is closed.
    srv.daemon_threads = False
    try:
        _share_socket(path)
        t = threading.Thread(target=srv.serve_forever, name="admin", daemon=True)
        t.start()
    except BaseException:
        srv.server_close()
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return AdminServer(path, srv, t)


def call(path: Path, req: dict, timeout: float = 30) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(path))
    with s:
        s.sendall(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode("utf-8"))
