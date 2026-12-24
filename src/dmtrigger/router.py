"""One Meta app for several customers: hands each request of Meta to the instance that it belongs to.

A Meta app has one webhook address, one login address and one address for each of its two forms. An instance serves one
account and stays separate, with its own database and port. This process stands in front of the instances on loopback:

GET  /webhook               Meta's handshake, answered here.
POST /webhook               Signature check, then each entry goes to the instance that knows its account id. The answer is
                            200 only when every instance has stored its part, otherwise Meta delivers again.
GET  /connect/callback      The part of the state before the dot names the instance, which checks the whole state itself.
POST /meta/deauthorize, /meta/data-deletion
                            Kept on disk until every instance has accepted them: each one knows whether it has the person.
GET  /meta/deletion-status  One combined status, which never tells who the customers are or how many there are.

The instances are listed in router.toml and are always on this computer. Setup: docs/router.md.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import logging
import os
import re
import secrets as pysecrets
import shutil
import signal
import socket
import sqlite3
import threading
import time
import tomllib
import urllib.parse
from argparse import Namespace
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Callable

from . import initialize
from .config import _ID, ROUTER_NAME, Secrets, check_base_url, load_secrets
from .connection import (_CODE, _USER_ID, CALLBACK_PATH, DEAUTHORIZE_PATH, DELETION_PATH, DELETION_STATUS_PATH,
                         IDENTITY_PATH, WEBHOOK_PATH, Reply, _sync_dir, _utc, identity_signature, parse_signed_request)
from .events import verify_signature
from .http_limits import BoundedHTTPServer, headers_done, limit_headers
from .webhook import BODY_AT_ONCE_S, BODY_READ_S, MAX_BODIES, MAX_BODY, MAX_FORM, READ_DEADLINE_S, REJECTED_EVERY_S

log = logging.getLogger("dmtrigger.router")

INSTANCE_TIMEOUT_S = 5
LOGIN_TIMEOUT_S = 90            # the instance asks Meta several times before it answers
MAX_WEBHOOKS = 64               # deliveries being passed on
MAX_PER_INSTANCE = 8            # of them for one instance, so that one that hangs cannot take all places
PLACE_WAIT_S = 0.5              # a burst waits this long for a place, but not for an instance that hangs
MAX_LOGINS = 8
MAX_LOGINS_PER_INSTANCE = 4
MAX_FORMS = 4
MAX_STATUS = 4
MAX_ANSWER = 64 * 1024          # of an instance
REFRESH_EVERY_S = 60
RECHECK_EVERY_S = 5             # an unknown account id makes the router ask the instances again, but not more often
WATCH_EVERY_S = 2
RETRY_FIRST_S = 30
RETRY_MOST_S = 3600
FORGET_REMOVED_S = 86400        # how long a request waits for an instance that is no longer in router.toml
FIRST_PORT = 8711
PANEL_FILES = Path("/opt/dmtrigger/webui")

_KEYS = {"listen_port", "public_url", "app_id", "config_id", "credentials_dir", "state_dir", "instance"}
# Never passed on: they belong to one connection, or this server writes its own.
_OWN_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-connection", "te", "trailer",
                "transfer-encoding", "upgrade", "server", "date", "content-length", "content-type"}
_PLAIN = "text/plain; charset=utf-8"
BAD_LOGIN = Reply(400, b"This login link is not valid any more. Open the panel and connect the account again.\n")
NO_ANSWER = Reply(503, b"The service does not answer right now. Open the panel and connect the account again.\n")
STATUS_TEXT = {
    "pending": "Status: in progress. The data is being deleted.",
    "failed": "Status: delayed. The deletion hit an error and the operator of this service has been notified to complete it.",
    "done": "Status: completed. The data this service held for this request has been deleted.",
    "not_found": "Status: completed. This service holds no data under the id in this request. If you have written to an "
                 "account and want that erased, please message the account.",
}


class RouterError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------- settings
@dataclass(frozen=True)
class Config:
    listen_port: int
    public_url: str
    app_id: str
    credentials_dir: Path
    state_dir: Path
    instances: tuple[tuple[str, int], ...]
    config_id: str = ""         # with it, new instances use the Unified login


def _port(value: object, name: str) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise RouterError(f"{name} must be a port number from 1 to 65535")
    return value


def parse_config(text: str, folder: Path) -> Config:
    raw = tomllib.loads(text)
    if unknown := raw.keys() - _KEYS:
        raise RouterError(f"unknown settings: {', '.join(sorted(unknown))}")
    if missing := {"listen_port", "public_url", "app_id"} - raw.keys():
        raise RouterError(f"missing settings: {', '.join(sorted(missing))}")
    listen_port = _port(raw["listen_port"], "listen_port")
    if not _ID.fullmatch(str(raw["app_id"])):
        raise RouterError("app_id is a number of 5 to 25 digits")
    config_id = str(raw.get("config_id", ""))
    if config_id and not _ID.fullmatch(config_id):
        raise RouterError("config_id is a number of 5 to 25 digits")
    folders = {}
    for key, default in (("credentials_dir", "credentials"), ("state_dir", "router-state")):
        value = raw.get(key, default)
        if not isinstance(value, str) or not value:
            raise RouterError(f"{key} must be a folder")
        folders[key] = folder / value
    entries = raw.get("instance", [])
    if not isinstance(entries, list):
        raise RouterError("instance must be written as [[instance]]")
    found: list[tuple[str, int]] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != {"name", "port"}:
            raise RouterError("every [[instance]] needs name and port, and nothing else")
        name = entry["name"]
        if not isinstance(name, str) or not ROUTER_NAME.fullmatch(name):
            raise RouterError("an instance name is 1 to 32 characters: lower-case letters, digits, - and _")
        found.append((name, _port(entry["port"], f"the port of {name}")))
    if len({name for name, _ in found}) != len(found):
        raise RouterError("two instances have the same name")
    if len({listen_port, *(port for _, port in found)}) != len(found) + 1:
        raise RouterError("two instances have the same port, or one has the port of the router")
    return Config(listen_port, check_base_url(raw["public_url"], "public_url"), str(raw["app_id"]),
                  folders["credentials_dir"], folders["state_dir"], tuple(found), config_id)


def load_config(path: Path) -> Config:
    return parse_config(path.read_text(encoding="utf-8"), path.parent)


def router_secrets(config: Config, directory: str | None = None) -> Secrets:
    return load_secrets(directory or os.environ.get("CREDENTIALS_DIRECTORY") or str(config.credentials_dir),
                        require_token=False)


# ---------------------------------------------------------------------------------------------------- instances
class Instance:
    def __init__(self, name: str, port: int):
        self.name = name
        self.port = port
        self.ids: frozenset[str] = frozenset()      # the last ones it told
        self.fresh = False                          # whether it answered when it was last asked
        self.introduced = False                     # it has proved to be an instance with this name
        self.hanging = False
        self.asking = threading.Lock()              # one question at a time, so an old answer never replaces a newer one
        self.places = threading.BoundedSemaphore(MAX_PER_INSTANCE)
        self.logins = threading.BoundedSemaphore(MAX_LOGINS_PER_INSTANCE)

    def call(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None,
             timeout: float = INSTANCE_TIMEOUT_S) -> tuple[int, list[tuple[str, str]], bytes]:
        """One request. Raises OSError, HTTPException or ValueError."""
        deadline = time.monotonic() + timeout
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, body, headers or {})
            sock = conn.sock                        # the response takes it away from the connection
            answer = conn.getresponse()
            chunks, size = [], 0
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                if not answer.isclosed():
                    sock.settimeout(left)
                chunk = answer.read1(65536)
                if not chunk:
                    return answer.status, answer.getheaders(), b"".join(chunks)
                size += len(chunk)
                if size > MAX_ANSWER:
                    raise ValueError("the answer is too long")
                chunks.append(chunk)
        finally:
            conn.close()


def _each(work: Callable, items: list) -> list:
    """The results of ``work`` for all items at the same time; None where it failed."""
    results = [None] * len(items)

    def one(index: int) -> None:
        try:
            results[index] = work(items[index])
        except Exception as exc:
            log.error("a step for one instance failed: %s", type(exc).__name__)

    if len(items) == 1:
        one(0)
        return results
    threads = []
    for index in range(len(items)):
        thread = threading.Thread(target=one, args=(index,), daemon=True)
        try:
            thread.start()
        except RuntimeError:                        # no more threads: this one counts as failed
            continue
        threads.append(thread)
    for thread in threads:
        thread.join()
    return results


# ---------------------------------------------------------------------------------------------------- Meta's forms on disk
class Requests:
    """Deauthorize and deletion requests. The signed request names a person, so it goes when nobody needs it any more."""

    def __init__(self, path: Path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        # No WAL, and deleted content is overwritten: a person's id must not stay behind in the file.
        self._con.executescript("""
            PRAGMA journal_mode=DELETE; PRAGMA secure_delete=ON; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS requests (
             id INTEGER PRIMARY KEY, kind TEXT NOT NULL, code_hash TEXT NOT NULL UNIQUE, signed_request TEXT,
             received_at REAL NOT NULL, finished_at REAL
            );
            CREATE TABLE IF NOT EXISTS parts (
             request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE, instance TEXT NOT NULL,
             code TEXT, status TEXT NOT NULL DEFAULT 'waiting' CHECK(status IN
             ('waiting','accepted','done','not_found','failed','removed')),
             attempts INTEGER NOT NULL DEFAULT 0, due_at REAL NOT NULL, missing_since REAL,
             PRIMARY KEY (request_id, instance)
            );
        """)
        if os.name == "posix":
            os.chmod(path, 0o600)

    def close(self) -> None:
        with self._lock:
            self._con.close()

    def q(self, sql: str, *args) -> list[sqlite3.Row]:
        with self._lock:
            return self._con.execute(sql, args).fetchall()

    def __enter__(self) -> sqlite3.Connection:
        """One transaction."""
        self._lock.acquire()
        try:
            self._con.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._lock.release()
            raise
        return self._con

    def __exit__(self, kind, *_) -> None:
        try:
            self._con.execute("COMMIT" if kind is None else "ROLLBACK")
        finally:
            self._lock.release()

    def add(self, kind: str, code_hash: str, signed_request: str, instances: list[str], now: float) -> None:
        """A repeated delivery changes nothing."""
        with self as c:
            new = c.execute("INSERT OR IGNORE INTO requests (kind, code_hash, signed_request, received_at) "
                            "VALUES (?, ?, ?, ?)", (kind, code_hash, signed_request, now))
            if new.rowcount == 1:
                c.executemany("INSERT INTO parts (request_id, instance, due_at) VALUES (?, ?, ?)",
                              [(new.lastrowid, name, now) for name in instances])
                self._settle(c, new.lastrowid, now)

    def update(self, request_id: int, instance: str, now: float, **values) -> None:
        with self as c:
            c.execute(f"UPDATE parts SET {', '.join(f'{key}=?' for key in values)} WHERE request_id=? AND instance=?",
                      (*values.values(), request_id, instance))
            self._settle(c, request_id, now)

    def _settle(self, c: sqlite3.Connection, request_id: int, now: float) -> None:
        left = {row["status"] for row in c.execute("SELECT status FROM parts WHERE request_id=?", (request_id,))}
        if "waiting" in left:
            return
        c.execute("DELETE FROM requests WHERE id=? AND kind='deauthorize'", (request_id,))
        c.execute("UPDATE requests SET signed_request=NULL WHERE id=?", (request_id,))
        if "accepted" not in left:
            c.execute("UPDATE requests SET finished_at=? WHERE id=? AND finished_at IS NULL", (now, request_id))


# ---------------------------------------------------------------------------------------------------- the work
class Router:
    def __init__(self, config: Config, secrets: Secrets, *, path: Path | None = None, state_dir: Path | None = None,
                 clock: Callable[[], float] = time.time):
        self.config = config
        self.path = path
        self.clock = clock
        self.stop = threading.Event()
        self.reload_now = threading.Event()
        self.wake = threading.Event()               # a new request of Meta waits for the instances
        self.instances: dict[str, Instance] = {name: Instance(name, port) for name, port in config.instances}
        self.requests = Requests((state_dir or config.state_dir) / "requests.db")
        self._secrets = secrets
        self._prefix = urllib.parse.urlsplit(config.public_url).path
        self._recheck_lock = threading.Lock()
        self._rechecked: float | None = None
        self._logins = 0                            # callbacks being passed on
        self._count_lock = threading.Lock()
        self._told: dict[str, tuple[float, int]] = {}
        self._stamp = self._file_stamp()

    def tell(self, level: int, key: str, text: str, *args) -> None:
        """Anybody, or an instance that is down, can cause the same line again and again: one a minute is enough."""
        now = time.monotonic()
        with self._count_lock:
            last, count = self._told.get(key, (None, 0))
            if last is not None and now - last < REJECTED_EVERY_S:
                self._told[key] = (last, count + 1)
                return
            self._told[key] = (now, 0)
        log.log(level, text + " (%d more since the last line)", *args, count)

    def local_path(self, path: str) -> str:
        """Path below public_url, whether or not the reverse proxy strips the prefix."""
        return path[len(self._prefix):] if self._prefix and path.startswith(self._prefix + "/") else path

    # ------------------------------------------------------------------ which account is where
    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            found = self.path.stat() if self.path is not None else None
        except OSError:
            return None
        return (found.st_mtime_ns, found.st_size) if found else None

    def reload(self) -> None:
        """Take the instances from router.toml again. A file with a mistake changes nothing."""
        stamp = self._file_stamp()
        try:
            config = load_config(self.path)
        except OSError as exc:
            self.tell(logging.ERROR, "read", "router.toml cannot be read: %s", type(exc).__name__)
            return
        except ValueError as exc:
            self._stamp = stamp
            log.error("router.toml has a mistake, the instances stay as they were: %s", exc)
            return
        self._stamp = stamp
        old = self.instances
        self.instances = {name: old[name] if name in old and old[name].port == port else Instance(name, port)
                          for name, port in config.instances}
        if (config.listen_port, config.public_url, config.app_id) != (
                self.config.listen_port, self.config.public_url, self.config.app_id):
            log.warning("only the instances were taken from the changed router.toml, the rest needs a restart")
        log.info("router.toml was read again: %d instances", len(self.instances))
        self.refresh([one for one in self.instances.values() if one is not old.get(one.name)])

    def refresh(self, instances: list[Instance] | None = None) -> None:
        """Ask the instances for their account ids."""
        chosen = list(self.instances.values()) if instances is None else instances
        if chosen:
            _each(self._ask, chosen)

    def _ask(self, one: Instance) -> None:
        with one.asking:
            now, nonce = int(self.clock()), pysecrets.token_hex(16)
            body = json.dumps({"timestamp": now, "nonce": nonce,
                               "signature": identity_signature(self._secrets.app_secret, one.name, now, nonce)})
            try:
                status, _, raw = one.call("POST", IDENTITY_PATH, body.encode(), {"Content-Type": "application/json"})
                if status != 200:
                    raise RouterError(f"status {status}")
                ids = json.loads(raw)["user_ids"]
                if not isinstance(ids, list) or not all(isinstance(i, str) and _USER_ID.fullmatch(i) for i in ids):
                    raise RouterError("bad ids")
            except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
                one.fresh = False
                self.tell(logging.WARNING, f"ask {one.name}", "instance %s did not tell its account: %s", one.name,
                          exc if isinstance(exc, RouterError) else type(exc).__name__)
                return
            one.ids, one.fresh, one.introduced = frozenset(ids), True, True

    def _owners(self, account_id: str) -> list[Instance]:
        return [one for one in list(self.instances.values()) if account_id in one.ids]

    def _recheck(self, account_ids: set[str]) -> bool:
        """Ask again because of ids with no or several owners. False: "nobody has this id" is not certain."""
        if not self._recheck_lock.acquire(blocking=False):
            return False                            # not waiting: an instance that hangs would hold up everybody
        try:
            if all(len(self._owners(i)) == 1 for i in account_ids):
                return True
            if self._rechecked is None or time.monotonic() - self._rechecked >= RECHECK_EVERY_S:
                self.refresh()
                self._rechecked = time.monotonic()
        finally:
            self._recheck_lock.release()
        return not self._logins and all(one.fresh for one in list(self.instances.values()))

    # ------------------------------------------------------------------ webhooks
    def webhook(self, raw: bytes, signature: str | None) -> int:
        if not any([verify_signature(secret, raw, signature) for secret in self._secrets.signing_secrets]):
            self.tell(logging.WARNING, "signature", "a webhook with a bad signature was rejected")
            return 401
        try:
            envelope = json.loads(raw.decode("utf-8"))
            entries = envelope["entry"]
        except (KeyError, TypeError, ValueError, RecursionError):
            entries = None
        if not isinstance(entries, list):
            self.tell(logging.WARNING, "envelope", "a signed webhook without entries was dropped")
            return 200
        ids = [_entry_id(entry) for entry in entries]
        doubtful = {i for i in ids if i and len(self._owners(i)) != 1}
        certain = self._recheck(doubtful) if doubtful else True
        owners = {i: self._owners(i) for i in set(ids) if i}
        parts: dict[Instance, list] = {}
        complete = True
        for account_id, entry in zip(ids, entries):
            found = owners.get(account_id, [])
            if len(found) == 1:
                parts.setdefault(found[0], []).append(entry)
            elif found:                             # guessing could show one customer the messages of another
                complete = False
                names = ", ".join(sorted(one.name for one in found))
                self.tell(logging.ERROR, f"twice {names}", "the same account is connected in several instances, "
                          "none of them gets its webhooks: %s", names)
            elif account_id and not certain:
                complete = False
                self.tell(logging.WARNING, "uncertain", "a webhook waits for an instance that does not answer")
            else:
                self.tell(logging.INFO, "unknown", "a webhook for an account that is not connected was dropped")
        jobs = []
        for one, own in parts.items():
            if len(own) == len(entries):
                jobs.append((one, raw, signature))
            else:
                body = _dump({**envelope, "entry": own})
                jobs.append((one, body, self._sign(body)))
        if jobs and not all(_each(self._pass_on, jobs)):
            complete = False
        return 200 if complete else 503

    def _sign(self, body: bytes) -> str:
        return "sha256=" + hmac.new(self._secrets.app_secret.encode(), body, hashlib.sha256).hexdigest()

    def _pass_on(self, job: tuple[Instance, bytes, str]) -> bool:
        one, body, signature = job
        if not one.places.acquire(timeout=0 if one.hanging else PLACE_WAIT_S):
            self.tell(logging.WARNING, f"busy {one.name}", "instance %s is busy, Meta will deliver again", one.name)
            return False
        try:
            status = one.call("POST", WEBHOOK_PATH, body, {"Content-Type": "application/json",
                                                           "X-Hub-Signature-256": signature})[0]
            one.hanging = False
            problem = "" if status == 200 else f"status {status}"
        except (OSError, http.client.HTTPException, ValueError) as exc:
            one.hanging = isinstance(exc, TimeoutError)
            problem = type(exc).__name__
        finally:
            one.places.release()
        if problem:
            self.tell(logging.WARNING, f"down {one.name}", "instance %s did not take a webhook, Meta will deliver "
                      "again: %s", one.name, problem)
        return not problem

    def handshake(self, query: dict[str, str]) -> Reply:
        challenge = query.get("hub.challenge", "")
        known = hmac.compare_digest(query.get("hub.verify_token", "").encode("utf-8", "replace"),
                                    self._secrets.verify_token.encode())
        if (query.get("hub.mode") == "subscribe" and known and challenge.isascii() and challenge.isdigit()
                and len(challenge) < 64):
            return Reply(200, challenge.encode())
        return Reply(403)

    # ------------------------------------------------------------------ login
    def callback(self, raw_query: str, query: dict[str, str]) -> tuple[Reply, list[tuple[str, str]]]:
        """The answer of the instance named in the state, and its headers."""
        name, dot, _ = query.get("state", "").partition(".")
        one = self.instances.get(name) if dot else None
        if one is None:
            return BAD_LOGIN, []
        if not one.logins.acquire(blocking=False):
            return NO_ANSWER, []
        with self._count_lock:
            self._logins += 1
        try:
            status, headers, body = one.call("GET", f"{CALLBACK_PATH}?{raw_query}", timeout=LOGIN_TIMEOUT_S)
            if status != 400:                       # an account may have been connected: its first webhooks come now
                self._ask(one)
        except (http.client.InvalidURL, UnicodeError):
            return BAD_LOGIN, []
        except (OSError, http.client.HTTPException, ValueError) as exc:
            log.warning("instance %s did not finish a login: %s", one.name, type(exc).__name__)
            return NO_ANSWER, []
        finally:
            with self._count_lock:
                self._logins -= 1
            one.logins.release()
        kind = next((value for key, value in headers if key.lower() == "content-type"), _PLAIN)
        return Reply(status, body, kind), [(k, v) for k, v in headers if k.lower() not in _OWN_HEADERS]

    # ------------------------------------------------------------------ Meta's forms
    def form(self, kind: str, body: bytes) -> Reply:
        """Answered as soon as the request is on disk; ``deliver`` brings it to the instances."""
        try:
            signed = urllib.parse.parse_qs(body.decode("ascii"), max_num_fields=10).get("signed_request", [None])[0]
        except ValueError:
            return Reply(403)
        data = parse_signed_request(signed, self._secrets.signing_secrets)
        if data is None:
            self.tell(logging.WARNING, "form", "a form with a bad signature was rejected")
            return Reply(403)
        user_id = data.get("user_id")
        if type(user_id) not in (str, int) or not _USER_ID.fullmatch(str(user_id)):
            return Reply(400)
        # Derived from the signed part, so a repeated delivery gets the same code, and nobody else can work it out.
        code = hmac.new(self._secrets.app_secret.encode(), f"dmtrigger-router-{kind}:{signed.split('.')[1]}".encode(),
                        hashlib.sha256).hexdigest()[:32]
        self.requests.add(kind, _hash(code), signed, list(self.instances), self.clock())
        self.wake.set()
        answer = {"ok": True} if kind == "deauthorize" else {
            "url": f"{self.config.public_url}{DELETION_STATUS_PATH}?code={code}", "confirmation_code": code}
        return Reply(200, json.dumps(answer).encode(), "application/json")

    def deliver(self) -> None:
        """Bring the stored requests to the instances that have not accepted them yet."""
        now = self.clock()
        self._look_for_removed(now)
        waiting: dict[str, list[sqlite3.Row]] = {}
        for row in self.requests.q(
                "SELECT p.request_id, p.instance, p.attempts, r.kind, r.signed_request FROM parts p "
                "JOIN requests r ON r.id=p.request_id WHERE p.status='waiting' AND p.due_at<=? ORDER BY r.id", now):
            if row["instance"] in self.instances:
                waiting.setdefault(row["instance"], []).append(row)
        if waiting:
            _each(self._deliver_to, list(waiting.values()))

    def _deliver_to(self, rows: list[sqlite3.Row]) -> None:
        one = self.instances.get(rows[0]["instance"])
        if one is None:
            return
        if not one.introduced:
            self._ask(one)                          # nothing about a person goes to a port that may be something else
        reachable = one.introduced
        for row in rows:
            code = None
            if reachable:
                try:
                    code = self._hand_over(one, row)
                except (OSError, http.client.HTTPException) as exc:
                    reachable = False               # the others wait as well, instead of a timeout for each
                    log.warning("instance %s did not take a request of Meta: %s", one.name, type(exc).__name__)
            now = self.clock()
            if code is None:
                pause = min(RETRY_MOST_S, RETRY_FIRST_S * 2 ** min(row["attempts"], 20))
                self.requests.update(row["request_id"], one.name, now, attempts=row["attempts"] + 1, due_at=now + pause)
            else:
                self.requests.update(row["request_id"], one.name, now, code=code or None,
                                     status="accepted" if code else "done")

    def _hand_over(self, one: Instance, row: sqlite3.Row) -> str | None:
        """The code the instance gave, "" for a request without one, None when it was not accepted."""
        path = DELETION_PATH if row["kind"] == "deletion" else DEAUTHORIZE_PATH
        body = urllib.parse.urlencode({"signed_request": row["signed_request"]}).encode()
        try:
            status, _, raw = one.call("POST", path, body, {"Content-Type": "application/x-www-form-urlencoded"})
            if status == 200:
                answer = json.loads(raw)
                if row["kind"] != "deletion" and answer["ok"] is True:
                    return ""
                if row["kind"] == "deletion" and _CODE.fullmatch(answer["confirmation_code"]):
                    return answer["confirmation_code"]
        except (KeyError, TypeError, ValueError):
            status = "unreadable"
        log.error("instance %s refused a request of Meta (%s), it is asked again later", one.name, status)
        return None

    def _look_for_removed(self, now: float) -> None:
        """An instance that is taken out of router.toml by mistake may come back, so its part is kept for a day."""
        for row in self.requests.q("SELECT request_id, instance, missing_since FROM parts "
                                   "WHERE status IN ('waiting','accepted')"):
            since = row["missing_since"]
            if row["instance"] in self.instances:
                if since is not None:
                    self.requests.update(row["request_id"], row["instance"], now, missing_since=None)
            elif since is None:
                self.requests.update(row["request_id"], row["instance"], now, missing_since=now)
            elif now - since >= FORGET_REMOVED_S:
                self.requests.update(row["request_id"], row["instance"], now, status="removed")
                log.warning("instance %s was removed before it finished a request of Meta: delete its data, "
                            "docs/router.md says how", row["instance"])

    def deletion_status(self, query: dict[str, str]) -> Reply:
        code = query.get("code", "")
        found = self.requests.q("SELECT id FROM requests WHERE kind='deletion' AND code_hash=?",
                                _hash(code)) if _CODE.fullmatch(code) else []
        if not found:
            return Reply(404, b"There is no data deletion request with this code.\n")
        request_id = found[0]["id"]
        parts = self.requests.q("SELECT * FROM parts WHERE request_id=? AND status='accepted'", request_id)
        if parts:
            _each(self._ask_status, parts)
        left = {row["status"] for row in self.requests.q("SELECT status FROM parts WHERE request_id=?", request_id)}
        request = self.requests.q("SELECT received_at, finished_at FROM requests WHERE id=?", request_id)[0]
        status = next((s for s in ("failed", "done") if s in left), "not_found")
        if "waiting" in left or "accepted" in left:
            status = "pending"
        lines = [f"Data deletion request {code}", STATUS_TEXT[status], f"Received: {_utc(request['received_at'])}"]
        if status != "pending":
            lines.append(f"Finished: {_utc(request['finished_at'])}")
        return Reply(200, ("\n".join(lines) + "\n").encode())

    def _ask_status(self, part: sqlite3.Row) -> None:
        one = self.instances.get(part["instance"])
        if one is None:
            return
        try:
            status, _, raw = one.call("GET", f"{DELETION_STATUS_PATH}?code={part['code']}")
        except (OSError, http.client.HTTPException, ValueError):
            return
        text = raw.decode("utf-8", "replace")
        if status != 200:
            return
        if "Status: delayed" in text:
            self.tell(logging.ERROR, f"delayed {one.name}", "instance %s could not finish a data deletion", one.name)
            result = "failed"
        elif "Status: completed" in text:
            result = "not_found" if "holds no data" in text else "done"
        else:
            return
        self.requests.update(part["request_id"], one.name, self.clock(), status=result)

    # ------------------------------------------------------------------ background
    def watch(self) -> None:
        """Thread: keeps the instances and their account ids up to date."""
        asked = None
        while not self.stop.is_set():
            try:
                if self.reload_now.is_set() or self._file_stamp() not in (None, self._stamp):
                    self.reload_now.clear()
                    self.reload()
                if asked is None or time.monotonic() - asked >= REFRESH_EVERY_S:
                    asked = time.monotonic()
                    self.refresh()
            except Exception as exc:
                log.error("looking after the instances failed: %s", type(exc).__name__)
            self.reload_now.wait(WATCH_EVERY_S)

    def deliver_forever(self) -> None:
        """Thread: brings Meta's forms to the instances."""
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self.deliver()
            except Exception as exc:
                log.error("passing on Meta's forms failed: %s", type(exc).__name__)
            self.wake.wait(RETRY_FIRST_S / 2)

    def close(self) -> None:
        self.stop.set()
        self.reload_now.set()
        self.wake.set()


