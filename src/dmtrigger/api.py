"""Control-plane HTTP transport foundation (stdlib only).

Provides the shared ThreadingHTTPServer plumbing for the REST API and the static
UI: bounded reads and connections, JSON envelopes, safe static/SPA serving,
exact-origin CORS and Bearer-scope authentication. Product routes and SSE are
mounted separately through ``routes``.
"""
from __future__ import annotations

import json
import math
import mimetypes
import os
import re
import socket
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from . import api_tokens, audit
from .api_tokens import identify
from .http_limits import headers_done, limit_headers
from .store import Store

MAX_BODY_BYTES = 1024 * 1024
BODY_READ_TIMEOUT = 10.0
READ_TIMEOUT = 10.0
HEADER_TIMEOUT = 3.0
MAX_CONNECTIONS = 64
MAX_WAITING = 16             # of them: connections that have not shown a whole request or a key yet
WAIT_AT_LEAST = 0.2          # a real request arrives at once, and a burst of them is not closed
DISCARD_TIMEOUT = 1.0
MAX_QUERY_FIELDS = 200
MAX_JSON_DEPTH = 128
WRITE_TIMEOUT = 10.0

_SCOPE_NAMES = frozenset(api_tokens.SCOPES)
# The only requests that are answered without a key of this account (api_accounts.py): three bring a signed ticket or
# notice, `key` brings the key of another account, `door` tells the sign-in form where the profile is.
NO_KEY = "none"
_NO_KEY_ROUTES = frozenset((("GET", "/api/v1/accounts/door"),
                            *(("POST", f"/api/v1/accounts/{what}") for what in ("enter", "closed", "face", "key"))))
_METHODS = frozenset(("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"))
_PARAM_SEGMENT = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_CONTENT_LENGTH = re.compile(r"^[0-9]+$")
_MAX_LENGTH_DIGITS = len(str(MAX_BODY_BYTES))
_JSON_CT = "application/json; charset=utf-8"
# The panel is a Vite build: own scripts, styles and fonts, style attributes, remote https previews.
_BROWSER_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
        "img-src 'self' data: https:; font-src 'self' data:; connect-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
}
# Vite puts a content hash into every bundled file name.
_HASHED_ASSET = re.compile(r".+-[A-Za-z0-9_-]{8}\.[a-z0-9]+")


