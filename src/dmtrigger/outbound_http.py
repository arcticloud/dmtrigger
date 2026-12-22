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
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")


class OutboundError(ValueError):
    """A safe error code; remote bodies and exception text are never returned."""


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
    def __init__(self, allowed_hosts: tuple[str, ...]):
        self.allowed_hosts = frozenset(check_host(host) for host in allowed_hosts)
        self._slot = threading.BoundedSemaphore(1)

    @classmethod
    def for_destination(cls, url: str) -> HTTPSClient:
        try:
            host = check_host(urlsplit(url).hostname)
        except ValueError:
            raise OutboundError("invalid_https_url") from None
        _target(url, frozenset({host}))
        return cls((host,))

    def request(self, url: str, method: str, body: object = None, *, read_json: bool = True) -> object:
        host, path = _target(url, self.allowed_hosts)
        if method not in ("GET", "POST") or (method == "GET" and body is not None):
            raise OutboundError("invalid_https_method")
        payload = None
        if body is not None:
            try:
                payload = json.dumps(body, ensure_ascii=True, allow_nan=False).encode("ascii")
            except (TypeError, ValueError, RecursionError):
                raise OutboundError("invalid_https_body") from None
            if len(payload) > MAX_BYTES:
                raise OutboundError("https_body_too_large")
        if not self._slot.acquire(blocking=False):
            raise OutboundError("https_busy")
        result: queue.Queue = queue.Queue(maxsize=1)
        deadline = time.monotonic() + TOTAL_SECONDS

        def run() -> None:
            connection = None
            try:
                connection = _PinnedConnection(host, deadline)
                headers = {"Accept": "application/json", "Connection": "close"}
                if payload is not None:
                    headers["Content-Type"] = "application/json"
                connection.request(method, path, body=payload, headers=headers)
                with connection.getresponse() as response:
                    if not 200 <= response.status < 300:
                        raise OutboundError("https_status_error")
                    raw = response.read(MAX_BYTES + 1) if read_json else b""
                    if len(raw) > MAX_BYTES:
                        raise OutboundError("https_response_too_large")
                    if time.monotonic() >= deadline:
                        raise OutboundError("https_timeout")
                    result.put((True, json.loads(raw) if raw else None))
            except OutboundError as exc:
                result.put((False, str(exc)))
            except (OSError, http.client.HTTPException, ValueError, RecursionError):
                result.put((False, "https_request_failed"))
            finally:
                if connection is not None:
                    if connection.watchdog is not None:
                        connection.watchdog.cancel()
                    connection.close()
                self._slot.release()

        try:
            threading.Thread(target=run, name="dmtrigger-https", daemon=True).start()
        except RuntimeError:
            self._slot.release()
            raise OutboundError("https_unavailable") from None
        try:
            ok, value = result.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            raise OutboundError("https_timeout") from None
        if not ok:
            raise OutboundError(value)
        return value
