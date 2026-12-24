"""Business Login for Instagram: connect, status, refresh, disconnect and Meta's signed callbacks (fake transport)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import stat
import threading
import urllib.parse
from types import SimpleNamespace

import pytest

from conftest import Clock, FakeMeta, comment_env, make_spec
from dmtrigger import admin, api
from dmtrigger.api_connection import connection_routes
from dmtrigger.api_tokens import create_token, revoke_token
from dmtrigger.config import Account, Limits, Secrets
from dmtrigger.connection import DAY, SCOPES, Connection, ConnectError, effective, parse_signed_request, token_path
from dmtrigger.flow import Engine
from dmtrigger.meta import Graph
from dmtrigger.store import Store
from dmtrigger.webhook import MAX_FORM, make_server
from dmtrigger.worker import Worker

IG = "17841411111111111"        # the id used by the webhook builders in conftest
APP_USER = "9912345678901234"
SECRET, META_SECRET = "instagramAppSecret01", "metaAppSecret0000002"
PUBLIC = "https://bot.example.com/hooks/ig"
SENSITIVE = (SECRET, META_SECRET, "short-token", "long-token", "refreshed-token", "auth-code")


class OAuthMeta:
    """Meta's login endpoints; anything else goes to FakeMeta like in the other tests."""

    def __init__(self):
        self.graph = FakeMeta()
        self.calls = []
        self.fail = {}                  # path suffix -> (status, payload) or an exception
        self.user_id, self.username = IG, "my.brand"
        self.permissions = ",".join(SCOPES)
        self.token = "long-token"

    def __call__(self, method, url, headers, body):
        parts = urllib.parse.urlsplit(url)
        params = dict(urllib.parse.parse_qsl(parts.query)) | dict(urllib.parse.parse_qsl((body or b"").decode()))
        for suffix, answer in self.fail.items():
            if parts.path.endswith(suffix):
                self.calls.append((method, parts.netloc + parts.path, params, headers))
                if isinstance(answer, Exception):
                    raise answer
                return answer[0], {}, json.dumps(answer[1]).encode()
        answers = {
            "api.instagram.com/oauth/access_token": {"data": [{
                "access_token": "short-token", "user_id": APP_USER, "permissions": self.permissions}]},
            "graph.instagram.com/access_token": {
                "access_token": self.token, "token_type": "bearer", "expires_in": 60 * 86400},
            "graph.instagram.com/refresh_access_token": {
                "access_token": "refreshed-token", "token_type": "bearer", "expires_in": 60 * 86400},
            "graph.instagram.com/v24.0/me": {"data": [{
                "id": APP_USER, "user_id": self.user_id, "username": self.username}]},
            f"graph.instagram.com/v24.0/{self.user_id}/subscribed_apps": {"success": True},
        }
        payload = answers.get(parts.netloc + parts.path)
        if payload is None:
            return self.graph(method, url, headers, body)
        self.calls.append((method, parts.netloc + parts.path, params, headers))
        return 200, {}, json.dumps(payload).encode()

    def paths(self):
        return [path for _, path, _, _ in self.calls]


@pytest.fixture
def make(tmp_path):
    made = []

    def build(*, token="", clock=None, meta=None, secrets=None, **account):
        clock, meta = clock or Clock(), meta or OAuthMeta()
        values = dict(name="t", username="", ig_user_id="", app_id="100000000000001", login="instagram",
                      graph_host="https://graph.instagram.com", public_url=PUBLIC, panel_url="",
                      state_dir=tmp_path, runtime_dir=tmp_path,
                      limits=Limits(sends_min_gap_s=0, reconcile_every_s=0))
        acc = Account(**(values | account))
        sec = secrets or Secrets(token, SECRET, "vt", meta_app_secret=META_SECRET)
        store = Store(tmp_path / "t.db", clock=clock)
        engine = Engine(acc, store, Graph(acc, sec, transport=meta), clock=clock)
        connection = Connection(acc, sec, store, clock=clock, transport=meta)
        connection.attach(engine)
        worker = Worker(engine, clock=clock, sleep=clock.advance, connection=connection)
        row = store.q1("SELECT id FROM api_tokens")
        token_id = row["id"] if row else create_token(store, "owner", ["admin"], now=clock())["record"]["id"]

        def drain():
            for _ in range(200):
                if not worker.tick():
                    return
        env = SimpleNamespace(acc=acc, sec=sec, store=store, engine=engine, c=connection, worker=worker, meta=meta,
                              clock=clock, token_id=token_id, drain=drain)
        made.append(store)
        return env

    yield build
    for store in made:
        store.close()


