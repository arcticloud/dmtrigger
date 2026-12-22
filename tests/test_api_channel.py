"""What the panel learns about the messenger."""
import json
from types import SimpleNamespace

import pytest
from channel_env import channel_env

from dmtrigger.api_channel import CHANNEL_PATH, CONNECTION_PATH, ENTRY_TRIGGERS, channel_routes
from dmtrigger.channels import channel_class
from dmtrigger.config import CHANNELS
from dmtrigger.meta import Graph

ACCOUNTS = {"telegram": {"account_id": "7000001", "token": "7000001:abc", "app_secret": ""},
            "messenger": {"account_id": "100200", "limits": {"follow_gate": False}},
            "whatsapp": {"account_id": "100200"}, "tiktok": {"account_id": "_abc"},
            "vk": {"account_id": "100200", "app_secret": ""},
            "max": {"account_id": "229229229", "app_secret": "", "verify_token": "vt-12345"},
            "web": {"account_id": "shop-site", "limits": {"follow_gate": False}}}


def ask(e, path):
    routes = {r.path: r for r in channel_routes(e.acc, e.channel, connection=True)}
    assert all(r.method == "GET" and r.scope == "read" for r in routes.values())
    answer = routes[path].handler(SimpleNamespace(query={}, store=e.store))
    return json.loads(answer.body)["data"]


@pytest.mark.parametrize("name", sorted(ACCOUNTS))
def test_the_panel_knows_the_messenger(tmp_path, name):
    e = channel_env(tmp_path, name, **ACCOUNTS[name])
    about = ask(e, CHANNEL_PATH)
    assert about["channel"] == name and about["title"].lower() == {"web": "website chat"}.get(name, name)
    assert about["window_hours"] == {"telegram": None, "vk": None, "max": None, "tiktok": 48, "web": None}.get(name, 24)
    assert ("comment_keyword" in about["missing_triggers"]) == (not about["has_comments"])
    assert about["allows_mailings"] == (name not in ("max", "web"))
    assert about["link_label_max"] == {"telegram": 64, "max": 128}.get(name, 2083)
    assert about["digital_goods"] == {"telegram": "stars_only", "whatsapp": "forbidden"}.get(name, "allowed")
    assert (about["site_chat"] is not None) == (name == "web")
    if about["chat_link"]:
        assert "shop" in about["chat_link"] and "ref_link" not in about["missing_triggers"]
    assert about["post_link"] == ("https://vk.com/wall-100200_" if name == "vk" else None)
    if name in ("vk", "max"):                    # they are asked first whose key it is
        state = ask(e, CONNECTION_PATH)
        assert not state["connected"] and [p["code"] for p in state["problems"]] == ["not_checked"]
        vars(e.channel).update(_ours=True, _proven=True)
    state = ask(e, CONNECTION_PATH)
    assert state["connected"] and state["login"] == "server" and state["problems"] == []
    with e.store.tx() as c:
        e.store.set_state(c, "token_blocked", True)
    state = ask(e, CONNECTION_PATH)
    assert not state["connected"] and [p["code"] for p in state["problems"]] == ["token_rejected"]
    assert "s3cret" not in json.dumps(state) and "7000001:abc" not in json.dumps(state)
    e.store.close()


def test_instagram_keeps_its_own_connection_route(env):
    routes = channel_routes(env.engine.acc, env.engine.graph, connection=False)
    assert [r.path for r in routes] == [CHANNEL_PATH]
    assert Graph.entry_triggers == ENTRY_TRIGGERS and all(channel_class(n).title for n in CHANNELS if n != "instagram")