def _entry_id(entry: object) -> str:
    value = entry.get("id") if isinstance(entry, dict) else None
    value = str(value) if type(value) in (str, int) else ""
    return value if _USER_ID.fullmatch(value) else ""


def _dump(envelope: dict) -> bytes:
    """The same envelope always gives the same bytes: the instance knows a repeated delivery by them."""
    try:
        return json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:                      # half of an emoji
        return json.dumps(envelope, separators=(",", ":")).encode("ascii")


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------- listener
class RouterServer(BoundedHTTPServer):
    max_connections = 128
    daemon_threads = True


def make_server(router: Router, port: int) -> RouterServer:
    slots = threading.BoundedSemaphore(MAX_WEBHOOKS)
    login_slots = threading.BoundedSemaphore(MAX_LOGINS)
    form_slots = threading.BoundedSemaphore(MAX_FORMS)
    status_slots = threading.BoundedSemaphore(MAX_STATUS)
    body_slots = threading.BoundedSemaphore(MAX_BODIES)

    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def version_string(self) -> str:
            return "dmtrigger"

        def setup(self) -> None:
            super().setup()
            limit_headers(self, READ_DEADLINE_S)

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
            self.close_connection = True
            self.request_version = "HTTP/1.0"       # an unreadable request counts as 0.9, which has no status line
            self._send(Reply(404 if code == 501 else int(code)))

        def _send(self, reply: Reply, headers: list[tuple[str, str]] | None = None) -> None:
            self.send_response(reply.status)
            if headers is None:
                headers = [("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
                           ("X-Content-Type-Options", "nosniff")]
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Type", reply.content_type)
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            if reply.body and self.command != "HEAD":
                self.wfile.write(reply.body)

        def _work(self, places: threading.BoundedSemaphore, work: Callable, *args) -> None:
            if not places.acquire(blocking=False):
                return self._send(Reply(503))
            try:
                answer = work(*args)
            except sqlite3.Error as exc:
                log.error("the file with Meta's requests failed: %s", type(exc).__name__)
                answer = Reply(503)
            finally:
                places.release()
            self._send(*(answer if isinstance(answer, tuple) else (answer,)))

        def do_GET(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            try:
                url = urllib.parse.urlsplit(self.path)
                query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query, max_num_fields=50).items()}
            except ValueError:
                return self._send(Reply(400))
            path = router.local_path(url.path)
            if path == WEBHOOK_PATH:
                return self._send(router.handshake(query))
            if path == CALLBACK_PATH:
                return self._work(login_slots, self._callback, url.query, query)
            if path == DELETION_STATUS_PATH:
                return self._work(status_slots, router.deletion_status, query)
            self._send(Reply(200, b"ok") if path == "/health" else Reply(404))

        def _callback(self, raw_query: str, query: dict[str, str]):
            reply, headers = router.callback(raw_query, query)
            return (reply, headers) if headers else reply

        def do_POST(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            try:
                path = router.local_path(urllib.parse.urlsplit(self.path).path)
            except ValueError:
                return self._send(Reply(400))
            kind = {DEAUTHORIZE_PATH: "deauthorize", DELETION_PATH: "deletion"}.get(path)
            if kind is None and path != WEBHOOK_PATH:
                return self._send(Reply(404))
            raw = self._body(MAX_FORM if kind else MAX_BODY)
            if raw is None:
                return None
            if kind:
                return self._work(form_slots, router.form, kind, raw)
            signature = self.headers.get("X-Hub-Signature-256")
            self._work(slots, lambda: Reply(router.webhook(raw, signature)))

        # The same as in webhook.py: the body comes first and never holds one of the places for the work.
        def _read(self, n: int, seconds: float, chunks: list[bytes]) -> bytes | None:
            deadline = time.monotonic() + seconds
            got = sum(map(len, chunks))
            while got < n:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.connection.settimeout(left)
                chunk = self.rfile.read1(min(65536, n - got))
                if not chunk:
                    return None
                chunks.append(chunk)
                got += len(chunk)
            return b"".join(chunks)

        def _body(self, most: int) -> bytes | None:
            """The body of a POST; None when the request was already answered with an error."""
            lengths = self.headers.get_all("Content-Length", [])
            size = lengths[0].strip() if lengths else ""
            if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1:
                return self._send(Reply(400))
            if not lengths:
                return self._send(Reply(411))
            if not (size.isascii() and size.isdigit()):
                return self._send(Reply(400))
            n = int(size) if len(size) < 20 else most + 1
            if n > most:
                return self._send(Reply(413))
            chunks: list[bytes] = []
            try:
                raw = self._read(n, BODY_AT_ONCE_S, chunks)
            except OSError:
                raw = None
            if raw is None:
                if not body_slots.acquire(blocking=False):
                    return self._send(Reply(503))
                try:
                    raw = self._read(n, BODY_READ_S, chunks)
                except OSError:
                    raw = None
                finally:
                    body_slots.release()
            self.connection.settimeout(self.timeout)        # the answer does not share the time of the body
            if raw is None:
                self._send(Reply(408))
            return raw

        def log_message(self, *args) -> None:  # no query strings or bodies in logs
            pass

    return RouterServer(("127.0.0.1", port), Handler)


def serve(path: Path, secrets_dir: str | None = None) -> int:
    config = load_config(path)
    router = Router(config, router_secrets(config, secrets_dir), path=path,
                    state_dir=Path(os.environ["STATE_DIRECTORY"]) if os.environ.get("STATE_DIRECTORY") else None)
    try:
        server = make_server(router, config.listen_port)

        def bye(*_) -> None:
            router.close()
            threading.Thread(target=server.shutdown, name="shutdown", daemon=True).start()

        signal.signal(signal.SIGTERM, bye)
        signal.signal(signal.SIGINT, bye)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, lambda *_: router.reload_now.set())
        for work in (router.watch, router.deliver_forever):
            threading.Thread(target=work, name=work.__name__, daemon=True).start()
        log.info("listening on 127.0.0.1:%d for %d instances", config.listen_port, len(router.instances))
        server.serve_forever()
        server.server_close()
    finally:
        router.close()
        router.requests.close()
    return 0


