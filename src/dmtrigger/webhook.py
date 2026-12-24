"""Webhook HTTP endpoint on loopback behind Caddy.

GET  -> Meta verification handshake, the login callback, the deletion status page, the link buttons of flows
        and the calendar with the bookings.
POST -> size cap, signature check on the raw bytes, persist, 200. Processing happens in the worker thread.
        Meta's deauthorize and data-deletion forms carry their own signature and have their own paths.
        Notifications of payment services: payments.py.
"""
from __future__ import annotations

import hmac
import logging
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from . import webchat
from .channels.base import Channel
from .connection import IDENTITY_PATH, Reply
from .events import verify_signature
from .http_limits import BoundedHTTPServer, headers_done, limit_headers
from .links import is_prefetch, is_robot

log = logging.getLogger("dmtrigger.webhook")
MAX_BODY = 1 << 20
MAX_FORM = 16 * 1024
MAX_CONCURRENT = 16          # well below the unit's TasksMax
READ_DEADLINE_S = 10
BODY_AT_ONCE_S = 0.25        # a webhook arrives in one piece; a body that takes longer needs one of the places below
BODY_READ_S = 3
MAX_BODIES = 8               # bodies that are still arriving
REJECTED_EVERY_S = 60        # unsigned requests: one line in the log in this time
# All limits together stay below BoundedHTTPServer.max_connections, so nobody takes the place of a webhook.
MAX_LINKS = 8                # people who open links
MAX_PAYMENT = 128 * 1024
MAX_PAYMENTS = 8             # anybody can post to that address
MAX_FEEDS = 4                # calendar apps, and anybody can pretend to be one
MAX_CHAT = webchat.MAX_WAITING + 12         # the chat on a site: those who wait, and room for the others
MAX_CHAT_BODIES = 4          # of them: messages that are still arriving
CHAT_READ_S = 1              # 16 KB arrive at once, also through a proxy


