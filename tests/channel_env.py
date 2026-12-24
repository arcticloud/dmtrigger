"""A whole instance of one channel on a fake network: the real engine, queue and worker, no sockets.

    e = channel_env(tmp_path, "telegram", account_id="123456", token="123456:AA", options={...})
    e.net.answer = lambda method, url, body: (200, {"ok": True, "result": {}})     # optional; default: the class's DRY
    e.feed({...webhook body...}); e.drain()
    e.net.calls -> [(method, url, body dict or None), ...]
"""
from __future__ import annotations

import json
import random
from email import message_from_bytes
from types import SimpleNamespace

from conftest import Clock

from dmtrigger.channels import make_channel
from dmtrigger.config import Account, Limits, Secrets
from dmtrigger.flow import Engine
from dmtrigger.store import Store
from dmtrigger.worker import Worker


def _form(content_type, body):
    parts = message_from_bytes(f"Content-Type: {content_type}\r\n\r\n".encode() + body).get_payload()
    return {part.get_param("name", header="content-disposition"): part.get_payload(decode=True).decode("utf-8")
            for part in parts}


class FakeNet:
    """Transport double. ``script`` answers the next sends first: (status, body) or an exception to raise."""

    def __init__(self):
        self.calls, self.headers, self.script = [], [], []
        self.answer = None

    def __call__(self, method, url, headers, body):
        kind = headers.get("Content-Type", "")
        data = None if not body else _form(kind, body) if kind.startswith("multipart/") else json.loads(body)
        self.calls.append((method, url, data))
        self.headers.append(headers)
        if self.script and method == "POST":
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            status, payload = step
        else:
            status, payload = self.answer(method, url, data)
        return status, {}, json.dumps(payload).encode()


# where it is the only proof that a webhook is genuine, a short one is refused
VERIFY_TOKENS = dict.fromkeys(("telegram", "vk", "max"), "made-up-secret-of-the-webhook")


def channel_env(tmp_path, channel, *, account_id, token="token", app_secret="s3cret", verify_token=None,
                options=None, limits=None, **account):
    clock, net = Clock(), FakeNet()
    if verify_token is None:
        verify_token = VERIFY_TOKENS.get(channel, "vt")
    acc = Account(name="test", username="shop", ig_user_id=account_id, app_id="", state_dir=tmp_path,
                  runtime_dir=tmp_path, channel=channel, options=options or {},
                  limits=Limits(**{"sends_min_gap_s": 0, "reconcile_every_s": 0, **(limits or {})}), **account)
    sec = Secrets(access_token=token, app_secret=app_secret, verify_token=verify_token)
    client = make_channel(acc, sec, transport=net)
    whose = {"user_id": int(account_id)} if channel == "max" else {}       # GET /me: MAX asks before the first send
    net.answer = lambda method, url, body: (200, {**client.DRY, **(whose if url.endswith("/me") else {})})
    store = Store(tmp_path / f"{channel}.db", clock=clock)
    engine = Engine(acc, store, client, rng=random.Random(7), clock=clock)
    worker = Worker(engine, clock=clock, sleep=clock.advance)

    def drain(max_steps=200):
        for _ in range(max_steps):
            if not worker.tick():
                return

    return SimpleNamespace(
        acc=acc, clock=clock, net=net, channel=client, store=store, engine=engine, worker=worker, drain=drain,
        feed=lambda body: engine.ingest(json.dumps(body, ensure_ascii=False).encode("utf-8")))
