"""The Instagram connection: the login through the panel, the stored token, its refresh, and Meta's callbacks.

One object per instance. The API starts a login and reads the status, the public listener finishes the login and takes
Meta's deauthorize and data-deletion callbacks, the worker keeps the token alive and runs the queued Meta requests.
The connected token lives in ``connection.json`` in the state directory (0600, replaced atomically). It is used instead
of the token from the credentials directory for as long as the file exists.

There are two logins. ``unified`` (Facebook Login for Business) is the only one Meta offers to new apps: its token belongs
to the business of the client and does not expire. ``instagram`` is for apps that were created before that.

Meta's facts with links: docs/meta-protocol.md, sections 7 and 8. Meta's token endpoints take the secret and the token as
parameters, so URLs, bodies and exception texts of these calls are never logged or returned: only error codes are.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets as pysecrets
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from . import alerts
from .config import PANEL_LOGINS, Account, Secrets
from .contacts import ContactError
from .delivery import enqueue
from .erasure import erase_account, erase_contact, forget_older, has_account_data
from .meta import Transport, check_token, fingerprint, urllib_transport
from .store import Store

log = logging.getLogger("dmtrigger.connection")

UNIFIED_AUTHORIZE_URL = "https://www.facebook.com/{version}/dialog/oauth"
UNIFIED_SCOPES = ("instagram_basic", "instagram_manage_messages", "instagram_manage_comments")
AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
CODE_URL = "https://api.instagram.com/oauth/access_token"
LONG_LIVED_URL = "https://graph.instagram.com/access_token"
REFRESH_URL = "https://graph.instagram.com/refresh_access_token"
SCOPES = ("instagram_business_basic", "instagram_business_manage_messages", "instagram_business_manage_comments")
BASE_WEBHOOK_FIELDS = ("comments", "live_comments", "messages", "messaging_postbacks")
WEBHOOK_FIELDS = (*BASE_WEBHOOK_FIELDS, "messaging_referral")

CALLBACK_PATH = "/connect/callback"
DEAUTHORIZE_PATH = "/meta/deauthorize"
DELETION_PATH = "/meta/data-deletion"
DELETION_STATUS_PATH = "/meta/deletion-status"
WEBHOOK_PATH = "/webhook"
IDENTITY_PATH = "/router/identity"
IDENTITY_TTL = 60                   # seconds in which the router's question must arrive

DAY = 86400.0
STATE_TTL = 600
MAX_STATES = 10
REFRESH_MIN_AGE = DAY               # Meta refuses to refresh a younger token
REFRESH_BELOW = 20 * DAY
EXPIRY_ALERT_BELOW = 7 * DAY
REFRESH_RETRY = 6 * 3600
RETRY_LOOKUP = 600
ERASE_BATCH = 25
# Whether the person did anything since the login at :before. Someone who only commented has no last_user_action_at.
ACTIVE_SINCE = (
    "(coalesce(last_user_action_at, 0) >= :before"
    " OR EXISTS (SELECT 1 FROM contact_arrivals a WHERE a.contact_id = igsid AND a.at >= :before)"
    " OR EXISTS (SELECT 1 FROM comment_claims m WHERE m.igsid = contacts.igsid AND m.created_at >= :before)"
    " OR EXISTS (SELECT 1 FROM flows f WHERE f.igsid = contacts.igsid AND f.created_at >= :before)"
    " OR EXISTS (SELECT 1 FROM flow_runs r WHERE r.contact_id = igsid AND r.created_at >= :before)"
    " OR EXISTS (SELECT 1 FROM inbox i WHERE i.processed_at IS NULL AND i.received_at >= :before"
    " AND instr(i.body, CAST(contacts.igsid AS BLOB))))"
)
REQUEST_ATTEMPTS = 10

_ID = re.compile(r"[0-9]{5,25}")
_USER_ID = re.compile(r"[0-9]{1,25}")
_CODE = re.compile(r"[0-9a-f]{32}")
_STATE = re.compile(r"(?:[a-z0-9_-]{1,32}\.)?[A-Za-z0-9_-]{20,100}")       # the router reads the part before the dot

PROBLEMS = {
    "app_not_configured": "Set public_url in account.toml: Meta needs an HTTPS address for the login and webhooks.",
    "not_connected": "No Instagram account is connected.",
    "token_file_invalid": "The stored connection cannot be read. Connect the account again.",
    "token_rejected": "Meta rejected the access token. Connect the account again.",
    "token_expired": "The access token has expired. Connect the account again.",
    "token_expiring": "The access token expires in less than 7 days.",
    "token_refresh_failed": "The last attempt to refresh the access token failed.",
    "token_expiry_unknown": "This token was not issued through the panel, so its expiry is unknown. "
                            "Refresh it once to have it renewed automatically.",
    "previous_account_data": "The access token belongs to another account than the stored contacts. Connect the account in "
                             "the panel and confirm that the data of the previous one is erased.",
    "webhook_not_subscribed": "Meta did not confirm the webhook subscription for this account. It is retried hourly.",
    "webhook_not_verified": "Meta has not verified the webhook address yet. Enter it in the Meta dashboard.",
    "webhook_bad_signature": "A webhook arrived with a signature that matches no configured app secret.",
}


class ConnectError(Exception):
    """A safe code and message for the operator; never carries Meta's text, a URL or a token."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes = b""
    content_type: str = "text/plain; charset=utf-8"
    location: str | None = None


@dataclass(frozen=True)
class Grant:
    """One access token and what is known about it."""
    access_token: str = field(repr=False)
    ig_user_id: str = ""
    username: str = ""
    user_ids: tuple[str, ...] = ()      # every id Meta uses for the account owner, app-scoped ones included
    scopes: tuple[str, ...] = ()
    issued_at: float | None = None
    expires_at: float | None = None
    connected_at: float | None = None
    subscribed_at: float | None = None
    login: str = "instagram"           # which login issued the token; files from before this was recorded are of this one
    stored: bool = True                 # False: the token comes from the credentials directory


