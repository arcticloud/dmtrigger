"""The Unified login: the only one Meta offers to new apps. docs/meta-protocol.md, section 7."""
from __future__ import annotations

import json
import urllib.parse

import pytest
from conftest import IG, comment_env, make_spec
from test_connection import (APP_USER, PUBLIC, SECRET, OAuthMeta, alert_codes, codes, connect, form, make, seed_contacts,  # noqa: F401
                             signed, state_of)

from dmtrigger import admin
from dmtrigger.connection import UNIFIED_SCOPES, ConnectError, load_grant, token_path

APP, CONFIG, OTHER = "100000000000001", "1200000000000001", "17841400000000002"
HOST = "graph.facebook.com"
UNIFIED = dict(login="unified", graph_host=f"https://{HOST}", config_id=CONFIG, app_id=APP)


class UnifiedMeta(OAuthMeta):
    """Meta's answers as the documentation of the Unified login shows them."""

    def __init__(self):
        super().__init__()
        self.accounts = [{"id": IG, "username": "my.brand"}]
        self.facts = {"app_id": APP, "type": "SYSTEM_USER", "is_valid": True, "expires_at": 0, "user_id": APP_USER,
                      "scopes": [*UNIFIED_SCOPES, "public_profile"]}

    def __call__(self, method, url, headers, body):
        parts = urllib.parse.urlsplit(url)
        answers = {
            "/v24.0/oauth/access_token": {"access_token": "EAAsystem", "token_type": "bearer"},
            "/v24.0/debug_token": {"data": self.facts},
            "/v24.0/me/assigned_instagram_accounts": {"data": self.accounts, "paging": {"cursors": {}}},
            f"/v24.0/{IG}/subscribed_apps": {"success": True},
        }
        if parts.netloc != HOST or parts.path not in answers or any(parts.path.endswith(s) for s in self.fail):
            return super().__call__(method, url, headers, body)
        params = dict(urllib.parse.parse_qsl(parts.query)) | dict(urllib.parse.parse_qsl((body or b"").decode()))
        self.calls.append((method, parts.path, params, {**headers, "query": parts.query}))
        return 200, {}, json.dumps(answers[parts.path]).encode()


@pytest.fixture
def unified(make):  # noqa: F811
    return lambda **account: make(meta=UnifiedMeta(), **(UNIFIED | account))


def test_the_login_address_names_the_configuration(unified):
    url = urllib.parse.urlsplit(unified().c.start(1))
    query = dict(urllib.parse.parse_qsl(url.query))
    assert (url.scheme, url.netloc, url.path) == ("https", "www.facebook.com", "/v24.0/dialog/oauth")
    assert len(query.pop("state")) >= 40
    assert query == {"client_id": APP, "config_id": CONFIG, "redirect_uri": PUBLIC + "/connect/callback",
                     "response_type": "code", "override_default_response_type": "true"}


def test_connecting_starts_the_instance(unified):
    env = unified()
    admin.word_add(env.store, make_spec(), now=env.clock())
    assert connect(env).location == "/#/settings?connected=1"
    status = env.c.status()
    assert status["connected"] and (status["login"], status["username"], status["ig_user_id"]) == ("unified", "my.brand", IG)
    assert status["token_expires_at"] is None and set(UNIFIED_SCOPES) <= set(status["scopes"])
    assert not {"webhook_not_subscribed", "token_expiry_unknown", "token_expiring"} & set(codes(env))
    env.engine.ingest(json.dumps(comment_env("гайд")).encode())
    env.drain()
    url, body = env.meta.graph.posts()[0]
    assert url == f"https://{HOST}/v24.0/{IG}/messages" and body["recipient"] == {"comment_id": "c1"}
    assert load_grant(token_path(env.acc)).expires_at is None             # survives a restart


def test_every_call_goes_where_meta_documents_it_and_the_secret_is_never_in_an_address(unified):
    env = unified()
    connect(env)
    assert [(m, p) for m, p, _, _ in env.meta.calls] == [
        ("POST", "/v24.0/oauth/access_token"), ("GET", "/v24.0/debug_token"),
        ("GET", "/v24.0/me/assigned_instagram_accounts"), ("POST", f"/v24.0/{IG}/subscribed_apps")]
    exchange, debug, accounts, _ = env.meta.calls
    assert exchange[2] == {"client_id": APP, "client_secret": SECRET, "code": "auth-code",
                           "redirect_uri": PUBLIC + "/connect/callback"}
    assert debug[2] == {"input_token": "EAAsystem"} and debug[3]["Authorization"] == f"Bearer {APP}|{SECRET}"
    assert accounts[3]["Authorization"] == "Bearer EAAsystem"
    assert not any(SECRET in call[3]["query"] for call in env.meta.calls)


@pytest.mark.parametrize("accounts, code", [
    ([], "no_account"), (None, "no_account"),
    ([{"id": IG, "username": "my.brand"}, {"id": OTHER, "username": "second"}], "several_accounts"),
    ([{"id": "x", "username": "my.brand"}], "meta_error"), ([{"id": IG}], "meta_error"),
    ([{"id": IG, "username": "my.brand"}, {"id": OTHER}], "several_accounts"),
])
def test_without_exactly_one_account_nothing_is_connected(unified, accounts, code):
    env = unified()
    env.meta.accounts = accounts
    assert connect(env).location == f"/#/settings?connect_error={code}"
    assert env.c.grant is None and not token_path(env.acc).exists()


