import json
import random

import pytest

from dmtrigger.config import Account, Limits, Secrets
from dmtrigger.flow import Engine
from dmtrigger.meta import Graph
from dmtrigger.store import Store
from dmtrigger.worker import Worker

IG = "17841470000000795"
USER = "1600000000006367"


def make_spec(key="gaid", word="гайд", tag="A"):
    return {
        "key": key,
        "aliases": [word, word + "ы"],
        "greetings": [f"Привет, {{name}}! Вариант {tag}{i}: пришлю {word} по кнопке. "
                      f"Это для подписчиков, если ты уже с нами, жми кнопку ниже" for i in range(20)],
        "greeting_button": "Проверить подписку",
        "not_subscribed": f"Пока не вижу подписки {tag}. Подпишись и нажми ещё раз",
        "recheck_button": "Проверить ещё раз",
        "material": f"Держи {word} {tag}, всё по ссылке",
        "material_buttons": [{"title": "Забрать", "url": "https://example.com/" + key}],
        "comment_replies": [f"Отправил в директ {tag}{i}. Не пришло, напиши мне туда «{word}»" for i in range(12)],
    }


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class FakeMeta:
    """Transport double: records calls, answers from a script."""

    def __init__(self):
        self.calls = []
        self.follow = True
        self.next_send = []          # list of (status, payload) to return for the next POSTs

    def __call__(self, method, url, headers, body):
        assert headers["Authorization"].startswith("Bearer ")
        assert "access_token" not in url
        data = json.loads(body) if body else None
        self.calls.append((method, url, data))
        if method == "GET":
            return 200, {}, json.dumps({"username": "vera.paints", "is_user_follow_business": self.follow}).encode()
        if self.next_send:
            status, payload = self.next_send.pop(0)
            return status, {}, json.dumps(payload).encode()
        return 200, {}, json.dumps({"recipient_id": USER, "message_id": "m1"}).encode()

    def posts(self):
        return [(u, d) for m, u, d in self.calls if m == "POST"]


@pytest.fixture
def env(tmp_path, request):
    clock = Clock()
    acc = Account(name="test", username="studio.ai", ig_user_id=IG, app_id="4000000000009629",
                  state_dir=tmp_path, runtime_dir=tmp_path, limits=Limits(sends_min_gap_s=0, reconcile_every_s=0,
                                                    follow_gate=getattr(request, 'param', True)))
    sec = Secrets(access_token="EAAtoken", app_secret="s3cret", verify_token="vt")
    meta = FakeMeta()
    store = Store(tmp_path / "t.db")
    engine = Engine(acc, store, Graph(acc, sec, transport=meta), rng=random.Random(7), clock=clock)
    worker = Worker(engine, clock=clock, sleep=lambda s: clock.advance(s))

    class Env:
        pass

    e = Env()
    e.clock, e.acc, e.meta, e.store, e.engine, e.worker = clock, acc, meta, store, engine, worker

    def drain(max_steps=100):
        for _ in range(max_steps):
            if not worker.tick():
                break

    def run_for(seconds, step=1.0):
        end = clock.t + seconds
        while clock.t < end:
            drain()
            clock.advance(step)
        drain()

    e.drain, e.run_for = drain, run_for
    yield e
    store.close()


def comment_env(text, cid="c1", user=USER, media="m100", at=None, username="vera.paints"):
    return {"object": "instagram", "entry": [{"id": IG, "time": at or 1_800_000_000, "changes": [
        {"field": "comments", "value": {"from": {"id": user, "username": username},
                                        "media": {"id": media, "media_product_type": "REELS"},
                                        "id": cid, "text": text}}]}]}


def postback_env(payload, user=USER, mid="pb1", ts=1_800_000_000_000):
    return {"object": "instagram", "entry": [{"id": IG, "time": ts, "messaging": [
        {"sender": {"id": user}, "recipient": {"id": IG}, "timestamp": ts,
         "postback": {"mid": mid, "title": "x", "payload": payload}}]}]}


def dm_env(text, user=USER, mid="dm1", ts=1_800_000_000_000, echo=False):
    sender, recipient = (IG, user) if echo else (user, IG)
    msg = {"mid": mid, "text": text}
    if echo:
        msg["is_echo"] = True
    return {"object": "instagram", "entry": [{"id": IG, "time": ts, "messaging": [
        {"sender": {"id": sender}, "recipient": {"id": recipient}, "timestamp": ts, "message": msg}]}]}


def feed(e, envelope):
    e.engine.ingest(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))


def quick_reply_env(payload, title="Yes", user=USER, mid="qr1", ts=1_800_000_000_000):
    envelope = dm_env(title, user=user, mid=mid, ts=ts)
    envelope["entry"][0]["messaging"][0]["message"]["quick_reply"] = {"payload": payload}
    return envelope


def graph_spec(nodes, *, trigger="dm_keyword", word="go", flow_id="flow", **match):
    """A FlowSpec whose entry leads to the node `first`."""
    return {"schema": 1, "id": flow_id, "name": flow_id, "entry": "start", "variables": {},
            "triggers": [{"id": "t", "type": trigger, "match": {"whole_word": [word], **match}}],
            "nodes": {"start": {"type": "start", "next": "first"}, "end": {"type": "end"}, **nodes}}


def publish(e, spec):
    from dmtrigger import flow_defs

    flow_defs.save_flow(e.store, spec, create=True, now=e.clock())
    flow_defs.publish(e.store, spec["id"], now=e.clock())


def say(e, text, mid, **kw):
    """One typed DM at the current clock, processed to the end."""
    feed(e, dm_env(text, mid=mid, ts=int(e.clock() * 1000), **kw))
    e.drain()


def sent(e):
    """The message bodies of every /messages call, in order."""
    return [body["message"] for url, body in e.meta.posts() if url.endswith("/messages")]


def run_row(e, flow_id="flow"):
    return e.store.q1("SELECT * FROM flow_runs WHERE flow_id=? ORDER BY id DESC LIMIT 1", (flow_id,))


def silent(contact_id):
    """The part of a thread that describes a person without a name who has never written."""
    return {"contact": {"id": contact_id, "username": None, "first_name": None, "tags": []},
            "last_message": None, "window_closes_at": None, "needs_reply": False}