def make_server(host: str, port: int, *, app_secret: str | tuple[str, ...], verify_token: str,
                ingest: Callable[[bytes], bool], wake: Callable[[], None], connection=None,
                channel=None, links=None, payments=None, chat=None, feed=None) -> ThreadingHTTPServer:
    app_secrets = (app_secret,) if isinstance(app_secret, str) else tuple(app_secret)
    max_body = MAX_BODY if channel is None else channel.max_body
    slots = threading.BoundedSemaphore(MAX_CONCURRENT)
    link_slots = threading.BoundedSemaphore(MAX_LINKS)
    payment_slots = threading.BoundedSemaphore(MAX_PAYMENTS)
    body_slots = threading.BoundedSemaphore(MAX_BODIES)
    feed_slots = threading.BoundedSemaphore(MAX_FEEDS)
    chat_slots = threading.BoundedSemaphore(MAX_CHAT)
    chat_bodies = threading.BoundedSemaphore(MAX_CHAT_BODIES)

    rejected_lock = threading.Lock()
    rejected, rejected_told = 0, None

    def tell_rejected(size: int) -> None:
        """Anybody can send unsigned requests, so they are counted and do not get a line each."""
        nonlocal rejected, rejected_told
        now = time.monotonic()
        with rejected_lock:
            rejected += 1
            if rejected_told is not None and now - rejected_told < REJECTED_EVERY_S:
                return
            count, rejected, rejected_told = rejected, 0, now
        log.warning("webhook with bad signature rejected (%d since the last line, this one has %d bytes)", count, size)

    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def version_string(self) -> str:
            return "dmtrigger"

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
            self.close_connection = True
            self.request_version = "HTTP/1.0"       # an unreadable request counts as 0.9, which has no status line
            self._reply(int(code))          # the page of http.server would name the software and repeat the request

        def setup(self) -> None:
            super().setup()
            limit_headers(self, READ_DEADLINE_S)

        def _reply(self, code: int, body: bytes = b"", ctype: str = "text/plain",
                   headers: dict[str, str] | None = None) -> None:
            self.send_response(code)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)

        def _send(self, reply) -> None:
            headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
            if reply.location is not None:
                headers["Location"] = reply.location
            self._reply(reply.status, reply.body, reply.content_type, headers)

        def do_GET(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            try:
                url = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(url.query, max_num_fields=50).items()}
            except ValueError:
                return self._reply(400)
            if self._link(url.path) or self._chat(url.path, q):
                return None
            if feed is not None and url.path.endswith(".ics"):
                return self._calendar(url.path)
            if channel is not None:
                answer = channel.handshake(q)
                if answer is not None:
                    return self._reply(200, answer)
            elif q.get("hub.mode") == "subscribe" and hmac.compare_digest(
                    q.get("hub.verify_token", "").encode(), verify_token.encode()):
                challenge = q.get("hub.challenge", "")
                if challenge.isdigit() and len(challenge) < 64:
                    if connection is not None:
                        connection.webhook_verified()
                    return self._reply(200, challenge.encode())
            if url.path.rstrip("/").endswith("/health"):
                return self._reply(200, b"ok")
            if connection is not None:
                if not slots.acquire(blocking=False):
                    return self._reply(503)
                try:
                    reply = connection.public_get(url.path, q)
                finally:
                    slots.release()
                if reply is not None:
                    return self._send(reply)
            self._reply(403)

        def do_HEAD(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            try:
                path = urlsplit(self.path).path
            except ValueError:
                return self._reply(400)
            if self._link(path):
                return None
            if feed is not None and path.endswith(".ics"):
                return self._calendar(path)
            self._reply(501)

        def _calendar(self, path: str) -> None:
            if not feed_slots.acquire(blocking=False):
                return self._try_again()
            try:
                body = feed.answer(path)
            except sqlite3.Error as exc:
                log.warning("the calendar could not be read: %s", type(exc).__name__)
                return self._try_again()
            finally:
                feed_slots.release()
            self._send(Reply(200, body, "text/calendar; charset=utf-8") if body else Reply(404))

        def _try_again(self) -> None:
            self._reply(503, headers={"Retry-After": "1", "Cache-Control": "no-store"})

        def _link(self, path: str) -> bool:
            """Answer when the path is one of links.py. The person goes on first, then the click is written down."""
            token = links.token(path) if links is not None else None
            if token is None:
                return False
            if not link_slots.acquire(blocking=False):
                self._try_again()
                return True
            try:
                try:
                    address = links.address(token)
                except sqlite3.Error as exc:
                    log.warning("a link could not be looked up: %s", type(exc).__name__)
                    self._try_again()
                    return True
                if address is None:
                    self._send(Reply(404, b"" if self.command == "HEAD" else b"This link does not work any more."))
                    return True
                self._send(Reply(302, location=address))
                if (self.command == "GET" and not is_prefetch(self.headers)
                        and not is_robot(self.headers.get("User-Agent", ""))):
                    links.clicked(token)
            finally:
                link_slots.release()
            return True

        def _chat(self, path: str, query: dict[str, str]) -> bool:
            """Answer when the path belongs to the chat on a site."""
            name = chat.find(path) if chat is not None else None
            if name is None:
                return False
            if not chat_slots.acquire(blocking=False):
                self._try_again()
                return True
            try:
                body = b""
                if most := chat.body_limit(self.command, name, self.headers):
                    try:
                        n = int(self.headers.get("Content-Length") or 0)
                    except ValueError:
                        n = -1
                    if not 0 <= n <= most:
                        self._reply(413)
                        return True
                    with chat.body_place(self.headers, self.client_address[0]) as free:
                        if not free or not chat_bodies.acquire(blocking=False):
                            self._try_again()
                            return True
                        try:
                            body = self._read(n, CHAT_READ_S)
                        except (TimeoutError, OSError):
                            body = None
                        finally:
                            chat_bodies.release()
                    if body is None:
                        self.close_connection = True
                        self._reply(408)
                        return True
                answer = chat.handle(self.command, name, query, self.headers, body, self.client_address[0], self._gone)
                self._reply(answer.status, answer.body, answer.content_type, answer.headers)
            finally:
                chat_slots.release()
            return True

        def do_OPTIONS(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            if not self._chat(self.path.partition("?")[0], {}):
                self._reply(501)

        def do_POST(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            if self._chat(self.path.partition("?")[0], {}):
                return None
            try:
                provider = payments.provider(urlsplit(self.path).path) if payments is not None else None
            except ValueError:
                return self._reply(400)
            self._post() if provider is None else self._payment(provider)

        def _work(self, places: threading.BoundedSemaphore, work: Callable[..., None], *args) -> None:
            """Do the work in one of the places. The body is already here, so a slow sender never holds a place."""
            if not places.acquire(blocking=False):
                return self._reply(503)
            try:
                work(*args)
            finally:
                places.release()

        def _payment(self, provider: str) -> None:
            if not provider:
                return self._reply(404)
            raw = self._body(MAX_PAYMENT)
            if raw is not None:
                self._work(payment_slots, lambda: self._reply(payments.receive(provider, self.headers, raw)))

        def _gone(self) -> bool:
            """Whether the other side has closed the connection while the answer is not ready yet."""
            before = self.connection.gettimeout()
            self.connection.settimeout(0)
            try:
                return self.connection.recv(1, socket.MSG_PEEK) == b""
            except BlockingIOError:
                return False
            except OSError:
                return True
            finally:
                self.connection.settimeout(before)

        def _read(self, n: int, seconds: float = READ_DEADLINE_S, chunks: list[bytes] | None = None) -> bytes | None:
            """The body; None when it does not come. With ``chunks`` a second call goes on where the first one stopped."""
            deadline = time.monotonic() + seconds
            chunks = [] if chunks is None else chunks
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
            if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1:
                self._reply(400)
                return None
            if not lengths:
                self._reply(411)
                return None
            size = lengths[0].strip()
            if not (size.isascii() and size.isdigit()):
                self._reply(400)
                return None
            n = int(size) if len(size) < 20 else most + 1
            if n > most:
                self._reply(413)
                return None
            chunks: list[bytes] = []
            try:
                raw = self._read(n, BODY_AT_ONCE_S, chunks)
            except OSError:
                raw = None
            if raw is None:
                if not body_slots.acquire(blocking=False):
                    self.close_connection = True
                    self._try_again()
                    return None
                try:
                    raw = self._read(n, BODY_READ_S, chunks)
                except OSError:
                    raw = None
                finally:
                    body_slots.release()
            self.connection.settimeout(self.timeout)        # the answer does not share the time of the body
            if raw is None:
                self.close_connection = True
                self._reply(408)
            return raw

        def _post(self) -> None:
            form = None
            if connection is not None:
                try:
                    form = connection.public_post(urlsplit(self.path).path)
                except ValueError:
                    return self._reply(400)
            raw = self._body(MAX_FORM if form else max_body)
            if raw is not None:
                self._work(slots, self._received, form, raw)

        def _received(self, form, raw: bytes) -> None:
            if form:
                return self._send(form(raw))
            if connection is not None and self.path == IDENTITY_PATH:
                identity = connection.router_identity(raw)
                if identity is not None:        # anything else gets the answer of a path that does not exist
                    return self._send(identity)
            if channel is not None:
                genuine = channel.verify(self.headers, raw)
            else:
                signature = self.headers.get("X-Hub-Signature-256")
                genuine = any([verify_signature(secret, raw, signature) for secret in app_secrets])
            if not genuine:
                if connection is not None:
                    connection.webhook_bad_signature()
                tell_rejected(len(raw))
                return self._reply(401)
            confirmation = channel.confirm(raw) if channel is not None else None
            if confirmation is not None:
                return self._reply(200 if confirmation else 503, confirmation)
            try:
                ingest(raw if channel is None else channel.stored(raw))
            except Exception:
                log.exception("could not persist webhook")
                return self._reply(503)     # Meta retries
            wake()
            accepted = Channel.accepted if channel is None else channel.accepted
            self._reply(200, accepted, "application/json" if accepted.startswith(b"{") else "text/plain")

        def log_message(self, *args) -> None:  # no query strings or bodies in logs
            pass

    srv = BoundedHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv
