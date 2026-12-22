"""Bounded HTTPS requests to administrator-approved public destinations."""
from __future__ import annotations

import http.client
import ipaddress
import json
import queue
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

MAX_BYTES = 65536
TOTAL_SECONDS = 8.0
SOCKET_SECONDS = 3.0
_HEADER = re.compile(r"X-[A-Za-z0-9-]{1,60}")
_HEADER_VALUE = re.compile(r"[\x21-\x7e]{1,500}")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")


class OutboundError(ValueError):
    """A safe error code; remote bodies and exception text are never returned.

    ``status`` and ``location`` describe an answer other than 2xx. ``location`` may hold a key: never log it.
    """

    def __init__(self, code: str, *, status: int | None = None, location: str = ""):
        super().__init__(code)
        self.status = status
        self.location = location


def check_host(value: object) -> str:
    if not isinstance(value, str) or len(value) > 253 or not _HOST.fullmatch(value.lower()):
        raise OutboundError("invalid_https_host")
    return value.lower()


def _target(url: str, allowed_hosts: frozenset[str]) -> tuple[str, str]:
    if not isinstance(url, str) or len(url) > 2048 or any(ord(ch) <= 32 or ord(ch) >= 127 for ch in url):
        raise OutboundError("invalid_https_url")
    if any(ch in url for ch in ("#", "\\")):
        raise OutboundError("invalid_https_url")
    try:
        parsed = urlsplit(url)
        host = check_host(parsed.hostname)
        if parsed.scheme != "https" or parsed.port not in (None, 443):
            raise OutboundError("invalid_https_url")
        if parsed.netloc.lower() not in (host, host + ":443"):
            raise OutboundError("invalid_https_url")
    except ValueError:
        raise OutboundError("invalid_https_url") from None
    if host not in allowed_hosts:
        raise OutboundError("https_host_not_allowed")
    return host, (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")


def _payload(body: object) -> bytes | None:
    if body is None:
        return None
    try:
        payload = body if isinstance(body, bytes) else json.dumps(
            body, ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError, RecursionError):
        raise OutboundError("invalid_https_body") from None
    if len(payload) > MAX_BYTES:
        raise OutboundError("https_body_too_large")
    return payload


def _extra(headers: dict[str, str]) -> dict[str, str]:
    for name, value in headers.items():
        if not _HEADER.fullmatch(name) or not _HEADER_VALUE.fullmatch(value):
            raise OutboundError("invalid_https_header")
    return headers


def _resolve(host: str) -> tuple[int, tuple]:
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not addresses:
        raise OutboundError("https_dns_failure")
    for family, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        # Disallow transition addresses and any address with a local scope.
        if (family not in (socket.AF_INET, socket.AF_INET6) or not ip.is_global
                or ip.is_multicast or ip.is_reserved or getattr(ip, "is_site_local", False)
                or getattr(ip, "scope_id", None)
                or getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
                or getattr(ip, "teredo", None)):
            raise OutboundError("https_address_not_public")
    family, _, _, _, address = addresses[0]
    return family, address


def _shutdown(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _PinnedConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, deadline: float):
        super().__init__(host, 443, timeout=SOCKET_SECONDS, context=ssl.create_default_context())
        self.deadline = deadline
        self.watchdog: threading.Timer | None = None

    def connect(self) -> None:
        family, address = _resolve(self.host)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise OutboundError("https_timeout")
        with socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP) as raw:
            raw.settimeout(min(SOCKET_SECONDS, remaining))
            raw.connect(address)
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise OutboundError("https_timeout")
            raw.settimeout(min(SOCKET_SECONDS, remaining))
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise OutboundError("https_timeout")
        self.watchdog = threading.Timer(remaining, _shutdown, args=(self.sock,))
        self.watchdog.daemon = True
        self.watchdog.start()


class HTTPSClient:
    """One request at a time; ``shared`` also bounds the requests of several clients together.

    A name server that does not answer keeps the thread of a request after the caller has given up. Until it ends the
    slot stays taken, and new requests are refused with ``https_busy``.
    """

    def __init__(self, allowed_hosts: tuple[str, ...], shared: threading.BoundedSemaphore | None = None):
        self.allowed_hosts = frozenset(check_host(host) for host in allowed_hosts)
        self._slot = threading.BoundedSemaphore(1)
        self._shared = shared

    def _take(self) -> bool:
        if not self._slot.acquire(blocking=False):
            return False
        if self._shared is not None and not self._shared.acquire(blocking=False):
            self._slot.release()
            return False
        return True

    def _release(self) -> None:
        if self._shared is not None:
            self._shared.release()
        self._slot.release()

    @classmethod
    def for_destination(cls, url: str, shared: threading.BoundedSemaphore | None = None) -> HTTPSClient:
        try:
            host = check_host(urlsplit(url).hostname)
        except ValueError:
            raise OutboundError("invalid_https_url") from None
        _target(url, frozenset({host}))
        return cls((host,), shared)

    def request(self, url: str, method: str, body: object = None, *, read_json: bool = True) -> object:
        """``body`` is encoded as JSON; bytes are JSON already and go out exactly as they are (a signature covers them).

        A function as ``body`` is called once the connection stands, right before the request is written: it returns
        the body and extra X- headers, or None to send nothing (``https_cancelled``).
        A redirect is an error like any other answer that is not 2xx.
        """
        host, path = _target(url, self.allowed_hosts)
        if method not in ("GET", "POST") or (method == "GET" and body is not None):
            raise OutboundError("invalid_https_method")
        payload = None if callable(body) else _payload(body)
        if not self._take():
            raise OutboundError("https_busy")
        result: queue.Queue = queue.Queue(maxsize=1)
        deadline = time.monotonic() + TOTAL_SECONDS

        def run() -> None:
            connection = None
            outcome = (False, OutboundError("https_request_failed"))
            try:
                connection = _PinnedConnection(host, deadline)
                sent = {"Accept": "application/json", "Connection": "close"}
                data = payload
                if callable(body):
                    connection.connect()
                    ready = body()
                    if ready is None:
                        raise OutboundError("https_cancelled")
                    data = _payload(ready[0])
                    sent.update(_extra(ready[1]))
                    if time.monotonic() >= deadline:        # the caller has already counted this as a failure
                        raise OutboundError("https_timeout")
                if data is not None:
                    sent["Content-Type"] = "application/json"
                connection.request(method, path, body=data, headers=sent)
                with connection.getresponse() as response:
                    if not 200 <= response.status < 300:
                        raise OutboundError("https_status_error", status=response.status,
                                            location=response.getheader("Location") or "")
                    raw = response.read(MAX_BYTES + 1) if read_json else b""
                    if len(raw) > MAX_BYTES:
                        raise OutboundError("https_response_too_large")
                    if time.monotonic() >= deadline:
                        raise OutboundError("https_timeout")
                    outcome = (True, json.loads(raw) if raw else None)
            except OutboundError as exc:
                outcome = (False, exc)
            except (OSError, http.client.HTTPException, ValueError, RecursionError):
                pass
            finally:
                if connection is not None:
                    if connection.watchdog is not None:
                        connection.watchdog.cancel()
                    connection.close()
                self._release()
                result.put(outcome)                 # last: the caller may start the next request at once

        try:
            threading.Thread(target=run, name="dmtrigger-https", daemon=True).start()
        except RuntimeError:
            self._release()
            raise OutboundError("https_unavailable") from None
        try:
            ok, value = result.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            raise OutboundError("https_timeout") from None
        if not ok:
            raise value
        return value