@pytest.mark.parametrize("setting, shared, result", [
    ({"username": "My.Brand"}, [IG, OTHER], "connected=1"), ({"ig_user_id": IG}, [OTHER, IG], "connected=1"),
    ({"username": "third"}, [IG, OTHER], "connect_error=account_mismatch"),
    ({"ig_user_id": IG}, [OTHER], "connect_error=account_mismatch"),
])
def test_the_settings_choose_among_several_accounts(unified, setting, shared, result):
    env = unified(**setting)
    env.meta.accounts = [{"id": i, "username": "my.brand" if i == IG else "second"} for i in shared]
    assert connect(env).location.endswith(result)
    assert (env.c.grant.ig_user_id if env.c.grant else None) in (IG, None)


@pytest.mark.parametrize("change, code", [
    ({"scopes": list(UNIFIED_SCOPES[:2])}, "missing_permissions"), ({"scopes": None}, "missing_permissions"),
    ({"is_valid": False}, "meta_error"), ({"app_id": "990602627938099"}, "meta_error"),
    ({"user_id": None}, "meta_error"), ({"user_id": ["1"]}, "meta_error"),
])
def test_a_token_meta_does_not_vouch_for_is_refused(unified, change, code):
    env = unified()
    env.meta.facts |= change
    assert connect(env).location.endswith(f"connect_error={code}") and env.c.grant is None


def test_a_configuration_with_an_expiry_warns_and_is_never_refreshed(unified):
    env = unified()
    env.meta.facts["expires_at"] = int(env.clock()) + 60 * 86400
    connect(env)
    assert env.c.status()["token_expires_at"] == int(env.clock()) + 60 * 86400
    env.clock.advance(54 * 86400)
    calls = len(env.meta.calls)
    env.c.maintain()
    assert "token_expiring" in codes(env) and "token_expiring" in alert_codes(env) and len(env.meta.calls) == calls
    with pytest.raises(ConnectError) as refused:
        env.c.refresh()
    assert (refused.value.status, refused.value.code) == (409, "refresh_not_needed")


def test_a_token_without_an_end_stays_quiet(unified):
    env = unified()
    connect(env)
    env.clock.advance(400 * 86400)
    env.c.maintain()
    assert env.c.status()["connected"] and alert_codes(env) == []


def test_removing_the_app_and_disconnecting(unified):
    env = unified()
    connect(env)
    assert env.c.deauthorize(form(signed(issued_at=int(env.clock()) + 5))).status == 200
    env.drain()
    assert env.c.grant is None and "meta_deauthorized" in alert_codes(env)
    connect(env)
    env.c.disconnect(erase=True)
    assert env.c.grant is None and not token_path(env.acc).exists()


@pytest.mark.parametrize("setting", [{"username": "my.brand"}, {"ig_user_id": IG}])
def test_an_incomplete_neighbour_does_not_block_the_right_account(unified, setting):
    env = unified(**setting)
    env.meta.accounts = [{"id": OTHER}, {"id": IG, "username": "my.brand"}]
    assert connect(env).location.endswith("connected=1") and env.c.grant.ig_user_id == IG


@pytest.mark.parametrize("valid", [True, False])
def test_a_removal_with_an_unknown_id_counts_when_the_access_has_ended(unified, valid):
    env = unified()
    connect(env)
    env.meta.facts["is_valid"] = valid
    env.c.deauthorize(form(signed("555000111", issued_at=int(env.clock()) + 5)))
    env.drain()
    assert (env.c.grant is None) != valid and ("meta_deauthorized" in alert_codes(env)) != valid


@pytest.mark.parametrize("valid, asked", [(True, []), (False, ["deletion_unmatched"])])
def test_an_unknown_deletion_request_erases_nothing_and_is_shown_to_the_owner(unified, valid, asked):
    env = unified()
    connect(env)
    seed_contacts(env, 3)
    env.meta.facts["is_valid"] = valid
    env.c.data_deletion(form(signed("555000111", issued_at=int(env.clock()) + 5)))
    env.drain()
    assert alert_codes(env) == asked and len(env.store.q("SELECT 1 FROM contacts")) == 3


def test_a_token_of_the_other_login_is_not_used(unified, make):  # noqa: F811
    env = unified()
    connect(env)
    stored = json.loads(token_path(env.acc).read_text())
    assert stored["login"] == "unified"
    del stored["login"]                          # a file from before the login was recorded
    token_path(env.acc).write_text(json.dumps(stored))
    again = unified(token="")
    assert again.c.grant is None and "not_connected" in codes(again)
    assert connect(again).location.endswith("connected=1") and again.c.grant.login == "unified"


def test_without_a_configuration_the_login_does_not_start(unified):
    env = unified(config_id="")
    assert codes(env)[0] == "app_not_configured"
    with pytest.raises(ConnectError):
        env.c.start(env.token_id)
