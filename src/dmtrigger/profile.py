"""One person, one e-mail, several accounts (docs/profile.md).

The accounts stay separate processes with their own databases and keys. This one knows the people and who may open which
account in which role, and opens an account with a ticket (panel_tickets.py). ProfileStore holds all SQL, Profile the
rules, and the handler only reads and writes HTTP.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import logging
import os
import queue
import re
import secrets
import signal
import sqlite3
import threading
import time
import tomllib
from argparse import Namespace
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlsplit

from . import panel_tickets
from .api import _BROWSER_HEADERS, _HASHED_ASSET, APIError, _guess_content_type, _loads_strict_json, json_error, json_ok
from .api_accounts import _USERNAME, KEY_S, MAX_ENTERING, MAX_WANTED, ask_photo, post_notice
from .api_tokens import AGENT_ROLE, NAME_MAX, ROLES, is_key
from .api_tokens import SESSION_S as ACCOUNT_SESSION_S
from .config import _NAME, PanelAccount, _check_private, _load_panel_accounts, load_secrets, panel_address
from .http_limits import BoundedHTTPServer, headers_done, limit_headers

log = logging.getLogger("dmtrigger.profile")

HOUR = 3600
DAY = 24 * HOUR
SESSION_S = 30 * 86400          # from the last use
TOUCH_S = HOUR                  # how often the use of a session is written down
CODE_S = 600
TRIES = 5                       # per code
BROWSER_S = 365 * 86400         # how long a browser is known
PERSON_LETTERS = 5              # an hour, to one person
DAY_LETTERS = 10                # a day, to one person: together with TRIES at most 50 guesses a day
ALL_LETTERS = 60                # an hour, to everybody
NOTICE_WAITS = (0, 2, 10)       # seconds before each try to tell an account that access ended
RETELL_S = 60                   # and then again and again, also after a restart
MAX_TICKET_ACCOUNTS = 51        # more addresses would not fit into panel_tickets.MAX_LEN
MAX_ASKED = 256                 # requests for a code that wait, strangers can make them
MAIL_S = 10
WRONG_S = 0.1                   # every refused code takes this long, whether the address is known or not
MAX_BODY = 16 * 1024
MAX_DRAIN = 256 * 1024
HEADER_S = 3.0
BODY_S = 5.0
_RANK = {role: rank for rank, role in enumerate(ROLES.values())}
_CODE = re.compile(r"[0-9]{6}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_FILE = re.compile(r"/(?:favicon\.svg|assets/[A-Za-z0-9_-][A-Za-z0-9._-]*)")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS people (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, created_at REAL);
-- members.id is the key of a ticket: an account refuses a closed number for good, so none is used twice
CREATE TABLE IF NOT EXISTS members (id INTEGER PRIMARY KEY AUTOINCREMENT, person_id INTEGER, url TEXT, role TEXT,
  added_at REAL, by_key INTEGER, UNIQUE (person_id, url));
-- numbers that an account has not been told about yet: until then somebody may still be signed in there
CREATE TABLE IF NOT EXISTS ended (id INTEGER PRIMARY KEY, url TEXT, at REAL);
-- a code belongs to the browser that asked for it, so that a stranger can neither use up its tries nor replace it
CREATE TABLE IF NOT EXISTS codes (browser TEXT PRIMARY KEY, person_id INTEGER, hash TEXT, expires_at REAL, tries INTEGER);
-- browser is set when the person had signed in there before: strangers do not use up these letters
CREATE TABLE IF NOT EXISTS sent (person_id INTEGER, browser TEXT, at REAL);
CREATE TABLE IF NOT EXISTS known (browser TEXT, person_id INTEGER, at REAL, PRIMARY KEY (browser, person_id));
CREATE TABLE IF NOT EXISTS sessions (hash TEXT PRIMARY KEY, person_id INTEGER, created_at REAL, last_used_at REAL,
  expires_at REAL);
CREATE TABLE IF NOT EXISTS wanted (person_id INTEGER, username TEXT, at REAL, PRIMARY KEY (person_id, username));
"""


# ---------------------------------------------------------------------------------------------------- settings
@dataclass(frozen=True)
class ProfileConfig:
    name: str
    host: str
    port: int
    url: str                     # where browsers open it: the cookie and the tickets go by it
    db: Path
    static_dir: Path | None
    mail_url: str                # empty: codes go to the log, for a test server
    accounts: tuple[PanelAccount, ...]


def load_config(path: Path) -> ProfileConfig:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if unknown := set(raw) - {"name", "listen", "url", "db", "static_dir", "mail_url", "accounts"}:
        raise ValueError(f"unknown profile keys: {', '.join(sorted(unknown))}")
    name = str(raw.get("name", "profile"))
    if not _NAME.match(name):
        raise ValueError(f"bad name {name!r}")
    host, _, port = str(raw.get("listen", "127.0.0.1:8745")).rpartition(":")
    if not host or ":" in host or not port.isdecimal() or not 0 < int(port) < 65536:
        raise ValueError("listen must look like 127.0.0.1:8745")
    url = panel_address(raw.get("url"), "url")
    accounts = _load_panel_accounts({"accounts": raw.get("accounts", [])}, panel_url=url)
    if url.split("://", 1)[1] in {account.url.split("://", 1)[1] for account in accounts}:
        raise ValueError("no account may have the address of the profile")
    db = Path(raw.get("db", "profile.db"))
    if not db.is_absolute():
        db = Path(os.environ.get("STATE_DIRECTORY") or path.parent) / db
    static, mail = raw.get("static_dir"), raw.get("mail_url") or ""
    if mail:
        panel_address(mail, "mail_url")         # checked only: the exact path counts, a server may redirect the other one
    return ProfileConfig(name, host, int(port), url, db, (path.parent / static).resolve() if static else None,
                         mail, accounts)