# ---------------------------------------------------------------------------------------------------- a new customer
def _is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _free_pair(config: Config, folder: Path) -> tuple[int, int]:
    """Two ports in a row that neither run now nor belong to an instance that is stopped."""
    taken = {config.listen_port}
    for _, port in config.instances:
        taken |= {port, port + 1}
    for settings in folder.glob("*/account.toml"):
        try:
            raw = tomllib.loads(settings.read_text(encoding="utf-8"))
            taken |= {raw.get("listen_port"), raw.get("control", {}).get("port")}
        except (OSError, ValueError, AttributeError):
            continue
    for port in range(FIRST_PORT, 65535, 2):
        if not {port, port + 1} & taken and _is_free(port) and _is_free(port + 1):
            return port, port + 1
    raise RouterError("there is no free pair of ports")


def _replace_text(path: Path, text: str) -> None:
    """Replace a settings file in one step; its owner and mode stay as they were."""
    before = path.stat()
    tmp = path.with_name(f".{path.name}.{pysecrets.token_hex(6)}")
    try:
        with open(tmp, "x", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, before.st_mode & 0o777)
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            os.chown(tmp, before.st_uid, before.st_gid)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _sync_dir(path.parent)


def add(a: Namespace, out: Callable[[str], None] = print) -> int:
    """`router add`: create the folder of a new instance and enter it in router.toml."""
    path = Path(a.config).resolve()
    lock = path.with_name(path.name + ".lock")
    locked, root = False, None
    try:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            locked = True
        except FileExistsError:
            raise RouterError(f"another command is changing the file. If that is not so, delete {lock}") from None
        text = path.read_text(encoding="utf-8")
        config = parse_config(text, path.parent)
        folder = path.parent / "instances"
        if a.name in dict(config.instances) or initialize._NAME.fullmatch(a.name) and (folder / a.name).exists():
            raise RouterError(f"there is already an instance with the name {a.name}")
        secrets = router_secrets(config, a.secrets)
        port, panel_port = _free_pair(config, folder)
        said: list[str] = []
        new = folder / a.name if initialize._NAME.fullmatch(a.name) else None
        root = new
        status = initialize.run(Namespace(
            dir=str(new or folder), name=a.name, username=a.username, app_id=config.app_id, app_secret=secrets.app_secret,
            app_secret_file=None, public_url=config.public_url, panel_url=a.panel_url or f"http://127.0.0.1:{panel_port}",
            login="unified" if config.config_id else "instagram", config_id=config.config_id or None,
            dry_run=a.dry_run, docker=False, force=False, listen_port=port, control_port=panel_port, router_name=a.name,
            static_dir=str(PANEL_FILES) if (PANEL_FILES / "index.html").is_file() else None), out=said.append)
        if status != 0:
            raise RouterError(said[-1].removeprefix("dmtrigger init: "))
        for folder_ in (folder, new):               # the service runs as another user and has to read account.toml
            os.chmod(folder_, 0o755)
        # systemd's LoadCredential needs the file; an empty one means that no key opens several panels
        initialize.write_private(new / "credentials" / "panel_secret", b"")
        if secrets.meta_app_secret:
            initialize.write_private(new / "credentials" / "meta_app_secret", secrets.meta_app_secret.encode())
        text = f'{text.rstrip()}\n\n[[instance]]\nname = "{a.name}"\nport = {port}\n'
        if (a.name, port) not in parse_config(text, path.parent).instances:
            raise RouterError("the instance could not be entered")
        _replace_text(path, text)
        root = None                                 # from here on the folder belongs to the instance
    except (OSError, ValueError, RuntimeError) as exc:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)
        reason = f"{exc.strerror}: {exc.filename}" if isinstance(exc, OSError) else exc
        out(f"router add: {reason}")
        return 1
    finally:
        if locked:
            lock.unlink(missing_ok=True)
    account = new / "account.toml"
    out(f"""The instance {a.name} is in {new} and in {path.name}. The router finds it by itself.

Start it now. With systemd:
  ln -sT "{account}" /etc/dmtrigger/{a.name}.toml
  ln -sT "{new / "credentials"}" /etc/dmtrigger/secrets/{a.name}
  systemctl enable --now dmtrigger@{a.name}
Create the key for the panel:
  python3 -I /opt/dmtrigger/bin/dmtrigger-run --socket /run/dmtrigger/{a.name}/admin.sock token create owner --scope admin

Without systemd:
  dmtrigger serve --account "{account}" --secrets "{new / "credentials"}"
  dmtrigger --socket "{new / "run" / "admin.sock"}" token create owner --scope admin

The panel listens on 127.0.0.1:{panel_port}. Point {a.panel_url or "your browser"} at it, sign in with the key, and
connect Instagram in the settings.""")
    return 0
