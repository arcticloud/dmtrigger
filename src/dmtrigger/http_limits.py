"""Limits shared by the two HTTP listeners against slow and idle clients."""
from __future__ import annotations

import io
import logging
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer

log = logging.getLogger("dmtrigger.http")


class _DeadlineReader(io.RawIOBase):
    """Socket reader with one deadline for all reads; a socket timeout alone restarts with every byte."""

    def __init__(self, sock: socket.socket, deadline: float):
        super().__init__()
        self._sock = sock
        self.deadline: float | None = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if self.deadline is not None:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("request headers took too long")
            self._sock.settimeout(left)
        return self._sock.recv_into(buffer)


def limit_headers(handler, seconds: float) -> None:
    """Call at the end of ``setup()``: the request line and headers share one time budget."""
    handler.rfile.close()
    handler.rfile = io.BufferedReader(_DeadlineReader(handler.connection, time.monotonic() + seconds))


def headers_done(handler, timeout: float) -> None:
    """Call when headers are parsed: body reads and the response use their own timeouts."""
    handler.rfile.raw.deadline = None
    handler.connection.settimeout(timeout)


class BoundedHTTPServer(ThreadingHTTPServer):
    """One thread per connection, up to a cap; connections over the cap are closed at once."""

    max_connections = 32

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address) -> None:
        # type only: a traceback per broken connection would let strangers fill the log
        log.info("connection dropped: %s", type(sys.exception()).__name__)