def normal_email(value: object) -> str:
    """The one spelling of an address, empty when it is none. ASCII only, so nothing breaks a line or looks alike."""
    if not isinstance(value, str):
        return ""
    email = value.strip()
    local, _, domain = email.partition("@")
    if (not local or not domain or "@" in domain or len(email) > 254 or not email.isascii()
            or not email.isprintable() or " " in email):
        return ""
    return email.lower()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------- storage
class ProfileStore:
    """All SQL of the profile. Every method is called inside ``tx()``."""

    def __init__(self, path: Path):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    @contextmanager
    def tx(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def close(self) -> None:
        self._db.close()

    def _one(self, sql: str, *args) -> sqlite3.Row | None:
        return self._db.execute(sql, args).fetchone()

    def _all(self, sql: str, *args) -> list[sqlite3.Row]:
        return self._db.execute(sql, args).fetchall()

    def person_id(self, email: str) -> int | None:
        row = self._one("SELECT id FROM people WHERE email=?", email)
        return row and row["id"]

    def add_person(self, email: str, now: float) -> int:
        return self._db.execute("INSERT INTO people (email, created_at) VALUES (?, ?)", (email, now)).lastrowid

    def letters(self, since: float, person: int | None = None, browser: str | None = None) -> int:
        """To strangers, or to this browser that the person is known to use."""
        return self._one("SELECT COUNT(*) FROM sent WHERE at>? AND (? IS NULL OR person_id=?) AND browser IS ?",
                         since, person, person, browser)[0]

    def new_code(self, person: int, browser: str, known: bool, code_hash: str, now: float) -> None:
        self._db.execute("DELETE FROM sent WHERE at<=?", (now - DAY,))
        self._db.execute("DELETE FROM codes WHERE expires_at<=?", (now,))
        self._db.execute("INSERT INTO sent VALUES (?, ?, ?)", (person, browser if known else None, now))
        self._db.execute("INSERT OR REPLACE INTO codes VALUES (?, ?, ?, ?, 0)", (browser, person, code_hash, now + CODE_S))

    def try_code(self, person: int, browser: str, now: float) -> str | None:
        """Counts the try and only then gives out what to compare with."""
        counted = self._db.execute(
            "UPDATE codes SET tries=tries+1 WHERE browser=? AND person_id=? AND tries<? AND expires_at>?",
            (browser, person, TRIES, now)).rowcount
        return self._one("SELECT hash FROM codes WHERE browser=?", browser)["hash"] if counted else None

    def drop_code(self, browser: str) -> None:
        self._db.execute("DELETE FROM codes WHERE browser=?", (browser,))

    def knows(self, person: int, browser: str) -> bool:
        return self._one("SELECT 1 FROM known WHERE browser=? AND person_id=?", browser, person) is not None

    def remember(self, person: int, browser: str, now: float) -> None:
        self._db.execute("DELETE FROM known WHERE at<=?", (now - BROWSER_S,))
        self._db.execute("INSERT OR REPLACE INTO known VALUES (?, ?, ?)", (browser, person, now))

    def add_session(self, digest: str, person: int, now: float) -> None:
        self._db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
        self._db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)", (digest, person, now, now, now + SESSION_S))

    def session(self, digest: str, now: float) -> sqlite3.Row | None:
        return self._one("SELECT s.person_id, s.last_used_at, p.email FROM sessions s JOIN people p ON p.id=s.person_id "
                         "WHERE s.hash=? AND s.expires_at>?", digest, now)

    def touch_session(self, digest: str, now: float) -> None:
        self._db.execute("UPDATE sessions SET last_used_at=?, expires_at=? WHERE hash=?",
                         (now, now + SESSION_S, digest))

    def drop_session(self, digest: str) -> None:
        self._db.execute("DELETE FROM sessions WHERE hash=?", (digest,))

    def signed_in(self, person: int, now: float) -> bool:
        return self._one("SELECT 1 FROM sessions WHERE person_id=? AND expires_at>?", person, now) is not None

    def members(self, person: int) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM members WHERE person_id=? ORDER BY added_at, id", person)

    def member(self, person: int, url: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM members WHERE person_id=? AND url=?", person, url)

    def add_member(self, person: int, url: str, role: str, added_at: float, by_key: bool) -> None:
        self._db.execute("INSERT INTO members (person_id, url, role, added_at, by_key) VALUES (?, ?, ?, ?, ?)",
                         (person, url, role, added_at, by_key))

    def drop_member(self, member_id: int, now: float) -> None:
        self._db.execute("INSERT INTO ended SELECT id, url, ? FROM members WHERE id=?", (now, member_id))
        self._db.execute("DELETE FROM members WHERE id=?", (member_id,))

    def ended(self, now: float) -> list[sqlite3.Row]:
        """Without the numbers whose sign-ins have run out by themselves."""
        self._db.execute("DELETE FROM ended WHERE at<=?", (now - ACCOUNT_SESSION_S - HOUR,))
        return self._all("SELECT * FROM ended ORDER BY id")

    def told(self, member_id: int) -> None:
        self._db.execute("DELETE FROM ended WHERE id=?", (member_id,))

    def people(self, url: str) -> list[sqlite3.Row]:
        return self._all("SELECT p.id, p.email, m.role, m.by_key FROM members m JOIN people p ON p.id=m.person_id WHERE m.url=? "
                         "ORDER BY p.email", url)

    def owners(self, url: str) -> int:
        return self._one("SELECT COUNT(*) FROM members WHERE url=? AND role='owner'", url)[0]

    def wanted(self, person: int) -> list[sqlite3.Row]:
        return self._all("SELECT username, at FROM wanted WHERE person_id=? ORDER BY at, username", person)

    def add_wanted(self, person: int, username: str, now: float) -> None:
        self._db.execute("INSERT OR IGNORE INTO wanted VALUES (?, ?, ?)", (person, username, now))

    def drop_wanted(self, person: int, username: str) -> None:
        self._db.execute("DELETE FROM wanted WHERE person_id=? AND username=?", (person, username))


# ---------------------------------------------------------------------------------------------------- outgoing
def _connection(url: str, timeout: float) -> tuple[http.client.HTTPConnection, str]:
    """To an address of the config, and the path in it. http.client follows no redirect."""
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    return kind(parts.hostname, parts.port, timeout=timeout), parts.path


def ask_account(url: str, path: str, key: str) -> tuple[int, object]:
    """Status and data of what the account at this address tells whoever has this key, (0, None) without an answer."""
    connection, prefix = _connection(url, KEY_S)
    try:
        connection.request("GET", f"{prefix}/api/v1{path}", headers={"Authorization": f"Bearer {key}"})
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read(64 * 1024))["data"] if answer.status == 200 else None
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return 0, None
    finally:
        connection.close()


