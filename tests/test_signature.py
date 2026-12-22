from __future__ import annotations

import json
import time

import pytest

from dmtrigger import demo, flow_defs
from dmtrigger.config import Account, Limits, Secrets
from dmtrigger.flow import Engine
from dmtrigger.store import Store
from dmtrigger.worker import Worker

ON, OFF = "20000000000000003", "20000000000000004"
RU, EN = "\n\nОтвечает DM Trigger", "\n\nAnswered by DM Trigger"


def spec(first: str, *, button: bool = False) -> dict:
    blocks = [{"type": "text", "text": first}]
    if button:
        blocks.append({"type": "buttons", "buttons": [{"id": "b", "type": "url", "title": "Open", "url": "https://shop.test/a"}]})
    return {"schema": 1, "id": "hello", "name": "Hello", "entry": "start", "variables": {},
            "triggers": [{"id": "dm", "type": "dm_keyword", "match": {"whole_word": ["hi"]}}],
            "nodes": {"start": {"type": "start", "next": "one"}, "one": {"type": "message", "blocks": blocks, "next": "two"},
                      "two": {"type": "message", "blocks": [{"type": "text", "text": "Second"}], "next": "end"}, "end": {"type": "end"}}}


@pytest.fixture
def talk(tmp_path):
    stores = []

    def make(document: dict, *, signature: bool):
        clock = demo._Clock(time.time())
        account = Account(name="demo", username="demo", ig_user_id=demo.IG_USER_ID, app_id="1", state_dir=tmp_path, signature=signature,
                          runtime_dir=tmp_path, dry_run=True, limits=Limits(sends_min_gap_s=0, reconcile_every_s=0))
        store = Store(tmp_path / f"{len(stores)}.db", clock=clock)
        stores.append(store)
        engine = Engine(account, store, demo.DemoGraph(account, Secrets("demo", "demo", "demo")), clock=clock)
        worker = Worker(engine, clock=clock, sleep=clock.sleep)
        flow_defs.save_flow(store, document, create=True, now=clock())
        flow_defs.publish(store, "hello", now=clock())
        count = iter(range(1, 100))

        def write(person: str = ON) -> list[str]:
            before = store.q1("SELECT COALESCE(MAX(id), 0) AS n FROM jobs")["n"]
            engine.ingest(json.dumps(demo._direct(person, next(count), clock(), message={"mid": f"m{next(count)}", "text": "hi"})).encode())
            for _ in range(100):
                if not worker.tick():
                    break
            rows = store.q("SELECT params, status FROM jobs WHERE id>? AND kind='send_dm' ORDER BY id", (before,))
            assert rows and all(row["status"] == "done" for row in rows)
            return [json.loads(row["params"])["text"] for row in rows]
        write.engine, write.account, write.store, write.clock = engine, account, store, clock
        return write
    yield make
    for store in stores:
        store.close()


def test_each_person_sees_the_line_once(talk):
    write = talk(spec("Hello"), signature=True)
    assert write() == ["Hello" + EN, "Second"]
    assert write() == ["Hello", "Second"]
    assert write(OFF) == ["Hello" + EN, "Second"]


def test_it_speaks_the_language_of_the_message(talk):
    assert talk(spec("Привет", button=True), signature=True)()[0] == "Привет" + RU


def test_it_is_off_unless_the_settings_ask_for_it(talk):
    assert Account(name="a", username="a", ig_user_id="1", app_id="1").signature is False
    assert talk(spec("Hello"), signature=False)() == ["Hello", "Second"]


@pytest.mark.parametrize("text,button", [("x" * 630, True), ("x" * 990, False)], ids=["button", "plain"])
def test_a_message_without_room_stays_whole_and_the_next_one_carries_the_line(talk, text, button):
    assert talk(spec(text, button=button), signature=True)() == [text, "Second" + EN]


def test_switching_it_off_works_after_a_restart(talk):
    from dataclasses import replace

    write = talk(spec("Hello"), signature=True)
    Engine(replace(write.account, signature=False), write.store, write.engine.graph, clock=write.clock)
    assert write() == ["Hello", "Second"]


def test_the_answer_to_a_comment_carries_it_and_the_next_message_does_not(talk):
    document = spec("Hello")
    document["triggers"].append({"id": "c", "type": "comment_keyword", "match": {"whole_word": ["hi"]}})
    document["nodes"]["one"] = {"type": "message", "next": "two", "blocks": [{"type": "text", "text": "Hello"}, {"type": "buttons", "buttons": [
        {"id": "b", "type": "postback", "title": "Send it", "next": "two"}]}]}
    write = talk(document, signature=True)
    now = write.clock()
    write.engine.ingest(json.dumps(demo._comment(ON, "anna", "hi", 7, now)).encode())
    worker = Worker(write.engine, clock=write.clock, sleep=write.clock.sleep)
    for _ in range(100):
        if not worker.tick():
            break
    row = write.store.q1("SELECT params, status FROM jobs WHERE kind='send_private'")
    assert row["status"] == "done" and json.loads(row["params"])["text"] == "Hello" + EN
    assert not any("DM Trigger" in text for text in write())