# ---------------------------------------------------------------------------------------------------- token file
def write_private(path: Path, data: bytes) -> None:
    """Replace a file atomically; it is never readable by others, not even while it is being written."""
    tmp = path.with_name(f".{path.name}.{pysecrets.token_hex(6)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _sync_dir(path.parent)


def _sync_dir(path: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def token_path(account: Account) -> Path:
    return account.state_dir / "connection.json"


def load_grant(path: Path) -> Grant | None:
    """The stored connection, None when there is none. Raises ValueError when the file is damaged."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    try:
        grant = Grant(
            access_token=check_token(raw["access_token"]), ig_user_id=raw["ig_user_id"], username=raw["username"],
            user_ids=tuple(raw["user_ids"]), scopes=tuple(raw["scopes"]),
            issued_at=float(raw["issued_at"]),
            expires_at=None if raw["expires_at"] is None else float(raw["expires_at"]),
            connected_at=float(raw["connected_at"]),
            subscribed_at=None if raw["subscribed_at"] is None else float(raw["subscribed_at"]),
            login=raw.get("login", "instagram"))
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ValueError("damaged connection file") from None
    if not grant.access_token or not _ID.fullmatch(grant.ig_user_id):
        raise ValueError("damaged connection file")
    return grant


def effective(account: Account, secrets: Secrets) -> tuple[Account, Secrets]:
    """Account and secrets with the stored connection applied, for one-off commands without a database."""
    if account.login in PANEL_LOGINS:
        grant = load_grant(token_path(account))
        if grant is not None and grant.login != account.login:
            return account, replace(secrets, access_token="")
        if grant is not None:
            return (replace(account, ig_user_id=grant.ig_user_id, username=grant.username),
                    replace(secrets, access_token=grant.access_token))
    return account, secrets


# ---------------------------------------------------------------------------------------------------- signed_request
def _b64url(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def parse_signed_request(value: object, secrets: tuple[str, ...]) -> dict | None:
    """Verified payload of Meta's signed_request, or None. The payload is decoded only after the signature matched."""
    if not isinstance(value, str) or not value.isascii() or value.count(".") != 1:
        return None
    encoded_signature, payload = value.split(".")
    try:
        signature = _b64url(encoded_signature)
    except (binascii.Error, ValueError):
        return None
    valid = False
    for secret in secrets:
        valid |= hmac.compare_digest(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest(), signature)
    if not valid:
        return None
    try:
        data = json.loads(_b64url(payload).decode("utf-8"))
    except (binascii.Error, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or str(data.get("algorithm", "")).upper() != "HMAC-SHA256":
        return None
    return data


def identity_signature(secret: str, name: str, timestamp: int, nonce: str) -> str:
    """What proves to the instance ``name`` that router.py is asking for its account ids."""
    message = f"dmtrigger-router-identity:v1\n{name}\n{timestamp}\n{nonce}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


class MetaCallbacks:
    """The two forms Meta posts when somebody removes the app, the status page, and the queued work behind them.

    This class alone serves the channels whose token lives in the credentials directory (Messenger, WhatsApp).
    ``Connection`` adds what can only be done where the account signs in here.
    """

    grant = None                            # the worker asks: there is no login here

    def __init__(self, account: Account, secrets: Secrets, db: Store, *, clock=time.time, wake=lambda: None):
        self.acc = account                  # as configured; the engine carries the connected account
        self.db = db
        self.clock = clock
        self.wake = wake
        self._secrets = secrets
        self._refusals_lock = threading.Lock()
        self._refusals = 0                  # since the last line about them in the journal
        self._refusals_logged_at: float | None = None

    def maintain(self) -> None:
        """Called by the worker about once a minute. The operator looks after this token."""

    def webhook_bad_signature(self) -> None:
        """The listener reports a refused webhook. Only the status of an Instagram connection shows it."""

    def router_identity(self, body: bytes) -> Reply | None:
        """None means that the path does not exist here. Only an Instagram account can run behind the router."""
        return None

    def _signed(self, body: bytes) -> dict | None:
        try:
            form = urllib.parse.parse_qs(body.decode("ascii"), max_num_fields=10)
        except ValueError:
            return None
        data = parse_signed_request(form.get("signed_request", [None])[0], self._secrets.signing_secrets)
        if data is None:
            self._refused()
            return None
        user_id = data.get("user_id")
        user_id = str(user_id) if type(user_id) in (str, int) else ""
        issued_at = data.get("issued_at")
        # Only the signed part identifies a request: the form around it can be changed by whoever resends it.
        digest = hashlib.sha256(form["signed_request"][0].split(".")[1].encode()).hexdigest()
        return {"digest": digest, "user_id": user_id if _USER_ID.fullmatch(user_id) else "",
                "issued_at": issued_at if type(issued_at) in (int, float) else None}

    def _refused(self) -> None:
        """Anybody can post to these addresses, so refusals write one line a minute at most."""
        with self._refusals_lock:
            self._refusals += 1
            now, last = self.clock(), self._refusals_logged_at
            if last is not None and 0 <= now - last < 60:
                return
            count, self._refusals, self._refusals_logged_at = self._refusals, 0, now
        log.warning("Meta callbacks with a bad signature rejected: %d", count)

    def deauthorize(self, body: bytes) -> Reply:
        """The owner removed the app from the account: Meta already revoked the token, the worker forgets it."""
        data = self._signed(body)
        if data is None or not data["user_id"]:
            return Reply(403 if data is None else 400)
        self._queue("deauthorize", data.pop("digest"), data)
        return _json_reply({"ok": True})

    def data_deletion(self, body: bytes) -> Reply:
        data = self._signed(body)
        if data is None or not data["user_id"]:
            return Reply(403 if data is None else 400)
        if not self.acc.public_url:
            log.error("a data deletion request needs public_url in account.toml")
            return Reply(503)
        # Derived from the signed request, so a repeated delivery gets the same code and cannot be guessed.
        code = hmac.new(self._secrets.app_secret.encode(), b"dmtrigger-deletion:" + data.pop("digest").encode(),
                        hashlib.sha256).hexdigest()[:32]
        self._queue("data_deletion", code, data)
        return _json_reply({"url": f"{self.acc.public_url}{DELETION_STATUS_PATH}?code={code}",
                            "confirmation_code": code})

    def _queue(self, op: str, key: str, data: dict) -> None:
        now, dedupe_key = self.clock(), f"meta:{op}:{key}"
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM jobs WHERE dedupe_key=?", (dedupe_key,)).fetchone():
                return
            enqueue(c, "meta_request", contact_id=None, dedupe_key=dedupe_key, due_at=now, now=now,
                    params={"op": op, "key": key, **data})
            if op == "data_deletion":
                Store.set_state(c, f"meta_deletion:{key}", {"status": "pending", "requested_at": now})
        self.wake()

    def deletion_status(self, query: dict[str, str]) -> Reply:
        code = query.get("code", "")
        record = self.db.get_state(f"meta_deletion:{code}") if _CODE.fullmatch(code) else None
        if record is None:
            return Reply(404, b"There is no data deletion request with this code.\n")
        text = {"pending": "Status: in progress. The data is being deleted.",
                "done": "Status: completed. The data this service held for this request has been deleted.",
                "not_found": "Status: completed. This service holds no data under the id in this request. If you have "
                             "written to the account and want that erased, please message the account.",
                "failed": "Status: delayed. The deletion hit an error and the operator of this service has been "
                          "notified to complete it."}[record["status"]]
        lines = [f"Data deletion request {code}", text, f"Received: {_utc(record['requested_at'])}"]
        if record.get("finished_at"):
            lines.append(f"Finished: {_utc(record['finished_at'])}")
        return Reply(200, ("\n".join(lines) + "\n").encode("utf-8"))

    def run_request(self) -> bool:
        """Worker: one step of one queued Meta request. Every step can be repeated after a crash."""
        now = self.clock()
        job = self.db.q1("SELECT id, params, attempts FROM jobs WHERE kind='meta_request' AND status='pending' "
                         "AND due_at<=? ORDER BY id LIMIT 1", (now,))
        if job is None:
            return False
        params = json.loads(job["params"])
        try:
            if params["op"] == "deauthorize":
                self._run_deauthorize(params, now)
                result = "done"
            else:
                result = self._run_deletion(job["id"], params, now)
        except Exception as exc:
            log.error("Meta request %s failed: %s", job["id"], type(exc).__name__)
            final = job["attempts"] + 1 >= REQUEST_ATTEMPTS
            with self.db.tx() as c:
                c.execute("UPDATE jobs SET attempts=attempts+1, due_at=?, status=?, result='exception', updated_at=? "
                          "WHERE id=?", (now + 60 * 2 ** job["attempts"], "failed" if final else "pending", now, job["id"]))
                if final:                       # nobody runs it again, so the person's id is not kept
                    c.execute("UPDATE jobs SET params=? WHERE id=?",
                              (json.dumps({"op": params["op"], "key": params["key"]}), job["id"]))
                    if params["op"] == "data_deletion":
                        self._finish_deletion(c, params["key"], "failed", now)
                    alerts.emit(c, "meta_request_failed", now=now)
            return True
        if result:
            with self.db.tx() as c:             # the person's id is not kept once the work is done
                c.execute("UPDATE jobs SET status='done', params='{}', result=NULL, updated_at=? WHERE id=?",
                          (now, job["id"]))
                if params["op"] == "data_deletion":
                    self._finish_deletion(c, params["key"], result, now)
        return True

    def _finish_deletion(self, c, code: str, status: str, now: float) -> None:
        record = self.db.get_state(f"meta_deletion:{code}") or {"requested_at": now}
        Store.set_state(c, f"meta_deletion:{code}", {**record, "status": status, "finished_at": now})

    def _run_deauthorize(self, params: dict, now: float) -> None:
        """Meta does not say which token was revoked, and here nobody can be compared with its owner: stop sending.

        Like after a refused token, sending resumes with another token in the credentials directory.
        """
        with self.db.tx() as c:
            Store.set_state(c, "token_blocked", True)
            Store.set_state(c, "token_fp", fingerprint(self._secrets.access_token))
            alerts.emit(c, "meta_deauthorized", now=now)
        log.error("Meta reported that the app was removed: all sends stopped until the token is replaced")

    def _run_deletion(self, job_id: int, params: dict, now: float) -> str | None:
        """The final status of the request, or None while something is left for the next step."""
        return "done" if erase_contact(self.db, params["user_id"], now=now) else "not_found"

    # ------------------------------------------------------------------ public listener
    def local_path(self, path: str) -> str:
        """Path below public_url, whether or not the reverse proxy strips the prefix."""
        prefix = urllib.parse.urlsplit(self.acc.public_url).path
        return path[len(prefix):] if prefix and path.startswith(prefix + "/") else path

    def public_get(self, path: str, query: dict[str, str]) -> Reply | None:
        return self.deletion_status(query) if self.local_path(path) == DELETION_STATUS_PATH else None

    def public_post(self, path: str):
        """Handler for one of Meta's form callbacks, None for an ordinary webhook."""
        return {DEAUTHORIZE_PATH: self.deauthorize, DELETION_PATH: self.data_deletion}.get(self.local_path(path))


class Connection(MetaCallbacks):
    def __init__(self, account: Account, secrets: Secrets, db: Store, *, clock=time.time,
                 transport: Transport | None = None, wake=lambda: None):
        super().__init__(account, secrets, db, clock=clock, wake=wake)
        self.login = account.login
        self._http_transport = transport or urllib_transport
        self._path = token_path(account)
        self._op = threading.RLock()        # one login, refresh or disconnect at a time
        self._engine = None
        self._damaged = False
        self._foreign = False               # the token in the credentials directory is of another account
        self._bad_signature = False
        self._router_nonces: dict[str, float] = {}
        self._router_lock = threading.Lock()
        self._next_lookup = 0.0
        self._next_subscribe = 0.0
        self._grant = self._load()

    def attach(self, engine) -> None:
        """Bind the running engine: the current grant is applied now and after every change."""
        self._engine = engine
        self._apply(self._grant)
        if self._grant is not None and self._grant.ig_user_id and self._data_account() is None:
            self._own_data(self._grant)     # a database from before this was recorded

    @property
    def grant(self) -> Grant | None:
        return self._grant

    # ------------------------------------------------------------------ state
    def _load(self) -> Grant | None:
        if self.login in PANEL_LOGINS:
            try:
                grant = load_grant(self._path)
            except (OSError, ValueError):
                log.error("the stored connection cannot be read; connect the account again")
                self._damaged = True        # fail closed: silently using another token would be worse
                return None
            if grant is not None and grant.login != self.login:
                log.warning("the stored access is from the login this account used before; connect the account again")
                return None                 # the other host would refuse the token, so nothing is sent with it
            if grant is not None:
                return grant
        token = self._secrets.access_token
        if not token or self.db.get_state("connection_ignored_fp") == fingerprint(token):
            return None
        known = self.db.get_state("connection_identity") or {}
        if known.get("fp") != fingerprint(token):
            known = {}
        return Grant(token, ig_user_id=self.acc.ig_user_id or known.get("ig_user_id", ""),
                     username=self.acc.username or known.get("username", ""),
                     user_ids=tuple(known.get("user_ids") or ([self.acc.ig_user_id] if self.acc.ig_user_id else ())),
                     stored=False)

    def _apply(self, grant: Grant | None) -> None:
        self._grant = grant
        if self._engine is None:
            return
        if grant is None:
            self._engine.graph.use("", "")
            self._engine.use_account("", "")
        else:
            self._engine.use_account(grant.ig_user_id, grant.username)
            self._engine.graph.use(grant.access_token, grant.ig_user_id)

    def _store(self, grant: Grant, *, renewed: bool = False) -> None:
        """Persist first, then switch the running engine to it. ``renewed``: Meta has just vouched for this token."""
        body = asdict(grant)
        del body["stored"]
        write_private(self._path, json.dumps(body).encode("utf-8"))
        self._damaged = self._foreign = False
        self._own_data(grant)
        self._apply(grant)
        if renewed:                             # Meta may return the same token string, so do not compare
            with self.db.tx() as c:
                Store.set_state(c, "token_blocked", False)
                Store.set_state(c, "token_fp", fingerprint(grant.access_token))
                Store.set_state(c, "connection_refresh", None)
        self.wake()

    # ------------------------------------------------------------------ whose data is stored
    def _data_account(self) -> dict | None:
        """The account that the stored contacts belong to; it stays known after a disconnect."""
        former = self.db.get_state("connection_former_ids")
        return self.db.get_state("data_account") or (
            {"ig_user_id": former[0], "username": ""} if former else None)

    def _own_data(self, grant: Grant) -> None:
        owner = self._data_account()
        if owner is not None and owner["ig_user_id"] != grant.ig_user_id and has_account_data(self.db):
            return                          # settings were changed by hand: the status goes on naming the other account
        with self.db.tx() as c:
            Store.set_state(c, "data_account", {"ig_user_id": grant.ig_user_id, "username": grant.username})

    def previous_username(self) -> str | None:
        """Set while the database holds data of an account that is not the connected one."""
        owner = self._data_account()
        if owner is None or (self._grant is not None and self._grant.ig_user_id == owner["ig_user_id"]):
            return None
        return (owner["username"] or owner["ig_user_id"]) if has_account_data(self.db) else None

    def _take_over_data(self, ig_user_id: str, *, erase: bool = False) -> None:
        """People's ids are valid for one account only, so the data of two accounts must never mix."""
        owner = self._data_account()
        if owner is None or owner["ig_user_id"] == ig_user_id:
            return
        if not erase and has_account_data(self.db):
            raise ConnectError(409, "previous_account_data", "The stored contacts belong to a different account")
        erase_account(self.db, now=self.clock())
        log.info("the data of the previous account was erased")

    # ------------------------------------------------------------------ calls to Meta
    def _call(self, method: str, url: str, *, params: dict | None = None, form: dict | None = None,
              token: str | None = None, single: bool = True) -> dict:
        headers, body = {}, None
        if params:
            url += "?" + urllib.parse.urlencode(params)
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = urllib.parse.urlencode(form).encode("ascii")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            status, _, raw = self._http_transport(method, url, headers, body)
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise ConnectError(502, "meta_error", "Meta sent an answer that is not JSON") from None
        except Exception as exc:                # type only: the text can carry the URL with the secret
            log.warning("Meta could not be reached: %s", type(exc).__name__)
            raise ConnectError(502, "meta_unavailable", "Meta could not be reached") from None
        if not isinstance(payload, dict):
            raise ConnectError(502, "meta_error", "Meta sent an unexpected answer")
        error = payload.get("error")
        if not 200 <= status < 300 or error or "error_type" in payload:
            code = error.get("code") if isinstance(error, dict) else payload.get("code")
            code = code if type(code) is int else status
            log.warning("Meta refused a connection request (code %d)", code)
            raise ConnectError(502, "meta_error", f"Meta refused the request (code {code})")
        # The documentation shows {"data": [{...}]} for the code exchange and /me; a flat object is accepted as well.
        data = payload.get("data")
        if single and isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
            return data[0]
        return payload

    def _token_from(self, payload: dict) -> str:
        token = payload.get("access_token")
        try:
            if isinstance(token, str) and check_token(token):
                return token
        except ValueError:
            pass
        raise ConnectError(502, "meta_error", "Meta sent no usable access token")

    def _expiry_from(self, payload: dict, now: float) -> float:
        seconds = payload.get("expires_in")
        if type(seconds) is not int or not 0 < seconds <= 400 * DAY:
            raise ConnectError(502, "meta_error", "Meta sent no usable token lifetime")
        return now + seconds

    def _assigned(self, token: str) -> tuple[str, str]:
        """The Instagram account a client shared in the Unified login. A client can share several of them."""
        rows = self._call("GET", f"{self.acc.graph_host}/{self.acc.graph_version}/me/assigned_instagram_accounts",
                          params={"fields": "id,username", "limit": "100"}, token=token, single=False).get("data")
        found = [(str(row.get("id") or ""), row.get("username")) for row in rows if isinstance(row, dict)] \
            if isinstance(rows, list) else []
        if not found:
            raise ConnectError(409, "no_account", "No Instagram account was shared with the app")
        if len(found) > 1:
            expected, handle = self._expected_id(), self.acc.username.casefold()
            wanted = [(ig, name) for ig, name in found if (
                ig == expected if expected else handle and isinstance(name, str) and name.casefold() == handle)]
            if not wanted and (expected or self.acc.username):
                raise ConnectError(409, "account_mismatch", "The expected Instagram account was not shared with the app")
            if not wanted:
                raise ConnectError(409, "several_accounts", "More than one Instagram account was shared with the app")
            found = wanted
        ig_user_id, username = found[0]
        if not _ID.fullmatch(ig_user_id) or not isinstance(username, str):
            raise ConnectError(502, "meta_error", "Meta did not identify the account")
        return ig_user_id, username

    def _token_facts(self, token: str) -> dict:
        """What Meta knows about a token. The app secret stays out of the address."""
        data = self._call("GET", f"{self.acc.graph_host}/{self.acc.graph_version}/debug_token",
                          params={"input_token": token}, token=f"{self.acc.app_id}|{self._secrets.app_secret}").get("data")
        if not isinstance(data, dict):
            raise ConnectError(502, "meta_error", "Meta did not describe the access token")
        return data

    @staticmethod
    def _holder(facts: dict) -> tuple[str, ...]:
        """Who holds the token. Without this id a later request to delete the owner's data could not be matched."""
        holder = _ids(facts.get("user_id"))
        if not holder:
            raise ConnectError(502, "meta_error", "Meta did not tell whose token this is")
        return holder

    def _me(self, token: str) -> tuple[str, str, tuple[str, ...]]:
        if self.login == "unified":
            ig_user_id, username = self._assigned(token)
            return ig_user_id, username, _ids(ig_user_id, *self._holder(self._token_facts(token)))
        data = self._call("GET", f"{self.acc.graph_host}/{self.acc.graph_version}/me",
                          params={"fields": "id,user_id,username"}, token=token)
        ig_user_id, username = str(data.get("user_id") or ""), data.get("username")
        if not _ID.fullmatch(ig_user_id) or not isinstance(username, str):
            raise ConnectError(502, "meta_error", "Meta did not identify the account")
        return ig_user_id, username, _ids(ig_user_id, data.get("id"))

    def _subscribe(self, grant: Grant) -> Grant:
        """Turn on webhooks for this account. A failure leaves the account connected and is retried by the worker.

        Only opening an existing chat through a link needs the last field. When Meta refuses the list, the account
        gets the fields that everything else works with.
        """
        for fields in (WEBHOOK_FIELDS, BASE_WEBHOOK_FIELDS):
            try:
                answer = self._call(
                    "POST", f"{self.acc.graph_host}/{self.acc.graph_version}/{grant.ig_user_id}/subscribed_apps",
                    params={"subscribed_fields": ",".join(fields)}, token=grant.access_token)
            except ConnectError as exc:
                if exc.code != "meta_error":
                    break                       # Meta was not reached, which says nothing about the fields
                continue
            if answer.get("success") is not True:
                break
            with self.db.tx() as c:
                Store.set_state(c, "connection_webhook_fields",
                                {"connected_at": grant.connected_at, "fields": fields})
            return replace(grant, subscribed_at=self.clock())
        return grant

    def _webhook_fields(self, grant: Grant | None) -> list[str] | None:
        """The fields Meta accepted for this login; None when unknown."""
        known = self.db.get_state("connection_webhook_fields")
        return known["fields"] if grant and known and known["connected_at"] == grant.connected_at else None

    # ------------------------------------------------------------------ login
    @property
    def redirect_uri(self) -> str:
        return self.acc.public_url + CALLBACK_PATH

    @property
    def app_configured(self) -> bool:
        return bool(self.acc.app_id and self._secrets.app_secret and (self.login == "facebook" or self.acc.public_url)
                    and (self.login != "unified" or self.acc.config_id))

    def _require_panel_login(self) -> None:
        if self.login not in PANEL_LOGINS:
            raise ConnectError(409, "login_not_supported",
                               "This account uses a Facebook Login token from the credentials directory. "
                               "Replace or remove the token there and restart the service.")

    def start(self, token_id: int, *, erase_previous: bool = False) -> str:
        """URL of Meta's consent screen. Its state is usable once, for 10 minutes, for the API token that asked.

        ``erase_previous`` is the operator's consent to erase the data of another account if one signs in.
        """
        self._require_panel_login()
        if not self.app_configured:
            raise ConnectError(409, "app_not_configured", PROBLEMS["app_not_configured"])
        state = pysecrets.token_urlsafe(32)
        if self.acc.router_name:
            state = f"{self.acc.router_name}.{state}"
        now = self.clock()
        with self.db.tx() as c:
            states = {k: v for k, v in (self.db.get_state("oauth_states") or {}).items()
                      if v["expires_at"] > now and v["token_id"] != token_id}
            states[_digest(state)] = {"expires_at": now + STATE_TTL, "token_id": token_id,
                                       "erase_previous": erase_previous}
            newest = sorted(states.items(), key=lambda kv: kv[1]["expires_at"])[-MAX_STATES:]
            Store.set_state(c, "oauth_states", dict(newest))
        if self.login == "unified":             # the permissions are part of the configuration
            return UNIFIED_AUTHORIZE_URL.format(version=self.acc.graph_version) + "?" + urllib.parse.urlencode({
                "client_id": self.acc.app_id, "config_id": self.acc.config_id, "redirect_uri": self.redirect_uri,
                "response_type": "code", "override_default_response_type": "true", "state": state})
        return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
            "client_id": self.acc.app_id, "redirect_uri": self.redirect_uri, "response_type": "code",
            "scope": ",".join(SCOPES), "state": state})

    def _consume_state(self, state: object) -> dict | None:
        """What the login was started with, once per state, while it is fresh and the API token that asked for it is still a live admin token."""
        if not isinstance(state, str) or not _STATE.fullmatch(state):
            return None
        with self.db.tx() as c:
            states = self.db.get_state("oauth_states") or {}
            entry = states.pop(_digest(state), None)
            if entry is None:
                return None
            Store.set_state(c, "oauth_states", states)
            row = c.execute("SELECT scopes FROM api_tokens WHERE id=? AND revoked_at IS NULL "
                            "AND (expires_at IS NULL OR expires_at>?)", (entry["token_id"], self.clock())).fetchone()
        valid = entry["expires_at"] > self.clock() and row is not None and "admin" in json.loads(row["scopes"])
        return entry if valid else None

    def callback(self, query: dict[str, str]) -> Reply:
        """The browser comes back from Meta. Nothing is sent to Meta before the state has been accepted."""
        if self.login not in PANEL_LOGINS:
            return Reply(404)
        started = self._consume_state(query.get("state"))
        if started is None:
            return Reply(400, b"This login link is not valid any more. Open the panel and connect the account again.\n")
        if "error" in query or "code" not in query:
            return self._to_panel("connect_error=access_denied")
        code = query["code"].removesuffix("#_")
        try:
            if not code.isascii() or not code.isprintable() or not 1 <= len(code) <= 2048:
                raise ConnectError(400, "meta_error", "bad code")
            with self._op:
                self._connect(code, erase_previous=started.get("erase_previous") is True)
        except ConnectError as exc:
            log.warning("connecting the account failed: %s", exc.code)
            return self._to_panel(f"connect_error={exc.code}")
        except Exception as exc:
            log.error("connecting the account failed: %s", type(exc).__name__)
            return self._to_panel("connect_error=internal_error")
        return self._to_panel("connected=1")

    def _to_panel(self, result: str) -> Reply:
        # Only configuration decides where the browser goes; nothing from the request is used.
        return Reply(302, location=f"{self.acc.panel_url}/#/settings?{result}")

    def _connect(self, code: str, *, erase_previous: bool) -> None:
        grant = self._unified_grant(code) if self.login == "unified" else self._instagram_grant(code)
        self._check_owner(grant.ig_user_id, grant.username)
        self._take_over_data(grant.ig_user_id, erase=erase_previous)
        self._store(grant, renewed=True)
        log.info("Instagram account connected")
        subscribed = self._subscribe(grant)
        if subscribed is not grant:
            self._store(subscribed)

    def _unified_grant(self, code: str) -> Grant:
        now = self.clock()
        answer = self._call("POST", f"{self.acc.graph_host}/{self.acc.graph_version}/oauth/access_token", form={
            "client_id": self.acc.app_id, "client_secret": self._secrets.app_secret,
            "redirect_uri": self.redirect_uri, "code": code})
        token = self._token_from(answer)
        facts = self._token_facts(token)
        if facts.get("is_valid") is not True or str(facts.get("app_id")) != self.acc.app_id:
            raise ConnectError(502, "meta_error", "Meta did not confirm the access token")
        scopes = _scopes(facts.get("scopes"))
        if not set(UNIFIED_SCOPES) <= set(scopes):
            raise ConnectError(409, "missing_permissions", "Not every requested permission was granted")
        ends = facts.get("expires_at")          # 0 for a token that does not expire, which is the default
        expires_at = float(ends) if type(ends) is int and ends > 0 else None
        holder = self._holder(facts)
        ig_user_id, username = self._assigned(token)
        return Grant(token, ig_user_id, username, _ids(ig_user_id, *holder), scopes, now, expires_at, now, login="unified")

    def _instagram_grant(self, code: str) -> Grant:
        now = self.clock()
        short = self._call("POST", CODE_URL, form={
            "client_id": self.acc.app_id, "client_secret": self._secrets.app_secret,
            "grant_type": "authorization_code", "redirect_uri": self.redirect_uri, "code": code})
        scopes = _scopes(short.get("permissions"))
        if scopes and not set(SCOPES) <= set(scopes):
            raise ConnectError(409, "missing_permissions", "Not every requested permission was granted")
        long = self._call("GET", LONG_LIVED_URL, params={
            "grant_type": "ig_exchange_token", "client_secret": self._secrets.app_secret,
            "access_token": self._token_from(short)})
        token, expires_at = self._token_from(long), self._expiry_from(long, now)
        ig_user_id, username, ids = self._me(token)
        return Grant(token, ig_user_id, username, _ids(*ids, short.get("user_id")), scopes, now, expires_at, now)

    def _expected_id(self) -> str:
        """The account this instance is tied to: the configured one, else the connected one."""
        return self.acc.ig_user_id or (self._grant.ig_user_id if self._grant is not None else "")

    def _check_owner(self, ig_user_id: str, username: str) -> None:
        """Only the expected account may be attached: the configured or current one, else the configured handle.

        Another account can be connected after DELETE /connection, unless account.toml names one. What happens to the
        data of the previous account is up to ``_take_over_data``.
        """
        expected = self._expected_id()
        if expected:
            matches = expected == ig_user_id
        else:
            matches = not self.acc.username or self.acc.username.casefold() == username.casefold()
        if not matches:
            raise ConnectError(409, "account_mismatch", "A different Instagram account was signed in")

    # ------------------------------------------------------------------ refresh and disconnect
    def refresh(self) -> None:
        """Extend the token for another 60 days now."""
        self._require_panel_login()
        if self.login == "unified":
            raise ConnectError(409, "refresh_not_needed", "A token from the Unified login is not refreshed. "
                               "If Meta rejects it, connect the account again.")
        with self._op:
            grant, now = self._grant, self.clock()
            if grant is None:
                raise ConnectError(409, "not_connected", PROBLEMS["not_connected"])
            if grant.expires_at is not None and grant.expires_at <= now:
                raise ConnectError(409, "token_expired", PROBLEMS["token_expired"])
            if grant.issued_at is not None and now - grant.issued_at < REFRESH_MIN_AGE:
                raise ConnectError(409, "token_too_new", "Meta refreshes a token only once it is 24 hours old")
            try:
                payload = self._call("GET", REFRESH_URL, params={
                    "grant_type": "ig_refresh_token", "access_token": grant.access_token})
                token, expires_at = self._token_from(payload), self._expiry_from(payload, now)
                if not grant.ig_user_id or not grant.stored:
                    ig_user_id, username, ids = self._me(token)
                    self._check_owner(ig_user_id, username)
                    self._take_over_data(ig_user_id)
                    grant = replace(grant, ig_user_id=ig_user_id, username=username, user_ids=ids)
            except ConnectError as exc:
                with self.db.tx() as c:
                    Store.set_state(c, "connection_refresh", {"failed_at": now, "code": exc.code})
                    alerts.emit(c, "token_refresh_failed", now=now, cooldown=int(DAY))
                raise
            grant = replace(grant, access_token=token, issued_at=now, expires_at=expires_at, stored=True,
                            connected_at=grant.connected_at or now)
            self._store(grant, renewed=True)
            if grant.subscribed_at is None:
                subscribed = self._subscribe(grant)
                if subscribed is not grant:
                    self._store(subscribed)
            log.info("access token refreshed")

    def disconnect(self, *, erase: bool = False) -> None:
        """Forget the token. A token in the credentials directory stays there but is not used until it is replaced.

        ``erase``: the people, conversations and statistics of the account go as well. Without a token nothing new
        arrives in between, and after a failure the call can be repeated.
        """
        self._require_panel_login()
        with self._op:
            self._drop()
            if erase:
                erase_account(self.db, now=self.clock())
                log.info("the data of the disconnected account was erased")

    def _drop(self) -> None:
        with self._op:
            self._path.unlink(missing_ok=True)
            _sync_dir(self._path.parent)
            self._damaged = self._foreign = False
            former = self._grant
            self._apply(None)
            with self.db.tx() as c:
                if former is not None:          # a data deletion request usually follows the deauthorization
                    Store.set_state(c, "connection_former_ids", _ids(former.ig_user_id, *former.user_ids))
                Store.set_state(c, "connection_ignored_fp", fingerprint(self._secrets.access_token))
                Store.set_state(c, "token_blocked", False)
                c.execute("DELETE FROM account_state WHERE key IN "
                          "('connection_identity', 'connection_refresh', 'oauth_states')")
                c.execute("DELETE FROM inbox WHERE processed_at IS NULL")
                c.execute("DELETE FROM held_comments")
            log.info("Instagram account disconnected")

    # ------------------------------------------------------------------ worker side
    def maintain(self) -> None:
        """Called by the worker about once a minute; most calls only compare timestamps."""
        if not self._op.acquire(blocking=False):
            return                              # a login or a manual refresh is running
        try:
            grant, now = self._grant, self.clock()
            if grant is None:
                return
            if self.login == "facebook":
                self._look_up_owner(now)
                return
            if not grant.stored:
                self._identify(grant, now)
                return
            # An account connected by an older version still lacks the newer fields: it is subscribed once more.
            if (grant.subscribed_at is None or self._webhook_fields(grant) is None) and now >= self._next_subscribe:
                self._next_subscribe = now + 3600
                subscribed = self._subscribe(grant)
                if subscribed is not grant:
                    self._store(subscribed)
                    grant = subscribed
            if grant.expires_at is None:
                return
            left = grant.expires_at - now
            failed = self.db.get_state("connection_refresh") or {}
            if (self.login == "instagram" and 0 < left < REFRESH_BELOW and now - grant.issued_at > REFRESH_MIN_AGE
                    and now - failed.get("failed_at", 0) >= REFRESH_RETRY):
                try:
                    self.refresh()
                    return
                except ConnectError as exc:
                    log.warning("token refresh failed: %s", exc.code)
            if left < EXPIRY_ALERT_BELOW:
                with self.db.tx() as c:
                    alerts.emit(c, "token_expiring", now=now, cooldown=int(DAY))
        finally:
            self._op.release()

    def _identify(self, grant: Grant, now: float) -> None:
        """Learn whose token the credentials directory holds: the ids for webhooks and for Meta's callbacks."""
        fp = fingerprint(grant.access_token)
        if (self.db.get_state("connection_identity") or {}).get("fp") == fp or now < self._next_lookup:
            return
        self._next_lookup = now + RETRY_LOOKUP
        try:
            ig_user_id, username, ids = self._me(grant.access_token)
            self._check_owner(ig_user_id, username)
            self._take_over_data(ig_user_id)
        except ConnectError as exc:
            self._foreign = exc.code == "previous_account_data"
            log.warning("could not look up the connected account: %s", exc.code)
            return
        with self.db.tx() as c:
            Store.set_state(c, "connection_identity",
                            {"fp": fp, "ig_user_id": ig_user_id, "username": username, "user_ids": ids})
        self._foreign = False
        self._own_data(replace(grant, ig_user_id=ig_user_id, username=username))
        self._apply(replace(grant, ig_user_id=ig_user_id, username=username, user_ids=ids))

    def _look_up_owner(self, now: float) -> None:
        if self.acc.dry_run or now < self._next_lookup or self._owner_known():
            return
        self._next_lookup = now + RETRY_LOOKUP
        try:
            self._ask_owner()
        except ConnectError as exc:
            log.warning("could not look up whose access token this is: %s", exc.code)

    def _owner_known(self) -> bool:
        """With Facebook Login the settings name the account, but Meta's callbacks name the person behind the token."""
        known = self.db.get_state("connection_identity") or {}
        return self.login != "facebook" or self._grant is None or known.get("fp") == fingerprint(self._grant.access_token)

    def _ask_owner(self) -> None:
        """Learn the id of the person who gave us the Facebook Login token. The app secret stays out of the address."""
        if self.acc.dry_run:
            raise ConnectError(409, "dry_run", "Meta is not asked in a dry run")
        grant = self._grant
        ids = _ids(grant.ig_user_id, *self._holder(self._token_facts(grant.access_token)))
        with self.db.tx() as c:
            Store.set_state(c, "connection_identity", {
                "fp": fingerprint(grant.access_token), "ig_user_id": grant.ig_user_id, "username": grant.username,
                "user_ids": ids})
        self._grant = replace(grant, user_ids=ids)

    # ------------------------------------------------------------------ Meta callbacks
    def _is_owner(self, user_id: str) -> bool:
        return self._grant is not None and user_id in (*self._grant.user_ids, self._grant.ig_user_id)

    def _access_ended(self) -> bool:
        """Meta does not document whose id its two callbacks carry for the Unified login, so an unknown id may be the owner's.

        Whether our token still works answers that for a removed app. A failure repeats the request later.
        """
        return (self.login == "unified" and self._grant is not None and not self.acc.dry_run
                and self._token_facts(self._grant.access_token).get("is_valid") is False)

    def _before_login(self, params: dict) -> bool:
        connected_at, issued_at = self._grant.connected_at, params["issued_at"]
        return bool(connected_at and issued_at and issued_at < connected_at - 60)

    def _run_deauthorize(self, params: dict, now: float) -> None:
        if not self._owner_known():
            self._ask_owner()                   # a failure repeats the request later: this may be the owner
        if not self._is_owner(params["user_id"]) and not self._access_ended():
            log.warning("Meta reported a deauthorization for an account that is not connected here")
            return
        if self._before_login(params):
            return                              # late delivery: the owner has connected again since
        self._drop()
        with self.db.tx() as c:
            alerts.emit(c, "meta_deauthorized", now=now)

    def _run_deletion(self, job_id: int, params: dict, now: float) -> str | None:
        """Someone who wrote to the account: that contact. The account owner: everything received for the account.

        Returns the final status, or None while contacts are left for the next step.
        """
        if "after" not in params:
            user_id = params["user_id"]
            if not self._is_owner(user_id) and user_id not in (self.db.get_state("connection_former_ids") or ()):
                if erase_contact(self.db, user_id, now=now):
                    return "done"
                if not self._owner_known():
                    self._ask_owner()           # a failure repeats the request later: this may be the owner
                if not self._is_owner(user_id):
                    # Behind the router this may as well be another customer, so a person decides and nothing is erased.
                    if self.login == "unified" and self._data_account() and (self._grant is None or self._access_ended()):
                        with self.db.tx() as c:
                            alerts.emit(c, "deletion_unmatched", now=now)
                    return "not_found"
            connected = self._is_owner(user_id) and not self._before_login(params)
            # When this or another account has been connected since, only what is older than that connection is the owner's.
            params = {**params, "after": ""}
            if connected:
                params["drop"] = self._grant.connected_at
            with self.db.tx() as c:             # remembered before the connection, which proves ownership, is gone
                c.execute("UPDATE jobs SET params=? WHERE id=?", (json.dumps(params), job_id))
                if connected:
                    alerts.emit(c, "meta_deauthorized", now=now)
        grant = self._grant
        if grant is not None and "drop" in params and params["drop"] == grant.connected_at:
            self._drop()                        # also when an earlier attempt failed right before this
            grant = None
        if params.get("before") is None:        # the login may also have happened since the previous step
            params["before"] = (grant.connected_at or params["issued_at"]) if grant else None
        before = params["before"]
        rows = self.db.q(f"SELECT igsid, :before IS NOT NULL AND {ACTIVE_SINCE} AS active FROM contacts "
                         "WHERE igsid > :after ORDER BY igsid LIMIT :batch",
                         {"before": before, "after": params["after"], "batch": ERASE_BATCH})
        for row in rows:
            try:
                if row["active"]:
                    forget_older(self.db, before, igsid=row["igsid"])
                else:
                    erase_contact(self.db, row["igsid"], now=now if before is None else before)
            except ContactError:
                log.error("a contact with a malformed id was skipped during deletion")
        if rows:
            params["after"] = rows[-1]["igsid"]
            with self.db.tx() as c:
                c.execute("UPDATE jobs SET params=? WHERE id=?", (json.dumps(params), job_id))
            return None
        with self.db.tx() as c:
            c.execute("DELETE FROM inbox WHERE ? IS NULL OR received_at<?", (before, before))
            c.execute("DELETE FROM held_comments WHERE ? IS NULL OR created_at<?", (before, before))
            c.execute("DELETE FROM media_home WHERE ? IS NULL OR checked_at<?", (before, before))
            # as in erase_account: the flows stay published and wait for the next post
            c.execute("UPDATE trigger_media SET since=?, media_id=NULL, bound_at=NULL, counts_from=NULL "
                      "WHERE ? IS NULL OR bound_at<?", (now, before, before))
            c.execute("DELETE FROM account_state WHERE key='connection_former_ids'")
            if self._grant is None:
                c.execute("DELETE FROM account_state WHERE key='data_account'")
        return "done"

    # ------------------------------------------------------------------ status
    def webhook_verified(self) -> None:
        with self.db.tx() as c:
            Store.set_state(c, "webhook_verified_at", self.clock())

    def webhook_bad_signature(self) -> None:
        self._bad_signature = True              # in memory: anybody can send garbage to a public address

    def status(self) -> dict:
        grant, now = self._grant, self.clock()
        state = self.db.get_state
        verified_at, last_event_at = state("webhook_verified_at"), state("webhook_last_event_at")
        if last_event_at is None:
            last_event_at = self.db.q1("SELECT MAX(received_at) t FROM inbox")["t"]
        expires_at = grant.expires_at if grant else None
        expired = expires_at is not None and expires_at <= now
        blocked = bool(state("token_blocked"))
        found = {
            "app_not_configured": not self.app_configured,
            "token_file_invalid": self._damaged,
            "not_connected": grant is None and not self._damaged,
            "token_rejected": grant is not None and blocked,
            "token_expired": expired,
            "token_expiring": expires_at is not None and 0 < expires_at - now < EXPIRY_ALERT_BELOW,
            "token_refresh_failed": grant is not None and bool(state("connection_refresh")),
            "token_expiry_unknown": self.login == "instagram" and grant is not None and not grant.stored,
            "previous_account_data": self._foreign,
            "webhook_not_subscribed": grant is not None and grant.stored and grant.subscribed_at is None,
            "webhook_not_verified": self.login in PANEL_LOGINS and verified_at is None and last_event_at is None
            and not self.acc.router_name,           # the router answers Meta's check
            "webhook_bad_signature": self._bad_signature and last_event_at is None,
        }
        return {
            "connected": grant is not None and bool(grant.ig_user_id) and not blocked and not expired,
            "login": self.login,
            "username": (grant.username or None) if grant else None,
            "ig_user_id": (grant.ig_user_id or None) if grant else None,
            "previous_username": self.previous_username(),
            "token_expires_at": expires_at,
            "scopes": list(grant.scopes) if grant else [],
            "webhook": {
                "callback_url": self.acc.public_url + WEBHOOK_PATH if self.acc.public_url else None,
                "verified_at": verified_at,
                "last_event_at": last_event_at,
                "fields": self._webhook_fields(grant),
            },
            "dry_run": self.acc.dry_run,
            "signature": self.acc.signature,
            "track_links": self.acc.counts_links,
            "app_configured": self.app_configured,
            "problems": [{"code": code, "message": PROBLEMS[code]} for code, on in found.items() if on],
        }

    # ------------------------------------------------------------------ public listener
    def router_identity(self, body: bytes) -> Reply | None:
        """The account ids of this instance for router.py, or None when the question is not a genuine, fresh one."""
        name, secret = self.acc.router_name, self._secrets.app_secret
        if not name or not secret:
            return None
        try:
            asked = json.loads(body)
            timestamp, nonce, signature = asked["timestamp"], asked["nonce"], asked["signature"]
        except (KeyError, TypeError, ValueError, RecursionError):
            return None
        if (type(timestamp) is not int or not isinstance(nonce, str) or not _CODE.fullmatch(nonce)
                or not isinstance(signature, str) or not signature.isascii()):
            return None
        now = self.clock()
        if (not hmac.compare_digest(identity_signature(secret, name, timestamp, nonce), signature)
                or abs(now - timestamp) > IDENTITY_TTL):
            return None
        with self._router_lock:
            self._router_nonces = {n: until for n, until in self._router_nonces.items() if until >= now}
            if nonce in self._router_nonces:
                return None
            self._router_nonces[nonce] = timestamp + IDENTITY_TTL
        grant = self._grant
        ids = _ids(grant.ig_user_id, *grant.user_ids) if grant is not None else ()
        if self._damaged or grant is not None and not ids:
            return Reply(503)                   # whose account this is will be known later: "none" would lose webhooks
        return _json_reply({"user_ids": ids})

    def public_get(self, path: str, query: dict[str, str]) -> Reply | None:
        if self.local_path(path) == CALLBACK_PATH:
            return self.callback(query)
        return super().public_get(path, query)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _ids(*values: object) -> tuple[str, ...]:
    found = [str(v) for v in values if type(v) in (str, int) and _USER_ID.fullmatch(str(v))]
    return tuple(dict.fromkeys(found))


def _scopes(value: object) -> tuple[str, ...]:
    items = value.split(",") if isinstance(value, str) else value if isinstance(value, list) else []
    return tuple(s.strip() for s in items if isinstance(s, str) and re.fullmatch(r"\s*[a-z_]{1,64}\s*", s))


def _utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _json_reply(payload: dict) -> Reply:
    return Reply(200, json.dumps(payload).encode("utf-8"), "application/json")