def mailer(url: str, key: str) -> Callable[[str, str, str], None]:
    def send(to: str, code: str, lang: str) -> None:
        connection, path = _connection(url, MAIL_S)
        try:
            connection.request("POST", path or "/", json.dumps({"to": to, "code": code, "lang": lang}).encode(),
                               {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                "User-Agent": "dmtrigger-profile"})
            status = connection.getresponse().status
        finally:
            connection.close()
        if not 200 <= status < 300:
            log.warning("a letter with a code was not accepted: status %d", status)

    return send


def log_code(to: str, code: str, lang: str) -> None:
    """Without mail_url, on a test server."""
    log.warning("code for %s: %s", to, code)


# ---------------------------------------------------------------------------------------------------- rules
@dataclass(frozen=True)
class Visit:
    """Who makes a request."""
    session: str                 # SHA-256 of the cookie
    person: int
    email: str
    renew: bool                  # the browser gets the cookie again, so that it lasts as long as the session


class Profile:
    def __init__(self, config: ProfileConfig, store: ProfileStore, panel_secret: str, *,
                 send_mail: Callable[[str, str, str], None], clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, post_notice: Callable[[str, str], bool] = post_notice,
                 ask_photo: Callable[[str, str], dict | None] = ask_photo,
                 ask_account: Callable[[str, str, str], tuple[int, object]] = ask_account):
        self.config, self.store, self.clock = config, store, clock
        self.accounts = {account.url: account.name for account in config.accounts}
        self._secret = panel_secret
        self._send_mail, self._sleep, self._post = send_mail, sleep, post_notice
        self._ask_photo, self._ask_account = ask_photo, ask_account
        self._code_key = secrets.token_bytes(32)
        self._slots = {what: threading.BoundedSemaphore(MAX_ENTERING) for what in ("key", "photo")}
        self._running: list[threading.Thread] = []
        self._running_lock = threading.Lock()
        self._asked: queue.Queue = queue.Queue(MAX_ASKED)
        threading.Thread(target=self._write_letters, daemon=True).start()
        self._closing = threading.Event()
        self._teller = threading.Thread(target=self._retell, daemon=True)
        self._teller.start()

    def close(self) -> None:
        self._asked.put(None)
        self._closing.set()
        self._teller.join(10)

    def settle(self) -> None:
        """Wait for the letters and notices that are under way."""
        self._asked.join()
        with self._running_lock:
            running = list(self._running)
        for thread in running:
            thread.join(30)

    def _background(self, work: Callable, *args) -> None:
        thread = threading.Thread(target=work, args=args, daemon=True)
        thread.start()
        with self._running_lock:
            self._running = [*(t for t in self._running if t.is_alive()), thread]

    @contextmanager
    def _slot(self, what: str):
        if not self._slots[what].acquire(blocking=False):
            raise APIError(503, "service_unavailable", "Try again in a moment.")
        try:
            yield
        finally:
            self._slots[what].release()

    # ---- codes and sessions

    def _hash(self, code: str) -> str:
        return hmac.new(self._code_key, code.encode(), hashlib.sha256).hexdigest()

    def request_code(self, browser: str, email: object, lang: object) -> None:
        """Looks nothing up here, so that a known and an unknown address take the same time."""
        address = normal_email(email)
        if not address:
            return
        try:
            self._asked.put_nowait((_digest(browser), address, "ru" if lang == "ru" else "en"))
        except queue.Full:
            log.warning("too many codes are asked for, one request was dropped")

    def _write_letters(self) -> None:
        while True:
            asked = self._asked.get()
            try:
                if asked is None:
                    return
                self._write_letter(*asked)
            except Exception as exc:            # the type only, a message could repeat the address
                log.error("a code could not be prepared: %s", type(exc).__name__)
            finally:
                self._asked.task_done()

    def _write_letter(self, browser: str, email: str, lang: str) -> None:
        now = self.clock()
        code = f"{secrets.randbelow(1_000_000):06d}"
        with self.store.tx():
            person = self.store.person_id(email)
            if person is None:
                return
            known = self.store.knows(person, browser)
            if self._enough(person, browser if known else None, now):
                return                          # the code of the last letter stays
            self.store.new_code(person, browser, known, self._hash(code), now)
        self._background(self._send, email, code, lang)

    def _enough(self, person: int, known: str | None, now: float) -> bool:
        """A browser where the person has signed in before has its own letters. Without that, anybody who knows the
        address could keep the person out by asking for codes."""
        letters = self.store.letters
        return (letters(now - HOUR, person, known) >= PERSON_LETTERS or letters(now - DAY, person, known) >= DAY_LETTERS
                or known is None and letters(now - HOUR) >= ALL_LETTERS)

    def _send(self, email: str, code: str, lang: str) -> None:
        try:
            self._send_mail(email, code, lang)
        except Exception as exc:
            log.warning("a letter with a code was not sent: %s", type(exc).__name__)

    def enter(self, browser: str, email: object, code: object) -> tuple[str, str]:
        """The address and the token of a new session."""
        address, started, asked = normal_email(email), time.monotonic(), _digest(browser)
        given = self._hash(code if isinstance(code, str) and _CODE.fullmatch(code) else "")
        token, now = secrets.token_urlsafe(32), self.clock()
        with self.store.tx():
            person = self.store.person_id(address) if address else None
            stored = None if person is None else self.store.try_code(person, asked, now)
            fits = hmac.compare_digest(stored or "", given)
            if fits:
                self.store.drop_code(asked)
                self.store.remember(person, asked, now)
                self.store.add_session(_digest(token), person, now)
        if not fits:
            time.sleep(max(0.0, started + WRONG_S - time.monotonic()))
            raise APIError(403, "wrong_code", "This code does not fit. Ask for a new one.")
        return address, token

    def visit(self, token: str | None) -> Visit | None:
        if not token:
            return None
        digest, now = _digest(token), self.clock()
        with self.store.tx():
            row = self.store.session(digest, now)
            if row is None:
                return None
            renew = now - row["last_used_at"] >= TOUCH_S
            if renew:
                self.store.touch_session(digest, now)
        return Visit(digest, row["person_id"], row["email"], renew)

    def leave(self, visit: Visit) -> None:
        ended = []
        with self.store.tx():
            self.store.drop_session(visit.session)
            if not self.store.signed_in(visit.person, self.clock()):
                # new numbers, because the accounts refuse the old ones from now on
                ended = [self._replace(member, member["role"], member["by_key"]) for member in self.store.members(visit.person)]
        self._tell(ended)

    # ---- memberships, all inside a transaction

    def _still(self, visit: Visit) -> None:
        """The session may have ended since the request began."""
        if self.store.session(visit.session, self.clock()) is None:
            raise APIError(401, "unauthorized", "Sign in again.")

    def _mine(self, visit: Visit, url: object) -> sqlite3.Row:
        self._still(visit)
        member = self.store.member(visit.person, url) if isinstance(url, str) and url in self.accounts else None
        if member is None:
            raise APIError(422, "unknown_account", "This account is not in your profile.")
        return member

    def _owned(self, visit: Visit, url: object) -> None:
        if self._mine(visit, url)["role"] != "owner":
            raise APIError(403, "not_owner", "Only an owner of this account can do this.")

    def _replace(self, member: sqlite3.Row, role: str, by_key: bool) -> tuple[str, int]:
        """The membership under a new number. The old address and number, to tell the account."""
        self.store.drop_member(member["id"], self.clock())
        self.store.add_member(member["person_id"], member["url"], role, member["added_at"], by_key)
        return member["url"], member["id"]

    def _give(self, person: int, url: str, role: str, *, by_key: bool = False) -> list[tuple[str, int]]:
        """A key only raises a role. It stays visible who came by a key: closing the key does not take the access away."""
        member = self.store.member(person, url)
        if member is None:
            self.store.add_member(person, url, role, self.clock(), by_key)
            return []
        if member["role"] == role or by_key and _RANK[member["role"]] > _RANK[role]:
            return []
        return [self._replace(member, role, by_key)]

    def _keep_an_owner(self, url: str, person: int) -> None:
        member = self.store.member(person, url)
        if member is not None and member["role"] == "owner" and self.store.owners(url) < 2:
            raise APIError(409, "last_owner", "This is the last owner of the account.")

    # ---- telling the accounts

    def _tell(self, ended: list[tuple[str, int]]) -> None:
        if ended and not self._secret:
            log.warning("without panel_secret the accounts are not told that access ended")
            return
        for url, key in ended:
            self._background(self._notify, url, key)

    def _told(self, url: str, key: int) -> bool:
        if not self._post(url, panel_tickets.notice(self._secret, issuer=self.config.url, key=key, audience=url,
                                                    now=self.clock())):
            return False
        with self.store.tx():
            self.store.told(key)
        return True

    def _notify(self, url: str, key: int) -> None:
        for wait in NOTICE_WAITS:
            self._sleep(wait)
            if self._told(url, key):
                return
        log.warning("%s did not take the notice that access ended, it will be told again",
                    self.accounts.get(url, "a detached account"))

    def tell_again(self) -> None:
        """What an account has not taken yet: it was away, or the profile stopped before it could tell."""
        with self.store.tx():
            waiting = self.store.ended(self.clock())
        silent = set()
        for row in waiting:
            if row["url"] not in silent and not self._told(row["url"], row["id"]):
                silent.add(row["url"])

    def _retell(self) -> None:
        while self._secret:
            try:
                self.tell_again()
            except Exception as exc:            # the next round may work
                log.error("accounts could not be told that access ended: %s", type(exc).__name__)
            if self._closing.wait(RETELL_S):
                return

    # ---- what a signed-in person does

    def me(self, visit: Visit) -> dict:
        with self.store.tx():
            self._still(visit)
            roles = {member["url"]: member["role"] for member in self.store.members(visit.person)}
            wanted = self._waiting(visit.person, roles)
        return {"email": visit.email, "wanted": wanted,
                "accounts": [{"name": name, "url": url, "role": roles[url]}
                             for url, name in self.accounts.items() if url in roles]}

    def open(self, visit: Visit, url: object) -> dict:
        with self.store.tx():
            member = self._mine(visit, url)
            mine = [m["url"] for m in self.store.members(visit.person) if m["url"] in self.accounts]
        mine.sort(key=lambda one: one != url)
        return {"from": self.config.url, "ticket": panel_tickets.issue(
            self._secret, issuer=self.config.url, key=member["id"], audience=url, name=visit.email[:NAME_MAX],
            role=member["role"], now=self.clock(), accounts=mine[:MAX_TICKET_ACCOUNTS])}

    def photo(self, visit: Visit, url: object) -> dict:
        with self.store.tx():
            member = self._mine(visit, url)
        with self._slot("photo"):
            found = self._ask_photo(url, panel_tickets.notice(self._secret, issuer=self.config.url, key=member["id"],
                                                              audience=url, now=self.clock(),
                                                              purpose=panel_tickets.PHOTO))
        if found is None:
            raise APIError(503, "service_unavailable", "The account does not answer.")
        return found

    def add_by_key(self, visit: Visit, key: object) -> dict:
        if not is_key(key):
            raise APIError(403, "unknown_key", "No account knows this access key.")
        with self._slot("key"):
            found = self._opens(key)
        with self.store.tx():
            self._still(visit)
            ended = [old for url, role in found.items() for old in self._give(visit.person, url, role, by_key=True)]
        self._tell(ended)
        return self.me(visit)

    def _opens(self, key: str) -> dict[str, str]:
        """The accounts that this key opens, each with its role. Only the addresses of the config get to see it, and it
        is not kept."""
        answers: dict[str, tuple[int, object]] = {}
        done = threading.Semaphore(0)

        def one(url: str) -> None:
            try:
                answers[url] = self._ask_account(url, "/me", key)
            finally:
                done.release()

        for url in self.accounts:
            threading.Thread(target=one, args=(url,), daemon=True).start()
        deadline = time.monotonic() + KEY_S
        for _ in self.accounts:
            if not done.acquire(timeout=max(0.0, deadline - time.monotonic())):
                break
            if any(status == 200 for status, _ in answers.copy().values()):
                break
        said = answers.copy()
        knew = {url: data.get("role") for url, (status, data) in said.items()
                if status == 200 and isinstance(data, dict)}
        found: dict[str, str] = {}
        for url, role in knew.items():
            if role in _RANK:
                for each in self._reach(url, key):
                    found[each] = max(role, found.get(each, role), key=_RANK.__getitem__)
        if found:
            return found
        if AGENT_ROLE in knew.values():
            raise APIError(403, "agent_key", "This is the key of an AI agent. It cannot be used to add an account.")
        if not knew and any(said.get(url, (0, None))[0] not in (200, 401, 403) for url in self.accounts):
            raise APIError(503, "service_unavailable", "An account does not answer.")
        raise APIError(403, "unknown_key", "No account knows this access key.")

    def _reach(self, url: str, key: str) -> list[str]:
        """The account that knows the key, and those it lists as open to this key."""
        status, data = self._ask_account(url, "/accounts", key)
        if status != 200 or not isinstance(data, dict):
            raise APIError(503, "service_unavailable", "An account does not answer.")
        if data.get("signed_in_from") is not None:
            return []                           # a key for a few hours must not become access for good
        listed = data.get("accounts")
        if data.get("shared") is not True or not isinstance(listed, list):
            return [url]
        # never more than the account lists: the profile may also know accounts of other owners
        return [url, *(one["url"] for one in listed
                       if isinstance(one, dict) and isinstance(one.get("url"), str) and one["url"] in self.accounts)]

    def remove(self, visit: Visit, url: object) -> dict:
        with self.store.tx():
            member = self._mine(visit, url)
            self.store.drop_member(member["id"], self.clock())
        self._tell([(member["url"], member["id"])])
        return self.me(visit)

    def _list(self, visit: Visit, url: str) -> dict:
        """The people of an account, for its owner: nobody else, also not who has just stopped being one."""
        mine = self.store.member(visit.person, url)
        if mine is None or mine["role"] != "owner":
            return {"people": []}
        return {"people": [{"email": row["email"], "role": row["role"], "you": row["id"] == visit.person,
                            "by_key": bool(row["by_key"])}
                           for row in self.store.people(url)]}

    def people(self, visit: Visit, url: object) -> dict:
        with self.store.tx():
            self._owned(visit, url)
            return self._list(visit, url)

    def give(self, visit: Visit, url: object, email: object, role: object) -> dict:
        address = normal_email(email)
        if not address:
            raise APIError(422, "invalid_email", "This is not an e-mail address.")
        if not isinstance(role, str) or role not in _RANK:
            raise APIError(422, "invalid_role", "Unknown role.")
        with self.store.tx():
            self._owned(visit, url)
            person = self.store.person_id(address) or self.store.add_person(address, self.clock())
            if role != "owner":
                self._keep_an_owner(url, person)
            ended = self._give(person, url, role)
            answer = self._list(visit, url)
        self._tell(ended)
        return answer

    def take(self, visit: Visit, url: object, email: object) -> dict:
        address, ended = normal_email(email), []
        with self.store.tx():
            self._owned(visit, url)
            person = self.store.person_id(address)
            member = None if person is None else self.store.member(person, url)
            if member is not None:
                self._keep_an_owner(url, person)
                self.store.drop_member(member["id"], self.clock())
                ended = [(member["url"], member["id"])]
            answer = self._list(visit, url)
        self._tell(ended)
        return answer

    def _waiting(self, person: int, roles: dict) -> list[dict]:
        """The wanted accounts, without those that are in the profile by now."""
        there = {self.accounts[url].lstrip("@").lower() for url in roles if url in self.accounts}
        return [dict(row) for row in self.store.wanted(person) if row["username"] not in there]

    def want(self, visit: Visit, username: object, *, cancel: bool = False) -> dict:
        name = username.strip().removeprefix("@").lower() if isinstance(username, str) else ""
        if not _USERNAME.fullmatch(name) or ".." in name:
            raise APIError(422, "invalid_username", "This is not a username of Instagram.")
        with self.store.tx():
            self._still(visit)
            roles = {member["url"]: member["role"] for member in self.store.members(visit.person)}
            if "owner" not in roles.values() and not cancel:
                raise APIError(403, "not_allowed", "Only an owner of an account can do this.")
            waiting = [one["username"] for one in self._waiting(visit.person, roles)]
            if cancel:
                self.store.drop_wanted(visit.person, name)
            elif name in {self.accounts[url].lstrip("@").lower() for url in roles if url in self.accounts}:
                raise APIError(409, "already_here", "This account is already in the list.")
            elif name not in waiting:
                if len(waiting) >= MAX_WANTED:
                    raise APIError(409, "too_many", "Too many accounts are waiting already.")
                self.store.add_wanted(visit.person, name, self.clock())
                log.warning("another account is wanted in the profile, waiting: %d", len(waiting) + 1)
        return self.me(visit)

    def grant(self, email: str, url: str, role: str) -> None:
        """From the command line of the server: no owner has to be there yet."""
        with self.store.tx():
            person = self.store.person_id(email) or self.store.add_person(email, self.clock())
            ended = self._give(person, url, role)
        self._tell(ended)