class APIError(Exception):
    """Structured error an endpoint may raise; rendered as the JSON error envelope."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.details = list(details) if details is not None else []
        self.headers = dict(headers) if headers else None


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    scope: str
    handler: Callable[["Request"], "Response"]
    agent: bool = False         # a key of an AI agent may call it too (api_tokens.py)
    log: str = ""               # the name of the change in the journal (audit.py)


@dataclass
class Response:
    status: int
    body: bytes
    content_type: str = _JSON_CT
    headers: dict[str, str] | None = None


@dataclass
class StreamResponse:
    """A long-lived response streamed chunk by chunk without Content-Length."""

    status: int
    content_type: str
    chunks: Iterable[bytes]
    headers: dict[str, str] | None = None
    on_close: Callable[[], None] | None = None


class Headers(dict):
    """Case-insensitive request headers mapping (stored with lowercase keys).

    All values of repeated header lines are retained in ``get_all`` so handlers
    such as SSE can reject ambiguous cursor headers.
    """

    def __init__(self, items: Any = ()):
        if isinstance(items, Mapping):
            items = items.items()
        super().__init__()
        self._all: dict[str, list[str]] = {}
        for k, v in items:
            key = str(k).lower()
            value = str(v)
            dict.__setitem__(self, key, value)
            self._all.setdefault(key, []).append(value)

    def __setitem__(self, key: str, value: str) -> None:
        lower = key.lower()
        dict.__setitem__(self, lower, value)
        self._all[lower] = [str(value)]

    def __getitem__(self, key: str) -> str:
        return super().__getitem__(key.lower())

    def get(self, key: str, default: Any = None) -> Any:
        return super().get(key.lower(), default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and super().__contains__(key.lower())

    def get_all(self, key: str) -> list[str]:
        return list(self._all.get(key.lower(), ()))


@dataclass
class Request:
    store: Store
    wake: Callable[[], None]
    now: float
    params: dict[str, str]
    query: dict[str, str]
    headers: Mapping[str, str]
    body: bytes
    method: str = ""
    path: str = ""
    shutdown_event: threading.Event | None = None
    caller: dict[str, Any] | None = None        # the key that made the request (api_tokens.identify)
    gone: Callable[[], bool] = lambda: False    # whether the client has closed the connection

    def json(self) -> Any:
        if not self.body:
            raise APIError(400, "invalid_json", "Request body must be valid JSON")
        try:
            return _loads_strict_json(self.body)
        except APIError:
            raise
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise APIError(400, "invalid_json", "Request body must be valid JSON") from None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_nonfinite_constant(token: str) -> Any:
    raise ValueError("non-finite JSON number")


def _parse_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _json_too_deep(value: Any) -> bool:
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, (dict, list)):
            if depth > MAX_JSON_DEPTH:
                return True
            children = current.values() if isinstance(current, dict) else current
            stack.extend((child, depth + 1) for child in children)
    return False


def _loads_strict_json(body: bytes) -> Any:
    """Decode a JSON body rejecting duplicate object keys, non-finite numbers
    and excessive nesting depth."""
    text = body.decode("utf-8")
    value = json.loads(
        text,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_nonfinite_constant,
        parse_float=_parse_finite_float,
    )
    if _json_too_deep(value):
        raise ValueError("JSON nesting too deep")
    return value


def _encode_json(payload: Any) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def json_response(payload: Any, status: int = 200, headers: dict[str, str] | None = None) -> Response:
    """Raw JSON response (no envelope) for non-standard payloads when needed."""
    return Response(int(status), _encode_json(payload), _JSON_CT, headers)


def json_ok(data: Any, status: int = 200, headers: dict[str, str] | None = None,
            *, meta: dict[str, Any] | None = None) -> Response:
    """``meta`` describes a list as a whole and never repeats its items, for example {"total": 12}."""
    body = {"ok": True, "data": data}
    if meta is not None:
        body["meta"] = meta
    return Response(int(status), _encode_json(body), _JSON_CT, headers)


def json_error(
    status: int,
    code: str,
    message: str,
    details: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    return Response(
        int(status),
        _encode_json(
            {
                "ok": False,
                "error": {
                    "code": str(code),
                    "message": str(message),
                    "details": list(details) if details is not None else [],
                },
            }
        ),
        _JSON_CT,
        headers,
    )


# Short aliases used by endpoint modules.
ok = json_ok
error = json_error


def _compile_template(path: str) -> tuple[re.Pattern[str], tuple[str, ...], str, tuple[int, ...]]:
    if not isinstance(path, str) or not path.startswith("/") or "\\" in path:
        raise ValueError("route path must be an absolute URL path")
    segments = path.split("/")[1:]
    params: list[str] = []
    kinds: list[int] = []
    parts: list[str] = []
    shape_parts: list[str] = []
    for seg in segments:
        match = _PARAM_SEGMENT.fullmatch(seg)
        if match:
            name = match.group(1)
            if name in params:
                raise ValueError("duplicate route parameter")
            params.append(name)
            kinds.append(1)
            parts.append(f"/(?P<{name}>[^/]+)")
            shape_parts.append("/{}")
        elif "{" in seg or "}" in seg:
            raise ValueError("route parameters must occupy a whole segment")
        else:
            kinds.append(0)
            parts.append("/" + re.escape(seg))
            shape_parts.append("/" + seg)
    regex = re.compile("^" + "".join(parts) + "$")
    shape = "".join(shape_parts) or "/"
    return regex, tuple(params), shape, tuple(kinds)


@dataclass(frozen=True)
class _CompiledRoute:
    method: str
    path: str
    scope: str
    handler: Callable[[Request], Response]
    regex: re.Pattern[str]
    params: tuple[str, ...]
    shape: str
    kinds: tuple[int, ...]
    order: int
    agent: bool
    log: str


def _prepare_routes(routes: Any) -> tuple[_CompiledRoute, ...]:
    compiled: list[_CompiledRoute] = []
    for order, route in enumerate(routes):
        if not isinstance(route, Route):
            raise ValueError("routes must contain Route instances")
        method = route.method.upper() if isinstance(route.method, str) else ""
        if method not in _METHODS or method == "OPTIONS":
            raise ValueError(f"unsupported route method: {route.method!r}")
        if route.scope not in _SCOPE_NAMES and (route.scope != NO_KEY or (method, route.path) not in _NO_KEY_ROUTES):
            raise ValueError(f"unknown route scope: {route.scope!r}")
        if not callable(route.handler):
            raise ValueError("route handler must be callable")
        if type(route.agent) is not bool or not isinstance(route.log, str):
            raise ValueError("route agent must be a bool and log a string")
        if route.agent and route.scope == NO_KEY:
            raise ValueError("a route without a key cannot be opened to agents")
        if not isinstance(route.path, str) or not route.path.startswith("/"):
            raise ValueError("route path must be an absolute URL path")
        regex, params, shape, kinds = _compile_template(route.path)
        compiled.append(
            _CompiledRoute(
                method=method,
                path=route.path,
                scope=route.scope,
                handler=route.handler,
                regex=regex,
                params=params,
                shape=shape,
                kinds=kinds,
                order=order,
                agent=route.agent,
                log=route.log,
            )
        )
    # More static segments win, then static-before-dynamic from left to right.
    compiled.sort(key=lambda r: (len(r.params), r.kinds, r.order))
    return tuple(compiled)


class _HTTPProblem(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers


class _ControlServer(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        store: Store,
        wake: Callable[[], None],
        static_dir: Path | None,
        origins: tuple[str, ...],
        routes: tuple[_CompiledRoute, ...],
        clock: Callable[[], float],
        https: bool,
    ):
        super().__init__(address, handler)
        self.store = store
        self.wake = wake
        self.static_dir = static_dir
        self.origins = origins
        self.routes = routes
        self.clock = clock
        self.https = https                                  # browsers open the panel through HTTPS only
        self.shutdown_event = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._waiting: dict[socket.socket, float] = {}      # since when, the oldest first
        self._waiting_lock = threading.Lock()

    def hold(self, connection: socket.socket) -> bool:
        """Count a connection as waiting. Over the limit those that have waited longest are closed, not the new one,
        so silent connections cannot keep a real request out. True when any was closed."""
        now = time.monotonic()
        silent = []
        with self._waiting_lock:
            for other, since in self._waiting.items():
                if len(self._waiting) - len(silent) < MAX_WAITING or now - since < WAIT_AT_LEAST:
                    break
                silent.append(other)
            for other in silent:
                del self._waiting[other]
            self._waiting[connection] = now
        for other in silent:
            try:
                other.shutdown(socket.SHUT_RDWR)            # wakes up its thread, which closes it
                if os.name == "nt":
                    other.close()                           # there only this wakes it up
            except OSError:
                pass
        return bool(silent)

    def admit(self, connection: socket.socket) -> bool:
        """The connection does not wait any more; False when it was closed because of the limit."""
        with self._waiting_lock:
            return self._waiting.pop(connection, None) is not None

    def shutdown(self) -> None:
        self.shutdown_event.set()
        super().shutdown()

    def server_close(self) -> None:
        self.shutdown_event.set()
        super().server_close()

    def process_request(self, request: Any, client_address: Any) -> None:
        closed = self.hold(request)
        if not self._slots.acquire(timeout=0.25 if closed else 0):      # the threads of the closed ones need a moment
            self.admit(request)
            self._reject_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.admit(request)
            self._slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.admit(request)
            self._slots.release()

    @staticmethod
    def _reject_busy(request: Any) -> None:
        try:
            body = _encode_json(
                {
                    "ok": False,
                    "error": {
                        "code": "service_unavailable",
                        "message": "Server is busy",
                        "details": [],
                    },
                }
            )
            head = (
                "HTTP/1.1 503 Service Unavailable\r\n"
                "Content-Type: " + _JSON_CT + "\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Retry-After: 1\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            request.sendall(head + body)
        except OSError:
            pass
        finally:
            try:
                request.close()
            except OSError:
                pass

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Never print tracebacks or request data to logs.
        return


def _decode_path(raw_path: str) -> tuple[str, list[str]]:
    if not isinstance(raw_path, str) or not raw_path.startswith("/"):
        raise _HTTPProblem(400, "invalid_request", "Invalid request target")
    raw_segments = raw_path.split("/")[1:]
    decoded: list[str] = []
    last = len(raw_segments) - 1
    for idx, seg in enumerate(raw_segments):
        if seg == "":
            if idx == last:
                decoded.append("")
                continue
            raise _HTTPProblem(400, "invalid_path", "Invalid path")
        try:
            value = unquote(seg, encoding="utf-8", errors="strict")
        except (UnicodeDecodeError, ValueError):
            raise _HTTPProblem(400, "invalid_path", "Invalid path") from None
        if (
            not value
            or "/" in value
            or "\\" in value
            or "\x00" in value
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            or value in (".", "..")
        ):
            raise _HTTPProblem(400, "invalid_path", "Invalid path")
        decoded.append(value)
    if len(raw_segments) == 1 and raw_segments[0] == "":
        return "/", []
    path = "/" + "/".join(decoded)
    parts = [part for part in decoded if part]
    return path, parts


def _parse_query(raw_query: str) -> dict[str, str]:
    if not raw_query:
        return {}
    try:
        parsed = parse_qs(
            raw_query, keep_blank_values=True, max_num_fields=MAX_QUERY_FIELDS
        )
    except ValueError:
        raise _HTTPProblem(400, "invalid_query", "Invalid query string") from None
    return {key: values[0] for key, values in parsed.items() if values}


def _origin_allowed(handler: BaseHTTPRequestHandler, origin: str | None) -> str | None:
    """Only exact configured origins may receive CORS headers.

    Same-origin browser requests need no CORS headers, and inbound Host or
    X-Forwarded-Proto values never expand access.
    """
    if not isinstance(origin, str) or not origin:
        return None
    if origin in handler.server.origins:
        return origin
    return None


def _guess_content_type(path: Path) -> str:
    known = {
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".map": "application/json; charset=utf-8",
        ".svg": "image/svg+xml; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".ico": "image/x-icon",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".wasm": "application/wasm",
    }
    suffix = path.suffix.lower()
    if suffix in known:
        return known[suffix]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _valid_header_name(name: object) -> bool:
    return isinstance(name, str) and bool(_HEADER_NAME.fullmatch(name))


def _valid_header_value(value: object) -> bool:
    return isinstance(value, str) and not any(ch in value for ch in ("\r", "\n", "\x00"))


def _safe_header(name: Any, value: Any) -> bool:
    return _valid_header_name(name) and _valid_header_value(value)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = READ_TIMEOUT

    def version_string(self) -> str:
        return "dmtrigger"

    # ---- silence request logging (no query, auth header or body in logs) ----
    def log_message(self, format: str, *args: Any) -> None:
        return

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        return

    def log_error(self, format: str, *args: Any) -> None:
        return

    def setup(self) -> None:
        super().setup()
        try:
            self.connection.settimeout(READ_TIMEOUT)
        except OSError:
            pass
        limit_headers(self, min(HEADER_TIMEOUT, READ_TIMEOUT))

    def do_GET(self) -> None:
        self._dispatch()

    def do_HEAD(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_PATCH(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def do_OPTIONS(self) -> None:
        self._dispatch()

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # Unreadable requests and unknown methods: no text, because it would repeat what was sent.
        self.request_version = "HTTP/1.1"           # an unreadable request counts as 0.9, which has no status line
        self._write(int(code), b"", "text/plain", {}, head=False)

    def _send_browser_headers(self) -> None:
        for name, value in _BROWSER_HEADERS.items():
            self.send_header(name, value)
        if self.server.https:
            self.send_header("Strict-Transport-Security", "max-age=31536000")

    # ---- request entry point ----
    def _dispatch(self) -> None:
        self.close_connection = True
        self._cors_origin = None
        self._has_origin = False
        self._unread = 0
        if not self.server.admit(self.connection):
            return
        try:
            headers_done(self, READ_TIMEOUT)
            self._process_request()
        except _HTTPProblem as exc:
            self._send_error_response(
                exc.status, exc.code, exc.message, headers=exc.headers,
                cors_origin=getattr(self, "_cors_origin", None),
                has_origin=getattr(self, "_has_origin", False),
            )
        except (BrokenPipeError, ConnectionResetError, socket.timeout, TimeoutError):
            return
        except Exception:
            try:
                self._send_error_response(
                    500, "internal_error", "Internal server error",
                    cors_origin=getattr(self, "_cors_origin", None),
                    has_origin=getattr(self, "_has_origin", False),
                )
            except Exception:
                pass
        finally:
            if self._unread:
                self._discard_body()

    def _discard_body(self) -> None:
        """Take in the body of a refused request for a moment: closing on unread bytes would reset the connection, and
        the client would never see the answer."""
        self.server.hold(self.connection)
        deadline = time.monotonic() + DISCARD_TIMEOUT
        try:
            self.connection.shutdown(socket.SHUT_WR)
            while self._unread > 0 and (left := deadline - time.monotonic()) > 0:
                self.connection.settimeout(left)
                chunk = self.rfile.read1(min(65536, self._unread))
                if not chunk:
                    return
                self._unread -= len(chunk)
        except OSError:
            pass

    def _process_request(self) -> None:
        origin = self.headers.get("Origin") if self.headers is not None else None
        has_origin = origin is not None
        cors_origin = _origin_allowed(self, origin)
        self._has_origin = has_origin
        self._cors_origin = cors_origin
        target = self.path or ""
        try:
            split = urlsplit(target)
        except ValueError:
            raise _HTTPProblem(400, "invalid_request", "Invalid request target") from None
        if split.scheme or split.netloc or not split.path.startswith("/"):
            raise _HTTPProblem(400, "invalid_request", "Invalid request target")
        path, static_parts = _decode_path(split.path)
        query = _parse_query(split.query)

        method = (self.command or "").upper()
        if method == "OPTIONS":
            self._handle_options(cors_origin, has_origin)
            return
        if path == "/health":
            if method in ("GET", "HEAD"):
                resp = json_response({"ok": True, **({"demo": True} if getattr(self.server, "demo", False) else {})})
                self._send_response(
                    resp.status, resp.body, resp.content_type, resp.headers,
                    head=(method == "HEAD"), cors_origin=cors_origin, has_origin=has_origin,
                )
            else:
                self._send_error_response(
                    405, "method_not_allowed", "Method not allowed",
                    headers={"Allow": "GET, HEAD"},
                    cors_origin=cors_origin, has_origin=has_origin,
                )
            return
        has_route = any(route.regex.fullmatch(path) for route in self.server.routes)
        if path == "/api" or path.startswith("/api/") or has_route:
            self._handle_api(path, query, method, cors_origin, has_origin)
            return
        self._handle_static(path, static_parts, method, cors_origin, has_origin)

    # ---- OPTIONS / CORS ----
    def _handle_options(self, cors_origin: str | None, has_origin: bool) -> None:
        if has_origin and cors_origin is None:
            self._send_error_response(403, "forbidden", "Origin not allowed")
            return
        headers: dict[str, str] = {
            "Allow": "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS",
            "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
            "Access-Control-Max-Age": "600",
        }
        requested = self.headers.get("Access-Control-Request-Headers")
        if isinstance(requested, str) and requested and len(requested) <= 512 and re.fullmatch(
            r"[A-Za-z0-9\-_, ]+", requested
        ):
            headers["Access-Control-Allow-Headers"] = requested
        else:
            headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, Idempotency-Key, If-Match, Last-Event-ID"
            )
        vary = "Origin"
        req_method = self.headers.get("Access-Control-Request-Method")
        if req_method:
            vary += ", Access-Control-Request-Method"
        if requested:
            vary += ", Access-Control-Request-Headers"
        headers["Vary"] = vary
        if cors_origin:
            headers["Access-Control-Allow-Origin"] = cors_origin
        self._write(204, b"", "", headers, head=False)

    # ---- body parsing / bounded reads ----
    def handle_expect_100(self) -> bool:
        # Validate framing before inviting the client to upload a body.
        try:
            self._parse_content_length()
        except _HTTPProblem as exc:
            origin = self.headers.get("Origin") if self.headers is not None else None
            self._send_error_response(
                exc.status, exc.code, exc.message, headers=exc.headers,
                cors_origin=_origin_allowed(self, origin),
                has_origin=origin is not None,
            )
            return False
        try:
            self.send_response_only(100)
            self.end_headers()
            self.wfile.flush()
        except OSError:
            self.close_connection = True
            return False
        return True

    def _parse_content_length(self) -> int | None:
        transfer_values = self.headers.get_all("Transfer-Encoding")
        if transfer_values:
            raise _HTTPProblem(400, "invalid_request", "Transfer-Encoding is not supported")
        lengths = self.headers.get_all("Content-Length")
        if not lengths:
            return None
        if len(lengths) != 1:
            raise _HTTPProblem(400, "invalid_request", "Ambiguous Content-Length")
        raw = lengths[0].strip() if isinstance(lengths[0], str) else ""
        if not _CONTENT_LENGTH.fullmatch(raw):
            raise _HTTPProblem(400, "invalid_request", "Invalid Content-Length")
        # Bound digit-string parsing before int(): overly long values are
        # simply oversized rather than an unbounded conversion.
        digits = raw.lstrip("0") or "0"
        if len(digits) > _MAX_LENGTH_DIGITS:
            raise _HTTPProblem(413, "payload_too_large", "Request body too large")
        length = int(digits)
        if length > MAX_BODY_BYTES:
            raise _HTTPProblem(413, "payload_too_large", "Request body too large")
        return length

    def _read_body(self) -> bytes:
        length = self._parse_content_length()
        self._unread = 0
        if length is None or length == 0:
            return b""
        deadline = time.monotonic() + BODY_READ_TIMEOUT
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            left = deadline - time.monotonic()
            if left <= 0:
                raise _HTTPProblem(408, "request_timeout", "Request body read timed out")
            try:
                self.connection.settimeout(max(0.001, min(left, READ_TIMEOUT)))
                chunk = self.rfile.read1(min(65536, remaining))
            except (socket.timeout, TimeoutError):
                raise _HTTPProblem(408, "request_timeout", "Request body read timed out") from None
            except OSError:
                raise _HTTPProblem(400, "invalid_request", "Could not read request body") from None
            if not chunk:
                raise _HTTPProblem(400, "invalid_request", "Incomplete request body")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    # ---- API dispatch ----
    def _handle_api(
        self,
        path: str,
        query: dict[str, str],
        method: str,
        cors_origin: str | None,
        has_origin: bool,
    ) -> None:
        # Validate body framing before auth so malformed or oversized requests are
        # rejected consistently. The body itself is read only after the key is checked.
        self._unread = self._parse_content_length() or 0
        matches: list[tuple[re.Match[str], _CompiledRoute]] = []
        for compiled in self.server.routes:
            match = compiled.regex.fullmatch(path)
            if match:
                matches.append((match, compiled))
        if not matches:
            self._send_error_response(
                404, "not_found", "Not found",
                cors_origin=cors_origin, has_origin=has_origin,
            )
            return
        # Routes are sorted by path specificity. The most specific matching
        # shape wins before method selection, so a reserved static path with a
        # different method returns 405 instead of falling through to a dynamic
        # parameter route. Parallel methods on the same shape stay available.
        shape = matches[0][1].shape
        same_shape = [(m, r) for m, r in matches if r.shape == shape]
        chosen: tuple[re.Match[str], _CompiledRoute] | None = None
        for match, compiled in same_shape:
            if compiled.method == method:
                chosen = (match, compiled)
                break
        if chosen is None:
            allowed = sorted({compiled.method for _, compiled in same_shape})
            self._send_error_response(
                405, "method_not_allowed", "Method not allowed",
                headers={"Allow": ", ".join(allowed)},
                cors_origin=cors_origin, has_origin=has_origin,
            )
            return

        match, route = chosen
        authorization = self.headers.get("Authorization")
        now = float(self.server.clock())
        caller = None if route.scope == NO_KEY else identify(self.server.store, authorization, route.scope, now=now,
                                                             agent=route.agent)
        if caller is None and route.scope != NO_KEY:
            if self._token_is_live(authorization, now):
                self._send_error_response(
                    403, "forbidden", "Insufficient scope",
                    cors_origin=cors_origin, has_origin=has_origin,
                )
            else:
                self._send_error_response(
                    401, "unauthorized", "Authentication required",
                    headers={"WWW-Authenticate": "Bearer"},
                    cors_origin=cors_origin, has_origin=has_origin,
                )
            return

        if caller is None:                          # anybody may send this body, so it waits like a silent connection
            self.server.hold(self.connection)
            body = self._read_body()
            if not self.server.admit(self.connection):
                return
        else:
            body = self._read_body()
            if body and not self._token_is_live(authorization, float(self.server.clock())):       # ended meanwhile
                raise _HTTPProblem(401, "unauthorized", "Authentication required", {"WWW-Authenticate": "Bearer"})
        now = float(self.server.clock())

        request = Request(
            store=self.server.store,
            wake=self.server.wake,
            now=now,
            params=dict(match.groupdict()),
            query=dict(query),
            headers=Headers(self.headers.items()),
            body=body,
            method=method,
            path=path,
            shutdown_event=self.server.shutdown_event,
            caller=caller,
            gone=self._gone,
        )
        try:
            response = route.handler(request)
        except APIError as exc:
            response = json_error(exc.status, exc.code, exc.message, exc.details, exc.headers)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            response = json_error(400, "invalid_json", "Request body must be valid JSON")
        except Exception:
            response = json_error(500, "internal_error", "Internal server error")
        if isinstance(response, StreamResponse):
            self._send_stream(response, cors_origin=cors_origin, has_origin=has_origin)
            return
        if not isinstance(response, Response) or not isinstance(response.body, (bytes, bytearray)):
            response = json_error(500, "internal_error", "Internal server error")
        if route.log and caller is not None and 200 <= response.status < 300:
            audit.note(self.server.store, caller, route.log,
                       lambda: audit.subject(route.log, request.params, response.body), now)
        self._send_response(
            response.status,
            bytes(response.body),
            response.content_type,
            response.headers,
            head=(method == "HEAD"),
            cors_origin=cors_origin,
            has_origin=has_origin,
        )

    def _gone(self) -> bool:
        before = self.connection.gettimeout()
        try:
            self.connection.settimeout(0)
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except BlockingIOError:
            return False
        except OSError:
            return True
        finally:
            try:
                self.connection.settimeout(before)
            except OSError:
                pass

    def _token_is_live(self, authorization: Any, now: float) -> bool:
        """Distinguish a valid token lacking scope (403) without mutating last_used."""
        token = api_tokens._parse_bearer(authorization)
        if token is None:
            return False
        digest = api_tokens._token_hash(token)
        row = self.server.store.q1(
            "SELECT scopes, revoked_at, expires_at FROM api_tokens WHERE token_hash=?", (digest,)
        )
        if not api_tokens.is_live(row, now):
            return False
        return bool(api_tokens._load_scopes(row["scopes"]))

    # ---- static files and SPA fallback ----
    def _handle_static(
        self,
        path: str,
        parts: list[str],
        method: str,
        cors_origin: str | None,
        has_origin: bool,
    ) -> None:
        if method not in ("GET", "HEAD"):
            self._send_response(
                405, b"", "text/plain", {"Allow": "GET, HEAD"},
                cors_origin=cors_origin, has_origin=has_origin,
            )
            return
        root: Path | None = self.server.static_dir
        if root is None:
            self._send_error_response(
                404, "not_found", "Not found",
                cors_origin=cors_origin, has_origin=has_origin,
            )
            return
        found = self._contained_file(root, parts)
        if found is None:
            # SPA fallback only for extensionless UI paths; missing assets stay 404.
            if not parts or "." not in parts[-1]:
                found = self._contained_file(root, ["index.html"])
            if found is None:
                self._send_error_response(
                    404, "not_found", "Not found",
                    cors_origin=cors_origin, has_origin=has_origin,
                )
                return
        try:
            data = found.read_bytes()
        except OSError:
            self._send_error_response(
                404, "not_found", "Not found",
                cors_origin=cors_origin, has_origin=has_origin,
            )
            return
        hashed = found.parent == root / "assets" and _HASHED_ASSET.fullmatch(found.name)
        cache = "public, max-age=31536000, immutable" if hashed else "no-cache"
        self._send_response(
            200, data, _guess_content_type(found), {"Cache-Control": cache},
            head=(method == "HEAD"),
            cors_origin=cors_origin, has_origin=has_origin,
        )

    @staticmethod
    def _contained_file(root: Path, parts: list[str]) -> Path | None:
        if any(":" in part for part in parts):
            return None
        try:
            candidate = root.joinpath(*parts) if parts else root / "index.html"
            resolved = candidate.resolve(strict=False)
        except (OSError, ValueError):
            return None
        if resolved != root and not resolved.is_relative_to(root):
            return None
        try:
            st = resolved.stat()
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return resolved

    # ---- response writing ----
    def _send_error_response(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
        cors_origin: str | None = None,
        has_origin: bool = False,
    ) -> None:
        try:
            response = json_error(status, code, message, details, headers)
        except Exception:
            return
        self._send_response(
            response.status,
            response.body,
            response.content_type,
            response.headers,
            head=(getattr(self, "command", None) == "HEAD"),
            cors_origin=cors_origin,
            has_origin=has_origin,
        )

    def _send_response(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: dict[str, str] | None = None,
        *,
        head: bool = False,
        cors_origin: str | None = None,
        has_origin: bool = False,
    ) -> None:
        out: dict[str, str] = {}
        handler_vary: list[str] = []
        if headers:
            for name, value in headers.items():
                if not _safe_header(name, value):
                    continue
                lower = name.lower()
                if lower in (
                    "content-length",
                    "transfer-encoding",
                    "connection",
                    "content-type",
                    "access-control-allow-origin",
                ):
                    continue
                if lower == "vary":
                    handler_vary.extend(part.strip() for part in value.split(",") if part.strip())
                    continue
                out[name] = value
        vary: list[str] = []
        if has_origin:
            vary.append("Origin")
        for token in handler_vary:
            if token not in vary:
                vary.append(token)
        if vary:
            out["Vary"] = ", ".join(vary)
        if cors_origin:
            out["Access-Control-Allow-Origin"] = cors_origin
        if status < 400 and not any(name.lower() == "cache-control" for name in out):
            out["Cache-Control"] = "no-store"      # account data must not stay in browser or proxy caches
        ct = content_type if isinstance(content_type, str) and _valid_header_value(content_type) else ""
        self._write(int(status), bytes(body), ct, out, head=head)

    def _send_stream(
        self,
        response: StreamResponse,
        *,
        cors_origin: str | None = None,
        has_origin: bool = False,
    ) -> None:
        """Write a streaming response with flushing, a finite write timeout and
        guaranteed cleanup. Never used for JSON error envelopes."""
        self.close_connection = True
        iterator: Any = None
        try:
            out: dict[str, str] = {}
            handler_vary: list[str] = []
            if response.headers:
                for name, value in response.headers.items():
                    if not _safe_header(name, value):
                        continue
                    lower = name.lower()
                    if lower in (
                        "content-length",
                        "transfer-encoding",
                        "connection",
                        "content-type",
                        "access-control-allow-origin",
                    ):
                        continue
                    if lower == "vary":
                        handler_vary.extend(
                            part.strip() for part in value.split(",") if part.strip()
                        )
                        continue
                    out[name] = value
            vary: list[str] = []
            if has_origin:
                vary.append("Origin")
            for token in handler_vary:
                if token not in vary:
                    vary.append(token)
            if vary:
                out["Vary"] = ", ".join(vary)
            if cors_origin:
                out["Access-Control-Allow-Origin"] = cors_origin
            ct = (
                response.content_type
                if isinstance(response.content_type, str) and _valid_header_value(response.content_type)
                else ""
            )
            try:
                self.connection.settimeout(WRITE_TIMEOUT)
            except OSError:
                pass
            self.send_response(int(response.status))
            if ct:
                self.send_header("Content-Type", ct)
            for name, value in out.items():
                if _safe_header(name, value):
                    self.send_header(name, value)
            self._send_browser_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
            iterator = iter(response.chunks)
            for chunk in iterator:
                if not isinstance(chunk, (bytes, bytearray)) or not chunk:
                    continue
                self.connection.settimeout(WRITE_TIMEOUT)
                self.wfile.write(bytes(chunk))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, socket.timeout, TimeoutError, OSError, ValueError):
            pass
        except Exception:
            pass
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            on_close = response.on_close
            if callable(on_close):
                try:
                    on_close()
                except Exception:
                    pass

    def _write(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: dict[str, str],
        *,
        head: bool,
    ) -> None:
        self.close_connection = True
        try:
            self.connection.settimeout(WRITE_TIMEOUT)      # a slow body leaves only its remaining read time
            self.send_response(status)
            if content_type:
                self.send_header("Content-Type", content_type)
            for name, value in headers.items():
                if _safe_header(name, value):
                    self.send_header(name, value)
            if status not in (204, 304):
                self.send_header("Content-Length", str(len(body)))
            self._send_browser_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            if not head and status not in (204, 304) and body:
                self.wfile.write(body)
            try:
                self.wfile.flush()
            except OSError:
                pass
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def make_server(
    host: str,
    port: int,
    *,
    store: Store,
    wake: Callable[[], None],
    static_dir: Path | str | None = None,
    origins: tuple[str, ...] = (),
    clock: Callable[[], float] = time.time,
    routes: tuple[Route, ...] | list[Route] = (),
    panel_url: str = "",
) -> ThreadingHTTPServer:
    root: Path | None = None
    if static_dir is not None:
        root = Path(static_dir).resolve(strict=False)
    configured_origins: list[str] = []
    if isinstance(origins, str):
        origins = (origins,)
    for origin in origins or ():
        if isinstance(origin, str) and origin and origin != "*":
            configured_origins.append(origin)
    compiled = _prepare_routes(routes or ())
    return _ControlServer(
        (host, int(port)),
        _Handler,
        store=store,
        wake=wake,
        static_dir=root,
        origins=tuple(configured_origins),
        routes=compiled,
        clock=clock,
        https=panel_url.lower().startswith("https://"),
    )
