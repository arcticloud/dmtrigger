"""Photos of people and of the account through a fake Meta: what is asked, what is remembered and what is refused."""
from __future__ import annotations

import base64
import json
import threading
from types import SimpleNamespace

import pytest

from conftest import Clock
from dmtrigger import api_faces
from dmtrigger.api import APIError
from dmtrigger.api_faces import AGAIN_S, KEEP_S, REST_S, Faces, download
from dmtrigger.channels.messenger import Messenger
from dmtrigger.config import Account, Secrets
from dmtrigger.contacts import delete_contact, ensure_contact, get_contact
from dmtrigger.erasure import erase_contact
from dmtrigger.meta import Graph
from dmtrigger.outbound_http import OutboundError
from dmtrigger.store import Store

IG, ANN = "17841411111111111", "1234567890123456"
JPEG = b"\xff\xd8\xff" + b"a" * 50
LINK = "https://scontent.cdninstagram.com/a.jpg"
SHOWN = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()


@pytest.fixture
def e(tmp_path):
    clock, calls, loaded = Clock(), [], []
    script = SimpleNamespace(answer=(200, {"id": ANN, "username": "ann.k", "profile_pic": LINK}), photo=JPEG,
                             during=lambda: None)

    def transport(method, url, headers, body):
        calls.append(url)
        if isinstance(script.answer, Exception):
            raise script.answer
        return script.answer[0], {}, json.dumps(script.answer[1]).encode()

    def fetch(url):
        loaded.append(url)
        script.during()
        if isinstance(script.photo, Exception):
            raise script.photo
        return script.photo

    store = Store(tmp_path / "f.db", clock=clock)
    acc = Account(name="t", username="t", ig_user_id=IG, app_id="1", state_dir=tmp_path, runtime_dir=tmp_path)
    graph = Graph(acc, Secrets("EAAtoken", "app", "verify"), transport)
    with store.tx() as c:
        ensure_contact(c, ANN, action_at=clock(), now=clock())
    yield SimpleNamespace(faces=Faces(graph, store, clock=clock, fetch=fetch), graph=graph, store=store, clock=clock,
                          calls=calls, loaded=loaded, script=script, acc=acc)
    store.close()


def test_the_photo_is_asked_once_a_day_and_the_name_is_learned(e):
    assert e.faces.person(ANN) == {"photo": SHOWN, "named": True}
    assert get_contact(e.store, ANN)["username"] == "ann.k"
    assert e.faces.person(ANN) == {"photo": SHOWN, "named": False}
    assert len(e.calls) == len(e.loaded) == 1 and f"/{ANN}?" in e.calls[0] and "EAAtoken" not in e.calls[0]
    e.clock.t += KEEP_S + 1
    assert e.faces.person(ANN) == {"photo": SHOWN, "named": False} and len(e.calls) == 2


def test_the_worker_keeps_its_own_notes(e):
    e.graph.usage, e.graph.called = "mine", False
    e.faces.person(ANN)
    assert e.graph.usage == "mine" and e.graph.called is False


def test_a_person_without_a_photo_is_asked_again_only_after_writing(e):
    e.script.answer = (200, {"id": ANN, "username": "ann.k"})
    assert e.faces.person(ANN)["photo"] is None and not e.loaded
    e.clock.t += AGAIN_S + 1
    assert e.faces.person(ANN)["photo"] is None and len(e.calls) == 1
    with e.store.tx() as c:
        ensure_contact(c, ANN, action_at=e.clock(), now=e.clock())
    e.script.answer = (200, {"id": ANN, "username": "ann.k", "profile_pic": LINK})
    assert e.faces.person(ANN)["photo"] == SHOWN and len(e.calls) == 2


@pytest.mark.parametrize("key", ["token_blocked", "pause_all_until", "pause_messages_until"])
def test_nothing_is_asked_while_the_account_is_paused(e, key):
    with e.store.tx() as c:
        e.store.set_state(c, key, e.clock() + 60)
    assert e.faces.person(ANN)["photo"] is None and e.faces.account()["photo"] is None and not e.calls