# ---------------------------------------------------------------------------------------------------- HTTP
def _entered(profile: Profile, browser: str, args: dict) -> tuple[dict, str]:
    email, token = profile.enter(browser, args["email"], args["code"])
    return {"email": email}, token


def _left(profile: Profile, visit: Visit) -> tuple[dict, str]:
    profile.leave(visit)
    return {"left": True}, ""


def _asked(profile: Profile, browser: str, args: dict) -> tuple[dict, None]:
    profile.request_code(browser, args["email"], args.get("lang"))
    return {"sent": True}, None


# (method, path): needs a session, fields, optional fields, what answers -> (data, new session or None, "" to clear it).
# It gets the visit, or without a session the token of the browser.
_ROUTES: dict[tuple[str, str], tuple[bool, tuple[str, ...], tuple[str, ...], Callable]] = {
    ("POST", "/api/profile/code"): (False, ("email",), ("lang",), _asked),
    ("POST", "/api/profile/enter"): (False, ("email", "code"), (), _entered),
    ("POST", "/api/profile/leave"): (True, (), (), lambda p, v, a: _left(p, v)),
    ("GET", "/api/profile/me"): (True, (), (), lambda p, v, a: (p.me(v), None)),
    ("POST", "/api/profile/open"): (True, ("url",), (), lambda p, v, a: (p.open(v, a["url"]), None)),
    ("GET", "/api/profile/photo"): (True, ("url",), (), lambda p, v, a: (p.photo(v, a["url"]), None)),
    ("POST", "/api/profile/accounts"): (True, ("key",), (), lambda p, v, a: (p.add_by_key(v, a["key"]), None)),
    ("DELETE", "/api/profile/accounts"): (True, ("url",), (), lambda p, v, a: (p.remove(v, a["url"]), None)),
    ("GET", "/api/profile/people"): (True, ("url",), (), lambda p, v, a: (p.people(v, a["url"]), None)),
    ("POST", "/api/profile/people"): (True, ("url", "email", "role"), (),
                                      lambda p, v, a: (p.give(v, a["url"], a["email"], a["role"]), None)),
    ("DELETE", "/api/profile/people"): (True, ("url", "email"), (),
                                        lambda p, v, a: (p.take(v, a["url"], a["email"]), None)),
    ("POST", "/api/profile/wanted"): (True, ("username",), (), lambda p, v, a: (p.want(v, a["username"]), None)),
    ("POST", "/api/profile/wanted/cancel"): (True, ("username",), (),
                                             lambda p, v, a: (p.want(v, a["username"], cancel=True), None)),
}


