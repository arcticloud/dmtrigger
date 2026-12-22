"""Webhook HTTP endpoint on loopback behind Caddy.

GET  -> Meta verification handshake, the login callback and the deletion status page.
POST -> size cap, signature check on the raw bytes, persist, 200. Processing happens in the worker thread.
        Meta's deauthorize and data-deletion forms carry their own signature and have their own paths.
"""
from __future__ import annotations

import hmac
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from .events import verify_signature
from .http_limits import BoundedHTTPServer, headers_done, limit_headers

log = logging.getLogger("dmtrigger.webhook")
MAX_BODY = 1 << 20
MAX_FORM = 16 * 1024
MAX_CONCURRENT = 16          # well below the unit's TasksMax
READ_DEADLINE_S = 10


def make_server(host: str, port: int, *, app_secret: str | tuple[str, ...], verify_token: str,
                ingest: Callable[[bytes], bool], wake: Callable[[], None], connection=None) -> ThreadingHTTPServer:
    app_secrets = (app_secret,) if isinstance(app_secret, str) else tuple(app_secret)
    slots = threading.BoundedSemaphore(MAX_CONCURRENT)

    class Handler(BaseHTTPRequestHandler):
        server_version = "dmtrigger"
        sys_version = ""
        timeout = 15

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
            if body:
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
            if q.get("hub.mode") == "subscribe" and hmac.compare_digest(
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

        def do_POST(self) -> None:  # noqa: N802
            headers_done(self, self.timeout)
            if not slots.acquire(blocking=False):
                return self._reply(503)
            try:
                self._post()
            finally:
                slots.release()

        def _read(self, n: int) -> bytes | None:
            deadline = time.monotonic() + READ_DEADLINE_S
            chunks, got = [], 0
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

        def _post(self) -> None:
            form = None
            if connection is not None:
                try:
                    form = connection.public_post(urlsplit(self.path).path)
                except ValueError:
                    return self._reply(400)
            try:
                n = int(self.headers.get("Content-Length") or -1)
            except ValueError:
                n = -1
            if n < 0 or n > (MAX_FORM if form else MAX_BODY):
                return self._reply(413)
            try:
                raw = self._read(n)
            except (TimeoutError, OSError):
                raw = None
            if raw is None:
                self.close_connection = True
                return self._reply(408)
            if form:
                return self._send(form(raw))
            signature = self.headers.get("X-Hub-Signature-256")
            if not any([verify_signature(secret, raw, signature) for secret in app_secrets]):
                if connection is not None:
                    connection.webhook_bad_signature()
                log.warning("webhook with bad signature rejected (%d bytes)", n)
                return self._reply(401)
            try:
                ingest(raw)
            except Exception:
                log.exception("could not persist webhook")
                return self._reply(503)     # Meta retries
            wake()
            self._reply(200, b'{"ok":true}', "application/json")

        def log_message(self, *args) -> None:  # no query strings or bodies in logs
            pass

    srv = BoundedHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv
