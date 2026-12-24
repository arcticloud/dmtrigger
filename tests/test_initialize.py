"""`dmtrigger init`, the login setting and starting a service that is not connected yet."""
from __future__ import annotations

import json
import os
import stat

import pytest

from dmtrigger import cli
from dmtrigger.config import load_account, load_secrets
from dmtrigger.meta import Graph
from dmtrigger.config import Account, Secrets

SECRET = "a1b2C3D4a1b2C3D4a1b2"
CONFIG = "1200000000000001"
BASIC = ["--name", "mybrand", "--app-id", "100000000000001", "--public-url", "https://bot.example.com/hooks/ig/"]
FLAGS = [*BASIC, "--config-id", CONFIG]
OLD_APP = [*BASIC, "--login", "instagram"]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ("STATE_DIRECTORY", "RUNTIME_DIRECTORY", "CREDENTIALS_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)


def init(root, *flags):
    return cli.main(["init", "--dir", str(root), *flags])


@pytest.mark.parametrize("docker", [False, True])
@pytest.mark.parametrize("flags, login, host, permission", [
    (FLAGS, "unified", "https://graph.facebook.com", "instagram_manage_messages"),
    (OLD_APP, "instagram", "https://graph.instagram.com", "instagram_business_manage_messages")])
def test_flags_write_settings_the_server_accepts(tmp_path, capsys, docker, flags, login, host, permission):
    root = tmp_path / "ж бот"
    assert init(root, *flags, "--app-secret", SECRET, "--username", "@my.brand", *(["--docker"] if docker else [])) == 0
    account = load_account(root / "account.toml")
    assert (account.login, account.graph_host) == (login, host)
    assert account.config_id == (CONFIG if login == "unified" else "")
    assert (account.ig_user_id, account.username, account.graph_version) == ("", "my.brand", "v26.0")
    assert 'graph_version = "v26.0"' in (root / "account.toml").read_text(encoding="utf-8")
    assert account.public_url == "https://bot.example.com/hooks/ig" and account.dry_run is False
    assert account.listen_host == account.control.host == ("0.0.0.0" if docker else "127.0.0.1")
    assert docker or account.state_dir == root / "state"
    secrets = load_secrets(str(root / "credentials"), require_token=False)
    assert (secrets.access_token, secrets.app_secret) == ("", SECRET) and len(secrets.verify_token) >= 32
    if os.name != "nt":
        assert stat.S_IMODE((root / "credentials").stat().st_mode) == 0o700
        assert {stat.S_IMODE(p.stat().st_mode) for p in (root / "credentials").iterdir()} == {0o600}
    printed = capsys.readouterr().out
    for line in ("https://bot.example.com/hooks/ig/webhook", "/hooks/ig/connect/callback", "/hooks/ig/meta/deauthorize",
                 "/hooks/ig/meta/data-deletion", secrets.verify_token, permission):
        assert line in printed
    assert SECRET not in printed + (root / "account.toml").read_text(encoding="utf-8")


def test_questions_repeat_until_the_answer_is_valid(tmp_path, monkeypatch, capsys):
    from dmtrigger import initialize
    answers = iter(["My Brand", "mybrand", "", "abc", "100000000000001", "12", CONFIG, "http://bot.example.com",
                    "https://bot.example.com"])
    args = cli.argparse.Namespace(dir=str(tmp_path), name=None, username=None, app_id=None, app_secret=None,
                                  app_secret_file=None, public_url=None, panel_url=None, dry_run=True, docker=False,
                                  force=False)
    assert initialize.run(args, ask=lambda _: next(answers), ask_secret=lambda _: SECRET) == 0
    account = load_account(tmp_path / "account.toml")
    assert (account.name, account.username, account.dry_run) == ("mybrand", "", True)


def test_existing_settings_are_not_overwritten_without_force(tmp_path, capsys):
    assert init(tmp_path, *FLAGS, "--app-secret", SECRET) == 0
    (tmp_path / "credentials" / "access_token").write_text("kept", encoding="utf-8")
    before = (tmp_path / "account.toml").read_bytes()
    assert init(tmp_path, *FLAGS, "--app-secret", SECRET) == 1
    assert (tmp_path / "account.toml").read_bytes() == before
    assert init(tmp_path, *FLAGS, "--app-secret", SECRET, "--force") == 0
    assert (tmp_path / "credentials" / "access_token").read_text(encoding="utf-8") == "kept"


@pytest.mark.parametrize("flags", [
    ["--public-url", "https://user:pw@bot.example.com"], ["--public-url", "https://bot.example.com/?x=1"],
    ["--public-url", 'https://bot.example.com/"\nlogin="facebook'], ["--name", 'x"\n'], ["--username", 'a"b'],
    ["--app-id", "12"], ["--panel-url", "javascript:alert(1)"], ["--config-id", "12"], ["--login", "instagram"],
])
def test_bad_values_write_nothing(tmp_path, flags):
    assert init(tmp_path / "new", *FLAGS, "--app-secret", SECRET, *flags) == 1
    assert not (tmp_path / "new").exists()


# ---- account.toml ----
BASE = 'name = "a"\napp_id = "100000000000001"\n'
FACEBOOK = BASE + 'username = "x"\nig_user_id = "17841411111111111"\n'


def load(tmp_path, text):
    path = tmp_path / "account.toml"
    path.write_text(text, encoding="utf-8")
    return load_account(path)


def test_login_defaults_and_hosts(tmp_path):
    assert load(tmp_path, FACEBOOK).login == "facebook"
    assert load(tmp_path, FACEBOOK + 'graph_host = "https://graph.instagram.com"\n').login == "instagram"
    assert load(tmp_path, BASE + 'login = "instagram"\n').graph_host == "https://graph.instagram.com"
    account = load(tmp_path, BASE + f'login = "unified"\nconfig_id = "{CONFIG}"\n')
    assert (account.graph_host, account.config_id, account.ig_user_id) == ("https://graph.facebook.com", CONFIG, "")
    for bad in (BASE, BASE + 'login = "tiktok"\n', BASE + 'login = "unified"\n',
                BASE + 'login = "unified"\nconfig_id = "x"\n', FACEBOOK + f'config_id = "{CONFIG}"\n',
                BASE + f'login = "unified"\nconfig_id = "{CONFIG}"\ngraph_host = "https://graph.instagram.com"\n', BASE + 'login = "instagram"\nig_user_id = "x"\n',
                FACEBOOK + 'login = "instagram"\ngraph_host = "https://graph.facebook.com"\n',
                FACEBOOK + 'public_url = "http://bot.example.com"\n'):
        with pytest.raises((KeyError, ValueError)):
            load(tmp_path, bad)


def test_the_repository_accounts_still_load():
    from pathlib import Path
    for path in Path(__file__).parents[1].glob("accounts/*/account.toml"):
        account = load_account(path)
        login = "unified" if "login =" in path.read_text(encoding="utf-8") else "facebook"
        assert (account.login, account.graph_host) == (login, "https://graph.facebook.com")


def test_only_instagram_login_may_start_without_a_token(tmp_path):
    for name in ("app_secret", "verify_token"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        load_secrets(str(tmp_path))
    assert load_secrets(str(tmp_path), require_token=False).access_token == ""


# ---- Graph calls per login ----
@pytest.mark.parametrize("login, host, health", [
    ("facebook", "https://graph.facebook.com", "/17841411111111111?fields=id"),
    ("unified", "https://graph.facebook.com", "/17841411111111111?fields=id"),
    ("instagram", "https://graph.instagram.com", "/me?fields=user_id"),
])
def test_graph_uses_the_host_and_nodes_of_the_login(login, host, health):
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url))
        return 200, {}, b"{}"
    ig = "17841411111111111"
    graph = Graph(Account("a", "u", ig, "1", login=login, graph_host=host), Secrets("tok", "s", "v"), transport)
    graph.token_health()
    graph.dm_text("7", "x")
    graph.private_reply_button("c", "x", "b", "p")
    graph.comment_reply("c", "x")
    graph.recent_media(5)
    graph.media_comments("m")
    graph.follows_us("7")
    base = host + "/v24.0"
    assert calls == [
        ("GET", base + health), ("POST", f"{base}/{ig}/messages"), ("POST", f"{base}/{ig}/messages"),
        ("POST", base + "/c/replies"), ("GET", f"{base}/{ig}/media?fields=id%2Ctimestamp&limit=5"),
        ("GET", base + "/m/comments?fields=id%2Ctext%2Ctimestamp%2Cfrom&limit=50"),
        ("GET", base + "/7?fields=username%2Cis_user_follow_business")]
    graph.use("", "")
    assert graph.dm_text("7", "x").outcome == "retry" and len(calls) == 7