class ProfileServer(BoundedHTTPServer):
    daemon_threads = True
    request_queue_size = 64


def make_server(profile: Profile, host: str, port: int) -> ProfileServer:
    config = profile.config
    parts = urlsplit(config.url)
    https = parts.scheme == "https"
    origin = f"{parts.scheme}://{parts.netloc}"
    session_cookie = "__Host-dmt" if https else "dmt"
    browser_cookie = session_cookie + "-browser"       # says nothing about who is signed in, only which browser it is

    def set_cookie(name: str, token: str, seconds: int) -> str:
        return (f"{name}={token}; Path=/;{' Secure;' if https else ''} HttpOnly; SameSite=Lax; "
                f"Max-Age={seconds if token else 0}")

    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def version_string(self) -> str:
            return "dmtrigger"

        def setup(self) -> None:
            super().setup()
            limit_headers(self, HEADER_S)

        def log_message(self, *args) -> None:  # the query names accounts
            pass

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
            self.close_connection = True
            self.request_version = "HTTP/1.0"       # an unreadable request counts as 0.9, which has no status line
            self._reply(json_error(404 if code == 501 else int(code), "invalid_request", "Invalid request"))

        def _write(self, status: int, body: bytes, content_type: str, cache: str, cookies: tuple[str, ...] = ()) -> None:
            self.send_response(status)
            for name, value in _BROWSER_HEADERS.items():
                self.send_header(name, value)
            if https:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            for cookie in cookies:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _reply(self, response, cookies: tuple[str, ...] = ()) -> None:
            self._write(response.status, response.body, response.content_type, "no-store", cookies)

        def do_GET(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            try:
                self._dispatch()
            except APIError as exc:
                self._reply(json_error(exc.status, exc.code, exc.message, exc.details))
            except OSError:
                return
            except Exception as exc:        # the type only, a message could repeat what was sent
                log.error("a request failed: %s", type(exc).__name__)
                self._reply(json_error(500, "internal_error", "Internal server error"))

        do_HEAD = do_POST = do_DELETE = do_GET

        def _read(self, n: int, seconds: float) -> bytes:
            deadline, chunks = time.monotonic() + seconds, []
            while n > 0 and (left := deadline - time.monotonic()) > 0:
                self.connection.settimeout(left)
                chunk = self.rfile.read1(min(65536, n))
                if not chunk:
                    break
                chunks.append(chunk)
                n -= len(chunk)
            self.connection.settimeout(self.timeout)
            return b"".join(chunks)

        def _body(self) -> bytes:
            """Read before anything is refused: closing on unread bytes would lose the answer."""
            lengths = self.headers.get_all("Content-Length", [])
            size = lengths[0].strip() if lengths else "0"
            if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1 \
                    or not (size.isascii() and size.isdigit()):
                raise APIError(400, "invalid_request", "Invalid request")
            n = int(size) if len(size) < 10 else MAX_DRAIN
            if n > MAX_BODY:
                self._read(min(n, MAX_DRAIN), 1.0)
                raise APIError(413, "payload_too_large", "Request body too large")
            raw = self._read(n, BODY_S)
            if len(raw) != n:
                raise APIError(400, "invalid_request", "Incomplete request body")
            return raw

        def _dispatch(self) -> None:
            raw = self._body()
            try:
                url = urlsplit(self.path)
            except ValueError:
                raise APIError(400, "invalid_request", "Invalid request target") from None
            if not url.path.startswith("/api/"):
                return self._static(url.path)
            method = self.command
            if (method, url.path) not in _ROUTES:
                if any(path == url.path for _, path in _ROUTES):
                    raise APIError(405, "method_not_allowed", "Method not allowed")
                raise APIError(404, "not_found", "Not found")
            if method != "GET" and (self.headers.get_all("Origin", []) != [origin]
                                    or self.headers.get_content_type() != "application/json"):
                raise APIError(403, "wrong_origin", "This request did not come from the profile page.")
            needs, required, optional, answer = _ROUTES[method, url.path]
            token = self._token(session_cookie if needs else browser_cookie)
            visit = profile.visit(token) if needs else None
            if needs and visit is None:
                raise APIError(401, "unauthorized", "Sign in again.")
            if method == "GET":
                args = dict(parse_qsl(url.query, keep_blank_values=True))
            else:
                try:
                    args = _loads_strict_json(raw) if not url.query else None
                except (ValueError, RecursionError):
                    raise APIError(400, "invalid_json", "Request body must be valid JSON") from None
            if not isinstance(args, dict) or not set(required) <= set(args) <= {*required, *optional}:
                raise APIError(422, "invalid_query" if method == "GET" else "invalid_request", "Unexpected fields")
            cookies = ()
            if needs:
                data, new = answer(profile, visit, args)
                if new is None and visit.renew:
                    new = token
            else:
                browser = token or secrets.token_urlsafe(32)
                data, new = answer(profile, browser, args)
                cookies = (set_cookie(browser_cookie, browser, BROWSER_S),)
            if new is not None:
                cookies += (set_cookie(session_cookie, new, SESSION_S),)
            self._reply(json_ok(data), cookies)

        def _token(self, cookie: str) -> str | None:
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == cookie and _TOKEN.fullmatch(value):
                    return value
            return None

        def _static(self, path: str) -> None:
            """The page of the profile and what it loads, nothing else of the panel build."""
            name = "profile.html" if path == "/" else path[1:] if _FILE.fullmatch(path) else None
            if self.command not in ("GET", "HEAD"):
                raise APIError(405, "method_not_allowed", "Method not allowed")
            if name is None or config.static_dir is None:
                raise APIError(404, "not_found", "Not found")
            file = config.static_dir / name
            try:
                data = file.read_bytes()
            except OSError:
                raise APIError(404, "not_found", "Not found") from None
            hashed = name.startswith("assets/") and _HASHED_ASSET.fullmatch(file.name)
            self._write(200, data, _guess_content_type(file),
                        "public, max-age=31536000, immutable" if hashed else "no-cache")

    return ProfileServer((host, port), Handler)


# ---------------------------------------------------------------------------------------------------- commands
def _secrets(directory: str | None) -> tuple[str, Path]:
    """panel_secret and the folder it came from."""
    secret = load_secrets(directory, require_token=False, require_app_secret=False,
                          require_verify_token=False).panel_secret
    if not secret:
        raise RuntimeError("credential panel_secret is missing, the profile needs the one of the accounts")
    return secret, Path(directory or os.environ["CREDENTIALS_DIRECTORY"])


def _mail_key(folder: Path) -> str:
    path = folder / "mail_key"
    key = path.read_text(encoding="utf-8").strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise RuntimeError("credential mail_key is not a key")
    if str(folder) != os.environ.get("CREDENTIALS_DIRECTORY"):
        _check_private(path)
    return key


def serve(path: Path, secrets_dir: str | None = None) -> int:
    config = load_config(path)
    secret, folder = _secrets(secrets_dir)
    send = mailer(config.mail_url, _mail_key(folder)) if config.mail_url else log_code
    store = ProfileStore(config.db)
    profile = Profile(config, store, secret, send_mail=send)
    try:
        server = make_server(profile, config.host, config.port)

        def bye(*_) -> None:
            threading.Thread(target=server.shutdown, name="shutdown", daemon=True).start()

        signal.signal(signal.SIGTERM, bye)
        signal.signal(signal.SIGINT, bye)
        if not config.mail_url:
            log.warning("mail_url is empty: the codes are written to this log")
        log.info("listening on %s:%d for %d accounts", config.host, config.port, len(config.accounts))
        server.serve_forever()
        server.server_close()
    finally:
        profile.close()
        store.close()
    return 0


def add_person(a: Namespace, out: Callable[[str], None] = print) -> int:
    """`profile person`: the first owner of an account, or anybody else."""
    try:
        config = load_config(Path(a.config).resolve())
        email, url = normal_email(a.email), panel_address(a.account, "--account")
        if not email:
            raise ValueError("this is not an e-mail address")
        if url not in {account.url for account in config.accounts}:
            raise ValueError("this address is not in [[accounts]] of the config")
        if os.name == "posix" and config.db.exists() and config.db.stat().st_uid != os.geteuid():
            # SQLite would leave files beside it that the service cannot open
            raise ValueError(f"{config.db} belongs to another user, run this as the user of the service "
                             "(see deploy/dmtrigger-profile.service)")
        given = a.secrets or os.environ.get("CREDENTIALS_DIRECTORY")
        store = ProfileStore(config.db)
        profile = Profile(config, store, _secrets(a.secrets)[0] if given else "", send_mail=log_code)
        try:
            profile.grant(email, url, a.role)
            profile.settle()
        finally:
            profile.close()
            store.close()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        out(f"profile person: {exc}")
        return 1
    out(f"{email} is {a.role} of {url} in {config.db}")
    return 0
