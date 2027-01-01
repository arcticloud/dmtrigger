"""What the core needs from a messenger: verify and parse its webhooks, send, and classify the answers.

A channel never touches flows, jobs or contacts. Every call returns a Result; the core decides about retries and pauses.
Error texts of a messenger are never stored or logged, they can echo parts of the request. Only codes are kept.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Callable

from ..config import Account, Secrets
from ..entrypoints import REF_MAX
from ..events import Event, verify_signature
from ..window import DM_WINDOW

if TYPE_CHECKING:
    from ..store import Store

TIMEOUT = 20

# transport(method, url, headers, body) -> (status, headers, body). Raises NotSent if the request surely never left.
Transport = Callable[[str, str, dict, bytes | None], tuple[int, dict, bytes]]


class NotSent(Exception):
    """Connection could not be opened: safe to retry, the other side never saw the request."""


@dataclass(frozen=True)
class Result:
    outcome: str            # ok | rate_limit | thread_refused | not_allowed | too_long | permanent | token |
                            # blocked | unconfirmed | retry
    status: int = 0
    code: int | None = None
    subcode: int | None = None
    data: dict | None = None
    pause_s: int = 0        # from quota headers
    retry_after: float = 0  # with rate_limit: the exact wait the channel asked for, instead of the default pause
    stopped: bool = False   # refused because the person has stopped or blocked the bot
    date: float = 0         # when the other side answered, by its clock; 0: it did not say
    token_fp: str = field(default="", compare=False)     # the token it was asked with; "": the one in use

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would forward the Authorization header to the redirect target
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(context: ssl.SSLContext) -> urllib.request.OpenerDirector:
    """Only https and no proxy. `build_opener` would add the proxies of the environment, plain http, ftp and files."""
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), _NoRedirect(),
                    urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener


_OPENER = _opener(ssl.create_default_context())


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None, *,
                     opener: urllib.request.OpenerDirector = _OPENER) -> tuple[int, dict, bytes]:
    if not url.startswith("https://"):
        raise NotSent("not an https address")
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            return r.status, dict(r.headers), r.read(1 << 20)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(1 << 20)
    except urllib.error.URLError as e:
        reason = e.reason
        # a certificate is refused before the request is written
        if isinstance(reason, (ConnectionRefusedError, socket.gaierror, ssl.SSLCertVerificationError)):
            raise NotSent(type(reason).__name__) from None
        raise


def transport_trusting(root_pem: str) -> Transport:
    """For a messenger whose certificate authority is not in the usual lists. Nothing else trusts this root."""
    context = ssl.create_default_context()
    context.load_verify_locations(cadata=root_pem)
    return partial(urllib_transport, opener=_opener(context))


def check_token(token: str) -> str:
    if not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("access token has unexpected characters")
    return token


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16] if token else ""


class Channel:
    """Base of every channel. The defaults describe a messenger with direct messages and nothing else."""

    name = ""
    dm_window: float = DM_WINDOW    # seconds after the person's last action; window.NO_WINDOW when there is no limit
    has_comments = False            # comments under posts, private replies to them, polling for lost ones
    can_hide_comments = False       # hide_comment() works
    meta_codes = False              # Result.code is a Graph API code: some of them pause the account in any outcome
    has_profile = False             # conversation starters and the menu (messaging_profile.py)
    knows_followers = False         # follows_us() has an answer
    has_photos = False              # shows the photos of people who wrote and of the account (api_faces.py)
    allows_mailings = True          # False: the rules forbid broadcasts and sequences (mailings.py)
    mailings_need_consent = False   # True: a sequence, like a broadcast, is only for people who agreed to it
    # for the panel
    title = ""                      # the messenger as people call it
    entry_triggers: tuple[str, ...] = ()        # of api_channel.ENTRY_TRIGGERS
    chat_link: str | None = None    # opens the chat; {} is the username and the ref of a ref_link trigger follows
    ref_max = REF_MAX               # the longest ref that chat_link passes on
    profile_link: str | None = None             # the page of a person; the username follows
    digital_goods = "allowed"       # or "stars_only", "forbidden": the rules of the messenger, docs/payments.md
    post_link: str | None = None    # where posts are chosen by a link: {} is the account id, a post number follows
    needs_app_secret = True         # False: the credential file app_secret may be absent
    needs_secrets = True            # False: there is no messenger outside, so no credential file is needed at all
    site_chat: dict | None = None   # what the owner needs to put the chat on a site; only the channel web has it
    choices_max = 13                # quick replies under one message; the core splits a longer list of times into pages
    link_room: int | None = None    # where links become part of the text: UTF-16 units that surely fit in one message
    # cards as one message with all their buttons: (buttons it holds, UTF-16 units of its text). With more buttons the
    # links go into the text, and a flow whose links alone are longer than that is not published.
    card_links: tuple[int, int] | None = None
    max_body = 1 << 20              # bytes of one webhook; a larger one is refused before it is read
    accepted = b'{"ok":true}'       # the answer to a webhook we have stored
    start_every: float = 0          # seconds after which start() runs again; 0: once is enough
    DRY: dict = {}                  # the body of a successful answer, for dry_run

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        self.options = account.options
        self.public_url = account.public_url
        self._secrets = secrets
        self.transport = transport or self.network()
        self.store: Store | None = None
        self.note: Callable[[Result], None] = lambda result: None      # set by the engine
        # set by the engine for the time of one job:
        self.send_key = ""              # the same in every attempt of this job and in no other
        self.still_wanted: Callable[[], bool] = lambda: True    # ask before a second call for the same message
        self.called = False             # a request has left us, so a failure after it does not mean "not sent"
        self.use(secrets.access_token, account.ig_user_id)

    @classmethod
    def network(cls) -> Transport:
        """The transport for real requests."""
        return urllib_transport

    def bind(self, store: Store) -> None:
        """Called once by the engine: gives access to refs.py. Never use the store for anything else."""
        self.store = store

    def use(self, token: str, account_id: str) -> None:
        """Switch to another token and account while running. An empty token stops every call."""
        check_token(token)
        self._token = ""                # never pair the new account with the old token
        self.ig = account_id
        self.token_fp = fingerprint(token)
        self._token = token

    @property
    def signing_secrets(self) -> tuple[str, ...]:
        return tuple(secret for secret in self._secrets.signing_secrets if secret)

    @property
    def verify_token(self) -> str:
        return self._secrets.verify_token

    @property
    def ready(self) -> bool:
        """False: nothing is sent and the queue waits. A channel may add conditions of its own."""
        return bool(self._token and self.ig)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.ig})"

    # ---- webhook ----
    def verify(self, headers: Mapping[str, str], raw: bytes) -> bool:
        """Whether the request really comes from the messenger. The default is Meta's signature."""
        signature = headers.get("X-Hub-Signature-256")
        return any([verify_signature(secret, raw, signature) for secret in self.signing_secrets])

    def handshake(self, query: Mapping[str, str]) -> bytes | None:
        """The answer to a GET that checks the address, or None. The default is Meta's challenge."""
        challenge = query.get("hub.challenge", "")
        if (query.get("hub.mode") == "subscribe" and self.verify_token and challenge.isdigit() and len(challenge) < 64
                and hmac.compare_digest(query.get("hub.verify_token", "").encode(), self.verify_token.encode())):
            return challenge.encode()
        return None

    def confirm(self, raw: bytes) -> bytes | None:
        """The answer to a verified POST that only checks the address, or None for an event. It is not stored.

        ``b""``: the answer is not known, which the messenger is told as an error."""
        return None

    def stored(self, raw: bytes) -> bytes:
        """What is kept of a verified event: without a secret it carries. The same body must always give the same
        bytes, because an exact repeat is recognised by them."""
        return raw

    def parse(self, envelope: object, account_id: str) -> list[Event]:
        """Events of our own account in the order they happened. Unknown shapes are ignored, never guessed."""
        raise NotImplementedError

    def accept(self, c, event: Event) -> Event:
        """Called in the engine's transaction ``c`` once an event of a known person counts: it is new, and the person
        was not erased after it. The place to remember something about them, because parse() may see an event again.
        Returns the event, without what turned out to be a repetition. No network here."""
        return event

    def parse_product(self, envelope: object, account_id: str) -> list[dict]:
        """Story replies and mentions as product events; only Instagram has them."""
        return []

    def received(self, envelope: object) -> None:
        """After the events were handled, in the worker thread: for acknowledgements the messenger expects.

        Called once for a press, and not at all while the account is paused: an acknowledgement is never made up for.
        Here and in start() hand every Result to ``self.note``: a rate limit or a dead token concerns the whole account.
        """

    def start(self) -> bool:
        """At start, in the worker thread: register the webhook and so on. False: try again in a minute."""
        return True

    def close(self) -> None:
        """At shutdown, after the last call: write down what must not be lost."""

    # ---- http ----
    def request(self, method: str, url: str, *, params: dict | None = None, body: dict | None = None,
                headers: dict | None = None, data: tuple[str, bytes] | None = None,
                sends: bool | None = None, early: bool = False) -> Result:
        """One JSON call. ``sends``: repeating it could reach a person twice (default: every POST).

        ``data``: content type and body, for a messenger that does not take JSON.
        ``early``: the call that a channel needs to become ``ready``.
        """
        if not (self._token and self.ig if early else self.ready):
            return Result("retry")               # not connected: nothing was sent
        token_fp = self.token_fp
        sends = method == "POST" if sends is None else sends
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = dict(headers or {})
        if body is not None:
            data = "application/json", json.dumps(body, ensure_ascii=False).encode("utf-8")
        if data is not None:
            headers["Content-Type"] = data[0]
        self.called = True
        try:
            status, answer_headers, raw = self.transport(method, url, headers, data and data[1])
        except NotSent:
            return Result("retry")
        except (OSError, http.client.HTTPException):     # timeouts, URLError, TLS, an answer cut in the middle
            return Result("unconfirmed" if sends else "retry")
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            payload = {}
        result = self.classify(status, payload if isinstance(payload, dict) else {}, answer_headers, sends=sends)
        return replace(result, token_fp=token_fp)

    def classify(self, status: int, payload: dict, headers: dict, *, sends: bool) -> Result:
        """Turn an answer into a Result. After a send, anything unclear is ``unconfirmed``: it is never repeated."""
        raise NotImplementedError

    # ---- sends: one call to the messenger each ----
    # Buttons and quick replies arrive in Meta's shape:
    #   {"type": "web_url", "title", "url"} | {"type": "postback", "title", "payload"}
    #   {"content_type": "text", "title", "payload"}
    # Cards: {"title", "subtitle"?, "image_url"?, "buttons"?}
    def dm_text(self, contact: str, text: str) -> Result:
        raise NotImplementedError

    def dm_buttons(self, contact: str, text: str, buttons: list[dict]) -> Result:
        raise NotImplementedError

    def dm_image(self, contact: str, url: str) -> Result:
        raise NotImplementedError

    def dm_quick_replies(self, contact: str, text: str, replies: list[dict]) -> Result:
        raise NotImplementedError

    def dm_cards(self, contact: str, elements: list[dict]) -> Result:
        raise NotImplementedError

    def private_reply_button(self, comment_id: str, text: str, title: str, payload: str) -> Result:
        return Result("permanent")

    def comment_reply(self, comment_id: str, text: str) -> Result:
        return Result("permanent")

    def hide_comment(self, comment_id: str, hidden: bool) -> Result:
        """Hide a comment under a post or show it again. The core may repeat it: the second call changes nothing."""
        return Result("permanent")

    # ---- reads ----
    def token_health(self) -> Result:
        """Check whether the configured token can read its account."""
        raise NotImplementedError

    def follows_us(self, contact: str) -> tuple[bool | None, str | None, Result]:
        """(follows or None when unknown, username or None, the raw result)."""
        return None, None, Result("ok", 200)

    def caption(self, media_id: str) -> Result:
        """``data["caption"]``: the text of a post, to find the word it advertises."""
        return Result("ok", 200, data={})