def state_of(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]


def connect(env, **query):
    return env.c.callback({"state": state_of(env.c.start(env.token_id)), "code": "auth-code#_"} | query)


def signed(user_id=APP_USER, *, secret=SECRET, issued_at=1_800_000_000, algorithm="HMAC-SHA256"):
    def enc(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    payload = enc(json.dumps({"algorithm": algorithm, "issued_at": issued_at, "user_id": user_id}).encode())
    signature = enc(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{signature}.{payload}"


def form(value):
    return urllib.parse.urlencode({"signed_request": value}).encode()


def codes(env):
    return [p["code"] for p in env.c.status()["problems"]]


def alert_codes(env):
    return [json.loads(r["meta"])["code"] for r in env.store.q("SELECT meta FROM events WHERE type='owner_alert'")]


# ------------------------------------------------------------------------------------------------ login
def test_authorize_url_has_exactly_what_meta_documents(make):
    env = make()
    url = urllib.parse.urlsplit(env.c.start(env.token_id))
    query = dict(urllib.parse.parse_qsl(url.query))
    assert (url.scheme, url.netloc, url.path) == ("https", "www.instagram.com", "/oauth/authorize")
    state = query.pop("state")
    assert len(state) >= 40
    assert query == {"client_id": "100000000000001", "redirect_uri": PUBLIC + "/connect/callback",
                     "response_type": "code", "scope": ",".join(SCOPES)}
    assert state not in json.dumps(env.store.get_state("oauth_states"))       # only its digest is stored


def test_connecting_starts_the_running_instance_without_a_restart(make):
    env = make()
    admin.word_add(env.store, make_spec(), now=env.clock())
    assert env.c.status()["connected"] is False and codes(env)[0] == "not_connected"
    env.engine.ingest(json.dumps(comment_env("гайд", cid="early")).encode())
    env.drain()
    assert env.meta.graph.calls == [] and env.meta.calls == []
    assert env.store.q("SELECT 1 FROM inbox") == []          # nobody connected: no personal data is kept

    reply = connect(env)
    assert (reply.status, reply.location) == (302, "/#/settings?connected=1")
    status = env.c.status()
    assert status["connected"] and status["ig_user_id"] == IG and status["username"] == "my.brand"
    assert status["scopes"] == list(SCOPES) and status["token_expires_at"] == env.clock() + 60 * DAY
    assert "webhook_not_subscribed" not in codes(env)

    env.engine.ingest(json.dumps(comment_env("гайд")).encode())
    env.drain()
    url, body = env.meta.graph.posts()[0]
    assert url == f"https://graph.instagram.com/v24.0/{IG}/messages" and body["recipient"] == {"comment_id": "c1"}


def test_every_login_call_goes_where_meta_documents_it(make):
    env = make()
    connect(env)
    assert [(m, p) for m, p, _, _ in env.meta.calls] == [
        ("POST", "api.instagram.com/oauth/access_token"), ("GET", "graph.instagram.com/access_token"),
        ("GET", "graph.instagram.com/v24.0/me"), ("POST", f"graph.instagram.com/v24.0/{IG}/subscribed_apps")]
    exchange, long, me, subscribe = [params for _, _, params, _ in env.meta.calls]
    assert exchange == {"client_id": "100000000000001", "client_secret": SECRET, "code": "auth-code",
                        "grant_type": "authorization_code", "redirect_uri": PUBLIC + "/connect/callback"}
    assert long == {"grant_type": "ig_exchange_token", "client_secret": SECRET, "access_token": "short-token"}
    assert me == {"fields": "id,user_id,username"}
    assert subscribe == {"subscribed_fields": "comments,live_comments,messages,messaging_postbacks,messaging_referral"}


def test_token_file_is_private_and_wins_over_the_credentials_directory(make, tmp_path):
    env = make(token="from-credentials")
    assert env.engine.graph._auth == {"Authorization": "Bearer from-credentials"}
    connect(env)
    path = token_path(env.acc)
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []      # no temporary file left
    again = make(token="from-credentials", meta=env.meta)
    assert again.engine.graph._auth == {"Authorization": "Bearer long-token"} and again.engine.acc.ig_user_id == IG
    acc, sec = effective(env.acc, env.sec)
    assert (acc.ig_user_id, sec.access_token) == (IG, "long-token")


def test_damaged_token_file_fails_closed(make, tmp_path):
    (tmp_path / "connection.json").write_text('{"access_token": "x"}', encoding="utf-8")
    env = make(token="from-credentials")
    assert codes(env)[0] == "token_file_invalid" and not env.engine.graph.ready
    connect(env)
    assert env.c.status()["connected"] and "token_file_invalid" not in codes(env)


@pytest.mark.parametrize("spoil", ["reused", "unknown", "missing", "expired", "key expired", "revoked", "read_only"])
def test_state_is_single_use_fresh_and_bound_to_a_live_admin_token(make, spoil):
    env = make()
    query = {"state": state_of(env.c.start(env.token_id)), "code": "auth-code"}
    if spoil == "reused":
        env.c.callback(query)
        env.c._drop()
    elif spoil == "unknown":
        query["state"] = "A" * 43
    elif spoil == "missing":
        del query["state"]
    elif spoil == "expired":
        env.clock.advance(601)
    elif spoil == "key expired":
        with env.store.tx() as c:
            c.execute("UPDATE api_tokens SET expires_at=?", (env.clock(),))
    elif spoil == "revoked":
        revoke_token(env.store, env.token_id, now=env.clock())
    else:
        with env.store.tx() as c:
            c.execute("UPDATE api_tokens SET scopes='[\"read\"]'")
    env.meta.calls.clear()
    reply = env.c.callback(query)
    assert reply.status == 400 and reply.location is None
    assert env.meta.calls == [] and env.c.grant is None


def test_a_second_start_by_the_same_token_replaces_the_first(make):
    env = make()
    first = state_of(env.c.start(env.token_id))
    env.c.start(env.token_id)
    assert env.c.callback({"state": first, "code": "x"}).status == 400


@pytest.mark.parametrize("account", [{"ig_user_id": "17841400000000001"}, {"username": "someone.else"}])
def test_another_account_cannot_be_attached(make, account):
    env = make(**account)
    assert connect(env).location == "/#/settings?connect_error=account_mismatch"
    assert env.c.grant is None and not token_path(env.acc).exists()


def test_reconnect_keeps_the_account_and_disconnect_releases_it(make):
    env = make()
    connect(env)
    env.meta.user_id, env.meta.username, env.meta.token = "17841400000000002", "other", "other-token"
    assert "account_mismatch" in connect(env).location
    assert env.engine.acc.ig_user_id == IG
    env.c.disconnect()
    assert connect(env).location.endswith("connected=1")
    assert env.engine.acc.ig_user_id == env.engine.graph.ig == "17841400000000002"


def test_redirect_target_comes_only_from_configuration(make):
    env = make(panel_url="https://panel.example.com")
    evil = {"redirect_uri": "https://evil.example", "next": "//evil.example"}
    assert connect(env, **evil).location == "https://panel.example.com/#/settings?connected=1"
    reply = env.c.callback({"state": state_of(env.c.start(env.token_id)), "error": "access_denied",
                            "error_description": "https://evil.example"})
    assert reply.location == "https://panel.example.com/#/settings?connect_error=access_denied"


@pytest.mark.parametrize("path, answer, code", [
    ("/oauth/access_token", (400, {"error_type": "OAuthException", "code": 400, "error_message": SECRET}), "meta_error"),
    ("com/access_token", (400, {"error": {"code": 190, "message": "short-token"}}), "meta_error"),
    ("/me", OSError("https://graph.instagram.com/?client_secret=" + SECRET), "meta_unavailable"),
    ("/me", (200, {"id": "1"}), "meta_error"),
])
def test_failures_leave_nothing_behind_and_leak_nothing(make, caplog, path, answer, code):
    env = make()
    env.meta.fail = {path.removeprefix("com"): answer}
    reply = connect(env)
    assert reply.location == f"/#/settings?connect_error={code}"
    assert env.c.grant is None and not token_path(env.acc).exists()
    assert not any(s in caplog.text + reply.location + json.dumps(env.c.status()) for s in SENSITIVE)


def test_denied_permission_is_reported(make):
    env = make()
    env.meta.permissions = "instagram_business_basic,instagram_business_manage_comments"
    assert connect(env).location.endswith("connect_error=missing_permissions") and env.c.grant is None


def test_flat_answers_and_numeric_ids_are_understood(make):
    env = make()
    env.meta.fail = {"/oauth/access_token": (200, {"access_token": "short-token", "user_id": int(APP_USER),
                                                   "permissions": list(SCOPES)}),
                     "/me": (200, {"id": APP_USER, "user_id": int(IG), "username": "my.brand"})}
    assert connect(env).location.endswith("connected=1")
    assert env.c.grant.user_ids == (IG, APP_USER)


def test_failed_subscription_is_visible_and_retried(make):
    env = make()
    env.meta.fail = {"/subscribed_apps": (500, {})}
    connect(env)
    assert env.c.status()["connected"] and "webhook_not_subscribed" in codes(env)
    env.drain()
    env.meta.fail = {}
    env.clock.advance(3700)
    env.drain()
    assert "webhook_not_subscribed" not in codes(env)


def test_facebook_login_accounts_keep_their_file_token(make, tmp_path):
    (tmp_path / "connection.json").write_text("garbage", encoding="utf-8")       # never read for this login type
    env = make(token="EAAtoken", login="facebook", graph_host="https://graph.facebook.com", ig_user_id=IG,
               username="my.brand", public_url="")
    status = env.c.status()
    assert status["connected"] and status["login"] == "facebook" and status["problems"] == []
    for call in (lambda: env.c.start(env.token_id), env.c.refresh, env.c.disconnect,
                 lambda: env.c.disconnect(erase=True)):
        with pytest.raises(ConnectError, match="Facebook Login"):
            call()
    env.drain()
    assert env.meta.calls == []                              # only whose token it is was asked
    assert [url.partition("?")[0] for _, url, _ in env.meta.graph.calls] == ["https://graph.facebook.com/v24.0/debug_token"]
    assert env.c.callback({"state": "A" * 43, "code": "x"}).status == 404


def facebook(make, *, answer=None, **account):
    env = make(token="EAAtoken", login="facebook", graph_host="https://graph.facebook.com", ig_user_id=IG,
               username="my.brand", **account)
    env.meta.fail = {"/debug_token": answer or (200, {"data": {
        "app_id": "100000000000001", "type": "PAGE", "is_valid": True, "user_id": APP_USER, "profile_id": "1002"}})}
    return env


def test_the_owner_of_a_facebook_login_token_can_deauthorize_and_delete(make):
    env = facebook(make)
    seed_contacts(env, 3)
    assert env.store.q("SELECT 1 FROM contacts")
    (method, path, params, headers), = env.meta.calls        # once per token
    assert (method, path) == ("GET", "graph.facebook.com/v24.0/debug_token")
    assert params == {"input_token": "EAAtoken"}             # the app secret never goes into an address
    assert headers["Authorization"] == f"Bearer 100000000000001|{SECRET}"
    assert env.c.status()["connected"] and env.c.status()["ig_user_id"] == IG

    env.meta.fail = {"/debug_token": OSError("gone")}
    env = make(token="EAAtoken", login="facebook", graph_host="https://graph.facebook.com", ig_user_id=IG,
               username="my.brand", meta=env.meta, clock=env.clock)              # a restart remembers it
    env.c.deauthorize(form(signed("555")))
    env.drain()
    assert len(env.meta.calls) == 1 and env.c.status()["connected"]
    env.c.deauthorize(form(signed(APP_USER)))
    env.drain()
    assert env.c.status()["connected"] is False and not env.engine.graph.ready
    assert "meta_deauthorized" in alert_codes(env)
    code = json.loads(env.c.data_deletion(form(signed(APP_USER))).body)["confirmation_code"]
    env.drain()
    assert env.store.q("SELECT 1 FROM contacts") == [] and b"completed" in env.c.deletion_status({"code": code}).body
    dump = "\n".join(env.store._con.iterdump())
    assert APP_USER not in dump and "500001" not in dump


@pytest.mark.parametrize("answer", [OSError("https://graph.facebook.com/debug_token?input_token=EAAtoken"),
                                    (400, {"error": {"code": 190, "message": "EAAtoken"}}),
                                    (200, {"data": {"is_valid": False}}), (200, {"data": "x"})])
def test_a_token_owner_that_meta_does_not_name_is_asked_for_later(make, caplog, answer):
    env = facebook(make, answer=answer)
    seed_contacts(env, 1)
    assert env.meta.graph.posts() and env.c.status()["connected"]                # sending goes on
    env.clock.advance(120)
    env.drain()
    assert len(env.meta.calls) == 1
    # nobody can say yet whether this is the owner, so the request waits instead of being answered wrongly
    code = json.loads(env.c.data_deletion(form(signed(APP_USER))).body)["confirmation_code"]
    env.drain()
    assert b"in progress" in env.c.deletion_status({"code": code}).body and env.store.q("SELECT 1 FROM contacts")
    facebook_answer = {"data": {"user_id": APP_USER}}
    env.meta.fail = {"/debug_token": (200, facebook_answer)}
    env.clock.advance(700)
    env.drain()
    assert b"has been deleted" in env.c.deletion_status({"code": code}).body
    assert env.store.q("SELECT 1 FROM contacts") == [] and env.c.status()["connected"] is False
    assert "EAAtoken" not in caplog.text and SECRET not in caplog.text


def test_a_person_is_deleted_while_the_token_owner_is_unknown(make):
    env = facebook(make, answer=OSError("down"))
    seed_contacts(env, 2)
    env.c.data_deletion(form(signed("500000")))
    env.drain()
    assert [r["igsid"] for r in env.store.q("SELECT igsid FROM contacts")] == ["500001"]


def test_a_dry_run_asks_meta_nothing_about_a_facebook_login_token(make):
    env = facebook(make, dry_run=True)
    env.drain()
    assert env.meta.calls == [] and env.c.status()["connected"]


# ------------------------------------------------------------------------------------------------ refresh
def test_worker_refreshes_below_20_days_and_not_before(make):
    env = make()
    connect(env)
    env.clock.advance(39 * DAY)
    env.drain()
    assert "graph.instagram.com/refresh_access_token" not in env.meta.paths()
    env.clock.advance(1.5 * DAY)
    env.drain()
    assert env.meta.calls[-1][2] == {"grant_type": "ig_refresh_token", "access_token": "long-token"}
    assert env.engine.graph._auth == {"Authorization": "Bearer refreshed-token"}
    assert env.c.status()["token_expires_at"] == env.clock() + 60 * DAY and alert_codes(env) == []


def test_failed_refresh_and_near_expiry_raise_alerts_without_hammering_meta(make):
    env = make()
    connect(env)
    env.meta.fail = {"/refresh_access_token": (400, {"error": {"code": 190}})}
    env.clock.advance(45 * DAY)
    for _ in range(30):
        env.drain()
        env.clock.advance(60)
    assert env.meta.paths().count("graph.instagram.com/refresh_access_token") == 1
    assert alert_codes(env) == ["token_refresh_failed"] and "token_refresh_failed" in codes(env)
    env.clock.advance(9 * DAY)
    env.drain()
    assert "token_expiring" in alert_codes(env) and "token_expiring" in codes(env)
    env.clock.advance(10 * DAY)
    assert env.c.status()["connected"] is False and "token_expired" in codes(env)
    env.meta.fail = {}
    connect(env)
    assert env.c.status()["connected"] and codes(env) == ["webhook_not_verified"]


def test_manual_refresh_respects_metas_24_hours(make):
    env = make()
    connect(env)
    with pytest.raises(ConnectError) as err:
        env.c.refresh()
    assert err.value.code == "token_too_new"
    env.clock.advance(DAY + 1)
    env.c.refresh()
    assert env.c.grant.access_token == "refreshed-token"


def test_a_rejected_token_resumes_after_refresh_even_if_the_string_is_unchanged(make):
    env = make()
    connect(env)
    env.clock.advance(2 * DAY)
    with env.store.tx() as c:
        Store.set_state(c, "token_blocked", True)
    assert "token_rejected" in codes(env) and not env.c.status()["connected"]
    env.meta.fail = {"/refresh_access_token": (200, {"access_token": "long-token", "expires_in": 5183944})}
    env.c.refresh()
    assert env.c.status()["connected"] and not env.store.get_state("token_blocked")


def test_dashboard_token_is_identified_and_managed_after_one_refresh(make):
    env = make(token="dashboard-token")
    env.engine.ingest(json.dumps(comment_env("hello")).encode())
    env.drain()
    assert env.engine.acc.ig_user_id == IG and env.c.status()["connected"]
    assert "token_expiry_unknown" in codes(env)
    assert env.store.q1("SELECT processed_at FROM inbox")["processed_at"]        # waited for the account id
    env.c.refresh()
    assert env.c.grant.stored and "token_expiry_unknown" not in codes(env)


# ------------------------------------------------------------------------------------------------ disconnect
def test_disconnect_forgets_the_token_and_survives_a_restart(make):
    env = make(token="from-credentials")
    connect(env)
    env.c.disconnect()
    assert not token_path(env.acc).exists() and not env.engine.graph.ready
    assert make(token="from-credentials").c.grant is None                        # not silently back on the old one
    assert make(token="replaced-by-the-operator").c.grant is not None


def test_disconnecting_with_erase_deletes_the_people_and_keeps_the_flows(served):
    env = served
    connect(env)
    seed_contacts(env, 3)
    env.engine.ingest(json.dumps(comment_env("later", cid="c9", user="500009")).encode())      # not handled yet
    for path, scope, expected in (("?erase=true", "write", 403), ("?erase=true", "read", 403), ("?erase=yes", "admin", 422),
                                  ("?erase=", "admin", 422), ("?other=true", "admin", 422)):
        assert env.api("DELETE", path, scope)[0] == expected
    assert env.c.status()["connected"] and len(env.store.q("SELECT 1 FROM contacts")) == 3
    status, _, raw = env.api("DELETE", "?erase=true", "admin")
    data = json.loads(raw)["data"]
    assert status == 200 and data["connected"] is False and data["previous_username"] is None
    for table in ("contacts", "threads", "messages", "inbox", "flows", "sends", "comment_claims"):
        assert env.store.q(f"SELECT 1 FROM {table}") == [], table
    dump = "\n".join(env.store._con.iterdump())
    assert not any(value in dump for value in ("500000", "500009", IG, APP_USER, "my.brand"))
    assert env.store.q("SELECT 1 FROM words") and not token_path(env.acc).exists()
    assert env.api("DELETE", "?erase=true", "admin")[0] == 200                   # a repeat is harmless


@pytest.mark.parametrize("query", ["", "?erase=false"])
def test_disconnecting_without_erase_keeps_the_people(served, query):
    connect(served)
    seed_contacts(served, 3)
    status, _, raw = served.api("DELETE", query, "admin")
    data = json.loads(raw)["data"]
    assert status == 200 and data["connected"] is False and data["previous_username"] == "my.brand"
    assert len(served.store.q("SELECT 1 FROM contacts")) == 3


def test_jobs_wait_while_no_account_is_connected(make):
    env = make()
    admin.word_add(env.store, make_spec(), now=env.clock())
    connect(env)
    env.engine.ingest(json.dumps(comment_env("гайд")).encode())
    env.engine.process_inbox()
    env.c.disconnect()
    env.drain()
    assert env.meta.graph.posts() == []
    assert env.store.q1("SELECT status FROM jobs")["status"] == "pending"
    connect(env)
    env.drain()
    assert env.meta.graph.posts()


# ------------------------------------------------------------------------------------------------ signed_request
def test_signed_request_accepts_either_app_secret_and_nothing_else():
    secrets = (SECRET, META_SECRET)
    for secret in secrets:
        assert parse_signed_request(signed(secret=secret), secrets)["user_id"] == APP_USER
    good = signed()
    signature, payload = good.split(".")
    for bad in (None, "", ".", good + ".x", signed(secret="other"), signed(algorithm="none"), "é." + payload,
                "." + payload, signature + "." + payload[:-2] + "AA", "!!!." + payload):
        assert parse_signed_request(bad, secrets) is None


def test_deauthorize_drops_the_connection_of_that_owner_only(make):
    env = make()
    connect(env)
    assert env.c.deauthorize(form(signed("555"))).status == 200
    assert env.c.deauthorize(form(signed(issued_at=int(env.clock()) - 3600))).status == 200      # before this login
    env.drain()
    assert env.c.status()["connected"]
    assert env.c.deauthorize(form(signed(issued_at=int(env.clock()) + 1))).status == 200
    assert env.c.status()["connected"]                       # the request only queues the work
    env.drain()
    assert env.c.grant is None and "meta_deauthorized" in alert_codes(env)
    assert env.c.deauthorize(form(signed(secret="wrong"))).status == 403


def seed_contacts(env, count):
    admin.word_add(env.store, make_spec(), now=env.clock())
    for i in range(count):
        env.engine.ingest(json.dumps(comment_env("гайд", cid=f"c{i}", user=str(500000 + i), media="m1")).encode())
    env.drain()


PERSONAL = ("contacts", "flows", "jobs", "sends", "comment_claims", "threads", "messages")


def test_deletion_of_a_contact_runs_as_a_job_and_reports_progress(make):
    env = make()
    connect(env)
    seed_contacts(env, 2)
    reply = env.c.data_deletion(form(signed("500000")))
    answer = json.loads(reply.body)
    code = answer["confirmation_code"]
    assert code.isalnum() and answer["url"] == f"{PUBLIC}/meta/deletion-status?code={code}"
    assert b"in progress" in env.c.deletion_status({"code": code}).body
    assert env.store.q1("SELECT 1 FROM contacts WHERE igsid='500000'")
    env.drain()
    page = env.c.deletion_status({"code": code})
    assert b"completed" in page.body and b"500000" not in page.body and page.content_type.startswith("text/plain")
    assert [r["igsid"] for r in env.store.q("SELECT igsid FROM contacts")] == ["500001"]
    dump = "\n".join(env.store._con.iterdump())
    assert "500000" not in dump and "500001" in dump
    assert json.loads(env.c.data_deletion(form(signed("500000"))).body) == answer       # a repeat changes nothing
    assert env.c.status()["connected"]


def bind_posts(env, *, bound_at):
    with env.store.tx() as c:
        c.execute("INSERT INTO media_home (media_id, word_id, checked_at) VALUES ('17900000000000001', NULL, ?)", (bound_at,))
        c.execute("INSERT INTO trigger_media (flow_id, trigger_id, since, media_id, bound_at, counts_from) "
                  "VALUES ('f', 't', 1, '17900000000000001', ?, 1)", (bound_at,))


@pytest.mark.parametrize("later, kept", [(-60, 0), (60, 1)])
def test_owner_deletion_leaves_the_posts_of_a_newer_login_alone(make, later, kept):
    env = make()
    connect(env)
    env.c._drop()
    env.clock.advance(DAY)
    connect(env)
    bind_posts(env, bound_at=env.clock() + later)
    env.c.data_deletion(form(signed(issued_at=int(env.clock()) - 3600)))
    env.drain()
    assert env.c.status()["connected"]
    assert len(env.store.q("SELECT 1 FROM trigger_media WHERE media_id IS NOT NULL")) == kept
    assert len(env.store.q("SELECT 1 FROM media_home WHERE media_id='17900000000000001'")) == kept


def test_owner_deletion_after_deauthorization_erases_everything_received(make):
    env = make()
    connect(env)
    seed_contacts(env, 60)                                   # more than one batch
    bind_posts(env, bound_at=env.clock())
    env.c.deauthorize(form(signed(issued_at=int(env.clock()) + 1)))
    env.drain()
    answer = json.loads(env.c.data_deletion(form(signed())).body)
    env.drain()
    assert b"completed" in env.c.deletion_status({"code": answer["confirmation_code"]}).body
    assert env.store.q("SELECT 1 FROM contacts") == env.store.q("SELECT 1 FROM inbox") == []
    assert env.store.q("SELECT 1 FROM media_home") == []
    row = env.store.q1("SELECT * FROM trigger_media")        # the flow stays and waits for the next post
    assert (row["since"], row["media_id"], row["bound_at"], row["counts_from"]) == (env.clock(), None, None, None)
    dump = "\n".join(env.store._con.iterdump())
    assert APP_USER not in dump and IG not in dump and "my.brand" not in dump and "500001" not in dump
    assert env.store.q("SELECT 1 FROM words")                # the operator's own content stays


def test_unknown_person_and_failures_are_reported_honestly(make, monkeypatch):
    env = make()
    connect(env)
    code = json.loads(env.c.data_deletion(form(signed("777"))).body)["confirmation_code"]
    env.drain()
    assert b"holds no data" in env.c.deletion_status({"code": code}).body

    def broken(*a, **k):
        raise RuntimeError("private detail")
    monkeypatch.setattr("dmtrigger.connection.erase_contact", broken)
    code = json.loads(env.c.data_deletion(form(signed("778"))).body)["confirmation_code"]
    for _ in range(12):
        env.drain()
        env.clock.advance(DAY)
    assert b"delayed" in env.c.deletion_status({"code": code}).body
    job = env.store.q1("SELECT params FROM jobs WHERE kind='meta_request' AND status='failed'")
    assert json.loads(job["params"]) == {"op": "data_deletion", "key": code}     # the id of the person is gone
    assert "meta_request_failed" in alert_codes(env)


@pytest.mark.parametrize("public_url", [PUBLIC, ""])
def test_forged_callbacks_do_not_flood_the_journal(make, caplog, public_url):
    env = make(public_url=public_url)
    caplog.clear()
    for _ in range(50):
        assert env.c.data_deletion(form(signed(secret="wrong"))).status == 403
        assert env.c.deauthorize(form(signed(secret="wrong"))).status == 403
    assert len(caplog.records) == 1
    env.clock.advance(61)
    env.c.deauthorize(form(signed(secret="wrong")))
    assert len(caplog.records) == 2 and "100" in caplog.records[1].getMessage()  # those since the first line


def test_deletion_status_rejects_unknown_codes(make):
    env = make()
    for code in ("", "x", "0" * 32, "<script>", "../" * 10):
        reply = env.c.deletion_status({"code": code})
        assert reply.status == 404 and b"script" not in reply.body


# ------------------------------------------------------------------------------------------------ HTTP
@pytest.fixture
def served(make):
    env = make()
    hook = make_server("127.0.0.1", 0, app_secret=env.sec.signing_secrets, verify_token="vt",
                       ingest=env.engine.ingest, wake=lambda: None, connection=env.c)
    control = api.make_server("127.0.0.1", 0, store=env.store, wake=lambda: None, clock=env.clock,
                              routes=connection_routes(env.c))
    servers = (hook, control)
    for srv in servers:
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def request(srv, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    env.hook = lambda *a, **k: request(hook, *a, **k)
    env.api = lambda method, path, scope, body=None: request(control, method, "/api/v1/connection" + path, body, headers={
        "Authorization": "Bearer " + create_token(env.store, scope, [scope], now=env.clock())["token"]})
    yield env
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def test_full_login_over_http(served):
    status, _, raw = served.api("GET", "", "read")
    assert status == 200 and json.loads(raw)["data"]["connected"] is False
    for method, path in (("POST", "/start"), ("POST", "/refresh"), ("DELETE", "")):
        assert served.api(method, path, "write")[0] == 403
    status, headers, raw = served.api("POST", "/start", "admin")
    assert status == 200 and headers["cache-control"] == "no-store"
    state = state_of(json.loads(raw)["data"]["authorize_url"])
    status, headers, _ = served.hook("GET", f"/connect/callback?code=auth-code&state={state}")
    assert status == 302 and headers["location"] == "/#/settings?connected=1"
    assert headers["referrer-policy"] == "no-referrer" and headers["cache-control"] == "no-store"
    status, _, raw = served.api("GET", "", "read")
    data = json.loads(raw)["data"]
    assert data["connected"] and set(data) == {"connected", "login", "username", "ig_user_id", "token_expires_at",
                                               "scopes", "webhook", "dry_run", "signature", "track_links", "app_configured", "problems",
                                               "previous_username"}
    assert not any(s in raw.decode() for s in SENSITIVE)
    status, _, raw = served.api("POST", "/refresh", "admin")
    assert status == 409 and json.loads(raw)["error"]["code"] == "token_too_new"
    status, _, raw = served.api("DELETE", "", "admin")
    assert status == 200 and json.loads(raw)["data"]["connected"] is False


def test_webhook_listener_serves_handshake_events_and_forms(served):
    status, _, raw = served.hook("GET", "/webhook?hub.mode=subscribe&hub.verify_token=vt&hub.challenge=42")
    assert (status, raw) == (200, b"42") and served.c.status()["webhook"]["verified_at"] == served.clock()
    body = json.dumps(comment_env("x")).encode()
    for secret, expected in ((SECRET, 200), (META_SECRET, 200), ("wrong", 401)):
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        assert served.hook("POST", "/webhook", body, {"X-Hub-Signature-256": signature})[0] == expected
    assert served.c.status()["webhook"]["last_event_at"] == served.clock()

    # the reverse proxy may or may not strip the public prefix
    for prefix in ("", "/hooks/ig"):
        status, headers, raw = served.hook("POST", prefix + "/meta/data-deletion", form(signed("777")))
        assert status == 200 and headers["content-type"] == "application/json"
        code = json.loads(raw)["confirmation_code"]
        assert served.hook("GET", f"{prefix}/meta/deletion-status?code={code}")[0] == 200
        assert served.hook("POST", prefix + "/meta/deauthorize", form(signed()))[0] == 200
    assert served.hook("POST", "/meta/deauthorize", form(signed(secret="wrong")))[0] == 403
    # only announced: Windows may drop the answer when the server closes over a body it has not read
    assert served.hook("POST", "/meta/deauthorize", b"", {"Content-Length": str(MAX_FORM + 1)})[0] == 413
    assert served.hook("GET", "/meta/deauthorize")[0] == 403
    assert served.hook("GET", "/connect/callback")[0] == 400


def test_unsigned_noise_is_explained_only_until_the_first_real_event(served):
    served.hook("POST", "/webhook", b"{}", {"X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert "webhook_bad_signature" in codes(served)
    served.engine.ingest(b"{}")
    assert "webhook_bad_signature" not in codes(served)


def test_start_needs_a_public_address(make):
    env = make(public_url="")
    assert "app_not_configured" in codes(env) and env.c.status()["app_configured"] is False
    with pytest.raises(ConnectError) as err:
        env.c.start(env.token_id)
    assert err.value.code == "app_not_configured"
    assert env.c.data_deletion(form(signed())).status == 503


def test_reprs_hide_tokens(make):
    env = make()
    connect(env)
    assert not any(s in repr(env.c.grant) + repr(env.sec) + repr(env.engine.graph) for s in SENSITIVE)