def test_a_refusal_for_the_quota_leaves_the_rest_to_the_messages(e):
    e.script.answer = (403, {"error": {"code": 4, "message": "limit"}})
    assert e.faces.person(ANN)["photo"] is None and e.faces.account()["photo"] is None and len(e.calls) == 1
    e.clock.t += REST_S + 1
    e.script.answer = (200, {"profile_picture_url": LINK})
    assert e.faces.account() == {"photo": SHOWN}


def test_the_photo_of_the_account(e):
    e.script.answer = (200, {"profile_picture_url": LINK})
    assert e.faces.account() == e.faces.account() == {"photo": SHOWN}
    assert len(e.calls) == 1 and f"/{IG}?" in e.calls[0]


def test_something_that_is_not_a_picture_is_not_shown(e):
    e.script.photo = b"<svg onload=alert(1)>"
    assert e.faces.person(ANN)["photo"] is None


def test_a_failed_download_is_tried_again_later(e):
    e.script.photo = OutboundError("https_timeout")
    assert e.faces.person(ANN) == {"photo": None, "named": True}
    e.script.photo = JPEG
    assert e.faces.person(ANN)["photo"] is None
    e.clock.t += AGAIN_S + 1
    assert e.faces.person(ANN)["photo"] == SHOWN


@pytest.mark.parametrize("erase", [erase_contact, delete_contact])
def test_an_erased_person_is_not_shown(e, erase):
    e.faces.person(ANN)
    erase(e.store, ANN, now=e.clock())
    with pytest.raises(APIError) as refused:
        e.faces.person(ANN)
    assert refused.value.status == 404 and not e.faces._kept and len(e.calls) == 1


def test_a_person_erased_while_the_photo_loads_is_not_kept(e):
    e.script.during = lambda: erase_contact(e.store, ANN, now=e.clock())
    with pytest.raises(APIError):
        e.faces.person(ANN)
    assert not e.faces._kept and get_contact(e.store, ANN) is None


def test_two_tabs_make_one_request(e):
    hold, entered = threading.Event(), threading.Event()
    e.script.during = lambda: (entered.set(), hold.wait(5))
    answers = []
    tabs = [threading.Thread(target=lambda: answers.append(e.faces.person(ANN)["photo"])) for _ in range(3)]
    for tab in tabs:
        tab.start()
    assert entered.wait(5)
    hold.set()
    for tab in tabs:
        tab.join(5)
    assert answers == [SHOWN] * 3 and len(e.calls) == 1


def test_the_memory_has_an_end(e, monkeypatch):
    monkeypatch.setattr(api_faces, "KEEP_BYTES", len(SHOWN) * 2)
    for n in range(4):
        with e.store.tx() as c:
            ensure_contact(c, str(100 + n), action_at=e.clock(), now=e.clock())
        e.faces.person(str(100 + n))
    assert [key[1] for key in e.faces._kept] == ["102", "103"]


def test_other_messengers_are_not_asked(e):
    page = Messenger(e.acc.__class__(**{**e.acc.__dict__, "channel": "messenger"}) if hasattr(e.acc, "channel") else e.acc,
                     Secrets("EAAtoken", "app", "verify"), lambda *a: pytest.fail("asked"))
    assert Faces(page, e.store, clock=e.clock).person(ANN) == {"photo": None, "named": False}


@pytest.mark.parametrize("url", ["http://scontent.cdninstagram.com/a.jpg", "https://cdninstagram.com.evil.org/a.jpg",
                                 "https://evilcdninstagram.com/a.jpg", "https://127.0.0.1/a.jpg", "file:///etc/passwd",
                                 "https://u@scontent.cdninstagram.com/a.jpg", "https://a.fbcdn.net:8443/a.jpg"])
def test_pictures_come_from_instagram_only(url):
    with pytest.raises(OutboundError):
        download(url)
