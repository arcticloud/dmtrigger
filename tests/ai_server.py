"""A language model on a local socket: real HTTP, scripted answers, no model and no network."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dmtrigger.config import AI


def said(answer="We open at ten.", sure=True):
    """The strict JSON a model is asked for."""
    return json.dumps({"answer": answer, "sure": sure}, ensure_ascii=False)


class FakeModel:
    """`content` is the text the model writes, or a callable that gets the request body and returns it.
    With `raw` = (status, headers, body) the server answers exactly that. While `gate` is cleared, calls hang."""

    def __init__(self):
        self.calls, self.headers, self.content, self.raw = [], [], said(), None
        self.gate, self.asked = threading.Event(), threading.Semaphore(0)
        self.gate.set()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append((self.path, body))
                fake.headers.append(dict(self.headers))
                fake.asked.release()
                fake.gate.wait(10)
                status, headers, out = fake.raw or (200, {}, fake._wrap(body))
                try:
                    self.send_response(status)
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:
                    pass                                # the caller has given up

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def _wrap(self, body):
        content = self.content(body) if callable(self.content) else self.content
        message = {"role": "assistant", "content": content}
        ollama = "options" in body
        return json.dumps({"message": message} if ollama else {"choices": [{"message": message}]}).encode()

    def settings(self, provider="ollama", **more):
        path = "" if provider == "ollama" else "/v1"
        return AI(provider=provider, url=f"http://127.0.0.1:{self.server.server_address[1]}{path}", model="test",
                  **{"timeout_s": 5, **more})

    def close(self):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()