@pytest.mark.parametrize("flags, expires, address", [
    (FLAGS, None, "https://graph.facebook.com/v26.0/17841411111111111?fields=id"),
    (OLD_APP, 2, "https://graph.instagram.com/v26.0/me?fields=user_id")])
def test_check_meta_uses_the_connected_token(tmp_path, monkeypatch, capsys, flags, expires, address):
    assert init(tmp_path, *flags, "--app-secret", SECRET) == 0
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "connection.json").write_text(json.dumps({
        "access_token": "stored", "ig_user_id": "17841411111111111", "username": "u", "user_ids": [], "scopes": [],
        "issued_at": 1, "expires_at": expires, "connected_at": 1, "subscribed_at": None,
        **({} if flags is OLD_APP else {"login": "unified"})}), encoding="utf-8")
    seen = []

    def transport(method, url, headers, body):
        seen.append((url, headers["Authorization"]))
        return 200, {}, b"{}"
    monkeypatch.setattr("dmtrigger.meta.urllib_transport", transport)
    assert cli.main(["check-meta", "--account", str(tmp_path / "account.toml"),
                     "--secrets", str(tmp_path / "credentials")]) == 0
    assert seen == [(address, "Bearer stored")]


# ---- dmtrigger serve ----
def test_service_starts_without_a_token_and_works_after_connecting(tmp_path, monkeypatch):
    import test_control_service as service
    from test_connection import OAuthMeta, state_of
    from conftest import comment_env
    import hashlib
    import hmac
    import time

    original = service._write_fixture

    def fixture(*args, **kwargs):
        paths = original(*args, **kwargs)
        text = paths.account_path.read_text(encoding="utf-8").replace('ig_user_id = "17841411111111111"\n', "")
        text = text.replace("listen_port", 'login = "instagram"\npublic_url = "https://bot.example.com"\nlisten_port', 1)
        paths.account_path.write_text(text, encoding="utf-8")
        (paths.secrets_dir / "access_token").unlink()
        return paths
    monkeypatch.setattr(service, "_write_fixture", fixture)
    meta = OAuthMeta()
    meta.username = "fixture.ai"
    monkeypatch.setattr("dmtrigger.connection.urllib_transport", meta)

    with service._running_service(tmp_path, monkeypatch) as fx:
        auth = {"Authorization": "Bearer " + fx.admin_token}

        def call(method, path, headers=auth):
            status, _, data = service._request(fx.control_port, method, "/api/v1/connection" + path, headers=headers)
            return status, json.loads(data)
        status, body = call("GET", "")
        assert status == 200 and body["data"]["connected"] is False
        assert "not_connected" in [p["code"] for p in body["data"]["problems"]]
        assert call("POST", "/start", {"Authorization": "Bearer " + fx.read_token})[0] == 403
        url = call("POST", "/start")[1]["data"]["authorize_url"]
        status, headers, _ = service._request(fx.listen_port, "GET",
                                              f"/connect/callback?code=auth-code&state={state_of(url)}")
        assert (status, headers["location"]) == (302, "/#/settings?connected=1")
        data = call("GET", "")[1]["data"]
        assert (data["connected"], data["ig_user_id"], data["username"]) == (True, "17841411111111111", "fixture.ai")

        event = json.dumps(comment_env("hello")).encode()
        signature = "sha256=" + hmac.new(b"fixture-app-secret", event, hashlib.sha256).hexdigest()
        assert service._request(fx.listen_port, "POST", "/webhook", body=event,
                                headers={"X-Hub-Signature-256": signature})[0] == 200
        store, deadline = fx.stores[-1], time.monotonic() + 10
        while time.monotonic() < deadline and not store.q1("SELECT 1 FROM inbox WHERE processed_at IS NOT NULL"):
            time.sleep(0.05)
        assert store.q1("SELECT 1 FROM inbox WHERE processed_at IS NOT NULL")
        assert call("DELETE", "")[1]["data"]["connected"] is False
