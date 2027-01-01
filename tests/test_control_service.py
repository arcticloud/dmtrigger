"""Control listener configuration, startup, isolation and shutdown.

The end-to-end test runs the real CLI over loopback with a synthetic account
fixture, temporary SQLite files and fake local credentials. Platform-specific
Unix-socket admin registration and signal registration are replaced by test
doubles so the same suite runs on Windows and Linux.
"""
from __future__ import annotations

import contextlib
import hmac
import http.client
import json
import os
import signal as signal_module
import socket
import socketserver
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import comment_env, dm_env, postback_env
from dmtrigger import admin, ai_answers, api_contacts, cli, knowledge
from dmtrigger.api_tokens import create_token
from dmtrigger.config import Control, load_account
from dmtrigger.store import Store


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _free_ports(count: int) -> list[int]:
    ports: list[int] = []
    while len(ports) < count:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in ports:
            ports.append(port)
    return ports


def _request(port: int, method: str, target: str, *, headers=None, body=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, target, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        response_headers = {k.lower(): v for k, v in response.getheaders()}
        return response.status, response_headers, data
    finally:
        conn.close()


def _json_body(data: bytes):
    return json.loads(data.decode("utf-8"))


def _clean_env(monkeypatch) -> None:
    for name in ("STATE_DIRECTORY", "RUNTIME_DIRECTORY", "CREDENTIALS_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)


def _account_text(
    *,
    listen_port: int = 8701,
    control_block: str = "",
    state_dir: Path | None = None,
    runtime_dir: Path | None = None,
) -> str:
    lines = [
        'name = "fixture"',
        'username = "fixture.ai"',
        'ig_user_id = "17841411111111111"',
        'app_id = "4000000000000001"',
        f"listen_port = {listen_port}",
        "dry_run = true",
    ]
    if state_dir is not None:
        lines.append(f"state_dir = {json.dumps(state_dir.as_posix())}")
    if runtime_dir is not None:
        lines.append(f"runtime_dir = {json.dumps(runtime_dir.as_posix())}")
    lines.extend(
        [
            "",
            "[limits]",
            "sends_min_gap_s = 0",
            "reconcile_every_s = 0",
            control_block,
        ]
    )
    return "\n".join(lines) + "\n"


def _write_account(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "account.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _write_fixture(tmp_path: Path, *, listen_port: int, control_port: int | None) -> SimpleNamespace:
    account_dir = tmp_path / "account"
    account_dir.mkdir()
    state_dir = tmp_path / "state"
    runtime_dir = tmp_path / "runtime"
    state_dir.mkdir()
    runtime_dir.mkdir()
    ui_dir = account_dir / "ui"
    ui_dir.mkdir()
    (ui_dir / "index.html").write_text("<!doctype html><title>fixture</title>", encoding="utf-8")
    (ui_dir / "app.js").write_text("console.log('fixture');", encoding="utf-8")
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "access_token").write_text("EAAfixture-access-token", encoding="utf-8")
    (secrets_dir / "app_secret").write_text("fixture-app-secret", encoding="utf-8")
    (secrets_dir / "verify_token").write_text("fixture-verify-token", encoding="utf-8")

    control_block = ""
    if control_port is not None:
        control_block = "\n".join(
            [
                "[control]",
                f"port = {control_port}",
                'host = "127.0.0.1"',
                'origins = ["https://app.example"]',
                'static_dir = "ui"',
            ]
        )
    text = _account_text(
        listen_port=listen_port,
        control_block=control_block,
        state_dir=state_dir,
        runtime_dir=runtime_dir,
    )
    account_path = _write_account(account_dir, text)
    return SimpleNamespace(
        account_path=account_path,
        secrets_dir=secrets_dir,
        state_dir=state_dir,
        runtime_dir=runtime_dir,
        ui_dir=ui_dir,
    )


def _seed_tokens(db_path: Path) -> tuple[str, str]:
    store = Store(db_path)
    try:
        now = time.time()
        admin_token = admin.dispatch(
            store,
            {"cmd": "token.create", "name": "fixture-admin", "scopes": ["admin"]},
            now=now,
        )["token"]
        read_token = admin.dispatch(
            store,
            {"cmd": "token.create", "name": "fixture-read", "scopes": ["read"]},
            now=now,
        )["token"]
    finally:
        store.close()
    return admin_token, read_token


@contextlib.contextmanager
def _running_service(tmp_path: Path, monkeypatch, *, real_admin: bool = False,
                     spa_dir: Path | None = None):
    _clean_env(monkeypatch)
    listen_port, control_port = _free_ports(2)
    paths = _write_fixture(tmp_path, listen_port=listen_port, control_port=control_port)
    if spa_dir is not None:
        path = paths.account_path
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('static_dir = "ui"',
                                     "static_dir = " + json.dumps(spa_dir.as_posix())), encoding="utf-8")
    admin_token, read_token = _seed_tokens(paths.state_dir / "dmtrigger.db")

    stores = []

    class TrackingStore(Store):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed = False
            stores.append(self)

        def close(self):
            self.closed = True
            super().close()

    monkeypatch.setattr(cli, "Store", TrackingStore)

    handlers: dict[int, object] = {}

    def fake_signal(signum, handler):
        handlers[signum] = handler

    monkeypatch.setattr(
        cli,
        "signal",
        SimpleNamespace(
            SIGTERM=signal_module.SIGTERM,
            SIGINT=signal_module.SIGINT,
            signal=fake_signal,
        ),
    )
    admin_calls = []

    if not real_admin:
        def fake_admin_serve(path, db, clock, on_change, *, tell):
            admin_calls.append({"path": path, "db": db, "clock": clock, "on_change": on_change})

        monkeypatch.setattr(cli.admin, "serve", fake_admin_serve)

    result: dict[str, object] = {}

    def run():
        try:
            result["rc"] = cli.cmd_serve(
                SimpleNamespace(account=str(paths.account_path), secrets=str(paths.secrets_dir))
            )
        except BaseException as exc:  # surfaced to the test thread
            result["error"] = exc

    thread = threading.Thread(target=run, name="fixture-serve", daemon=True)
    thread.start()

    class Fixture:
        pass

    fixture = Fixture()
    fixture.listen_port = listen_port
    fixture.control_port = control_port
    fixture.paths = paths
    fixture.admin_token = admin_token
    fixture.read_token = read_token
    fixture.handlers = handlers
    fixture.admin_calls = admin_calls
    fixture.stores = stores
    fixture.thread = thread
    fixture.result = result

    def stop():
        if thread.is_alive():
            handler = handlers.get(signal_module.SIGTERM) or handlers.get(signal_module.SIGINT)
            if handler is not None:
                handler(signal_module.SIGTERM, None)
        thread.join(timeout=10)
        if thread.is_alive():
            raise AssertionError("cmd_serve did not shut down")
        if "error" in result:
            raise result["error"]
        assert result.get("rc") == 0

    fixture.stop = stop

    ready = False
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and thread.is_alive():
        try:
            status, _, data = _request(control_port, "GET", "/health", timeout=0.25)
            if status == 200 and _json_body(data) == {"ok": True}:
                ready = True
                break
        except OSError:
            pass
        time.sleep(0.05)

    if not ready:
        if "error" in result:
            stop()
        else:
            handler = handlers.get(signal_module.SIGTERM)
            if handler is not None:
                handler(signal_module.SIGTERM, None)
            thread.join(timeout=10)
        if "error" in result:
            raise result["error"]
        raise AssertionError("control listener did not become ready")

    try:
        yield fixture
    finally:
        stop()


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_control_absent_keeps_legacy_account_defaults(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    path = _write_account(tmp_path, _account_text(listen_port=8711))
    acc = load_account(path)
    assert acc.control is None
    assert acc.listen_port == 8711


def test_control_defaults_and_relative_static_dir(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    path = _write_account(
        tmp_path,
        _account_text(
            listen_port=8711,
            control_block='\n[control]\nport = 9100\nstatic_dir = "ui/dist"\n',
        ),
    )
    acc = load_account(path)
    assert acc.control == Control(
        port=9100,
        host="127.0.0.1",
        origins=(),
        static_dir=(tmp_path / "ui" / "dist").resolve(strict=False),
    )


def test_control_full_config_with_origins_and_absolute_static_dir(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    absolute_ui = (tmp_path / "absolute-ui").resolve(strict=False)
    origins = ["https://app.example", "http://127.0.0.1:3000", "http://[::1]:8080"]
    control_block = "\n".join(
        [
            "",
            "[control]",
            "port = 9200",
            'host = "127.0.0.2"',
            "origins = " + json.dumps(origins),
            "static_dir = " + json.dumps(absolute_ui.as_posix()),
        ]
    )
    path = _write_account(tmp_path, _account_text(listen_port=8711, control_block=control_block))
    acc = load_account(path)
    assert acc.control is not None
    assert acc.control.port == 9200
    assert acc.control.host == "127.0.0.2"
    assert acc.control.origins == tuple(origins)
    assert acc.control.static_dir == absolute_ui


@pytest.mark.parametrize(
    "control_block",
    [
        "\n[control]\nhost = \"127.0.0.1\"\n",
        "\n[control]\nport = true\n",
        "\n[control]\nport = 9100.0\n",
        "\n[control]\nport = \"9100\"\n",
        "\n[control]\nport = 0\n",
        "\n[control]\nport = 65536\n",
        "\n[control]\nport = 8711\n",
        "\n[control]\nport = 9100\nhost = \"\"\n",
        "\n[control]\nport = 9100\nhost = \"bad host\"\n",
        "\n[control]\nport = 9100\nunknown = 1\n",
    ],
)
def test_invalid_control_table_rejected(tmp_path, monkeypatch, control_block):
    _clean_env(monkeypatch)
    path = _write_account(tmp_path, _account_text(listen_port=8711, control_block=control_block))
    with pytest.raises(ValueError):
        load_account(path)


def test_control_must_be_table(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    text = _account_text(listen_port=8711).replace(
        "dry_run = true\n", 'dry_run = true\ncontrol = "bad"\n'
    )
    path = _write_account(tmp_path, text)
    with pytest.raises(ValueError):
        load_account(path)


@pytest.mark.parametrize(
    "origin",
    [
        "https://*.example",
        "https://user:pass@app.example",
        "https://user@app.example",
        "https://app.example/path",
        "https://app.example/",
        "https://app.example?query=1",
        "https://app.example?",
        "https://app.example#fragment",
        "https://app.example#",
        "ftp://app.example",
        "https://",
        "https://app.example:",
        "https://app.example:99999",
        "https://app.example\\evil",
        "https://app .example",
    ],
)
def test_invalid_control_origins_rejected(tmp_path, monkeypatch, origin):
    _clean_env(monkeypatch)
    control_block = "\n".join(
        [
            "",
            "[control]",
            "port = 9100",
            "origins = " + json.dumps([origin]),
        ]
    )
    path = _write_account(tmp_path, _account_text(listen_port=8711, control_block=control_block))
    with pytest.raises(ValueError):
        load_account(path)


@pytest.mark.parametrize(
    "static_line",
    [
        "static_dir = 5",
        "static_dir = \"\"",
    ],
)
def test_invalid_control_static_dir_rejected(tmp_path, monkeypatch, static_line):
    _clean_env(monkeypatch)
    control_block = "\n".join(["", "[control]", "port = 9100", static_line])
    path = _write_account(tmp_path, _account_text(listen_port=8711, control_block=control_block))
    with pytest.raises(ValueError):
        load_account(path)


def test_control_origins_must_be_list(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    control_block = '\n[control]\nport = 9100\norigins = "https://app.example"\n'
    path = _write_account(tmp_path, _account_text(listen_port=8711, control_block=control_block))
    with pytest.raises(ValueError):
        load_account(path)


@pytest.mark.parametrize("path", sorted((Path(__file__).resolve().parents[1] / "accounts").glob("*/account.toml")),
                         ids=lambda path: path.parent.name)
def test_account_configs_in_the_repository_load(path, monkeypatch):
    _clean_env(monkeypatch)
    acc = load_account(path)
    assert acc.name == path.parent.name


# ---------------------------------------------------------------------------
# Real loopback service
# ---------------------------------------------------------------------------


def test_the_running_service_makes_keys_for_chosen_accounts(tmp_path, monkeypatch):
    write, shared = _write_fixture, []

    def with_a_list(*args, **kwargs):
        paths = write(*args, **kwargs)
        text = paths.account_path.read_text(encoding="utf-8")
        paths.account_path.write_text(
            'panel_url = "https://bot.example.com/shop"\n' + text
            + '\n[panel]\naccounts = [{name = "TG", url = "https://bot.example.com/tg"}]\n', encoding="utf-8")
        store = Store(paths.state_dir / "dmtrigger.db")
        shared.append(create_token(store, "shared", ["admin"], now=time.time(), shared=True)["token"])
        store.close()
        return paths

    monkeypatch.setitem(globals(), "_write_fixture", with_a_list)
    with _running_service(tmp_path, monkeypatch) as fx:
        body = {"name": "x", "scopes": ["read"], "shared": True, "accounts": ["https://bot.example.com/tg"]}
        status, _, data = _request(fx.control_port, "POST", "/api/v1/tokens", body=json.dumps(body).encode(),
                                   headers={"Authorization": "Bearer " + shared[0], "Content-Type": "application/json"})
        assert status == 201, data
        assert _json_body(data)["data"]["record"]["accounts"] == ["https://bot.example.com/tg",
                                                                   "https://bot.example.com/shop"]


def test_control_service_loopback_health_auth_routes_spa_and_webhook_isolation(tmp_path, monkeypatch):
    with _running_service(tmp_path, monkeypatch) as fx:
        admin_headers = {"Authorization": "Bearer " + fx.admin_token}
        read_headers = {"Authorization": "Bearer " + fx.read_token}

        # The fixture used fake credentials and a Unix-admin test double.
        assert len(fx.admin_calls) == 1
        assert fx.admin_calls[0]["path"] == fx.paths.runtime_dir / "admin.sock"
        assert callable(fx.admin_calls[0]["on_change"])

        # Public control health is JSON; the Meta listener health stays plain.
        status, headers, data = _request(fx.control_port, "GET", "/health")
        assert status == 200
        assert headers["content-type"] == "application/json; charset=utf-8"
        assert _json_body(data) == {"ok": True}

        status, headers, data = _request(fx.listen_port, "GET", "/health")
        assert status == 200
        assert headers["content-type"].startswith("text/plain")
        assert data == b"ok"

        # Control routes are not exposed on the signed webhook listener, while
        # Meta's verification handshake still works there.
        for target in (
            "/",
            "/api/v1/contacts",
            "/api/v1/flows",
            "/api/v1/sequences",
            "/api/v1/analytics/overview",
            "/api/v1/events/stream",
            "/api/v1/inbox/threads",
            "/api/v1/tokens",
        ):
            status, _, _ = _request(fx.listen_port, "GET", target)
            assert status == 403, target
        status, _, data = _request(
            fx.listen_port,
            "GET",
            "/?hub.mode=subscribe&hub.verify_token=fixture-verify-token&hub.challenge=12345",
        )
        assert status == 200 and data == b"12345"

        # Configured origins receive exact CORS headers; other origins do not.
        status, headers, _ = _request(
            fx.control_port, "GET", "/health", headers={"Origin": "https://app.example"}
        )
        assert status == 200
        assert headers.get("access-control-allow-origin") == "https://app.example"
        status, headers, _ = _request(
            fx.control_port, "GET", "/health", headers={"Origin": "https://evil.example"}
        )
        assert status == 200
        assert "access-control-allow-origin" not in headers

        # Relative static_dir resolves against the account TOML directory.
        index = b"<!doctype html><title>fixture</title>"
        for target in ("/", "/contacts/123"):
            status, headers, data = _request(fx.control_port, "GET", target)
            assert status == 200
            assert headers["content-type"].startswith("text/html")
            assert data == index
        status, headers, data = _request(fx.control_port, "GET", "/app.js")
        assert status == 200
        assert headers["content-type"].startswith("application/javascript")
        assert data == b"console.log('fixture');"
        status, headers, data = _request(fx.control_port, "GET", "/missing.js")
        assert status == 404 and data != index
        status, headers, data = _request(fx.control_port, "GET", "/api/v1/not-a-route")
        assert status == 404
        assert headers["content-type"] == "application/json; charset=utf-8"
        assert _json_body(data)["error"]["code"] == "not_found"

        # Admin token routes require an authenticated admin-scoped token.
        status, headers, data = _request(fx.control_port, "GET", "/api/v1/tokens")
        assert status == 401
        assert _json_body(data)["error"]["code"] == "unauthorized"
        status, _, data = _request(
            fx.control_port, "GET", "/api/v1/tokens", headers=read_headers
        )
        assert status == 403
        assert _json_body(data)["error"]["code"] == "forbidden"
        status, _, data = _request(
            fx.control_port, "GET", "/api/v1/tokens", headers=admin_headers
        )
        assert status == 200
        records = _json_body(data)["data"]
        assert {record["name"] for record in records} >= {"fixture-admin", "fixture-read"}

        status, _, data = _request(
            fx.control_port,
            "POST",
            "/api/v1/tokens",
            headers={**admin_headers, "Content-Type": "application/json"},
            body=json.dumps({"name": "via-api", "scopes": ["read"]}).encode("utf-8"),
        )
        assert status == 201
        created = _json_body(data)["data"]
        assert created["record"]["name"] == "via-api"
        assert isinstance(created["token"], str) and created["token"]

        # Protected analytics, contacts, registry, health and metrics routes.
        for target in (
            "/api/v1/analytics/overview",
            "/api/v1/contacts",
            "/api/v1/flows",
            "/api/v1/sequences",
            "/api/v1/tags",
            "/api/v1/health",
            "/metrics",
        ):
            status, _, data = _request(fx.control_port, "GET", target)
            assert status == 401, target
            assert _json_body(data)["error"]["code"] == "unauthorized"
            status, _, data = _request(
                fx.control_port, "GET", target, headers=read_headers
            )
            assert status == 200, target
            if target != "/metrics":
                assert _json_body(data)["ok"] is True


@pytest.mark.parametrize("outcome", ["ok", "unconfirmed", "takeover", "expired"])
def test_comment_graph_delivers_and_resumes_from_a_webhook_button(tmp_path, monkeypatch, outcome):
    sent = []

    class RecordingDryGraph(cli.DryGraph):
        def _call(self, method, path, *, params=None, body=None):
            if method == "POST":
                sent.append((path, body))
                if outcome == "unconfirmed" and "comment_id" in body.get("recipient", {}):
                    return cli.Result(outcome)
            return super()._call(method, path, params=params, body=body)

    monkeypatch.setattr(cli, "DryGraph", RecordingDryGraph)
    with _running_service(tmp_path, monkeypatch) as fx:
        auth = {"Authorization": "Bearer " + fx.admin_token, "Content-Type": "application/json"}

        def control(method, path, expected=200, payload=None):
            body = json.dumps(payload).encode() if payload is not None else None
            status, _, result = _request(fx.control_port, method, "/api/v1" + path, headers=auth, body=body)
            assert status == expected, result
            return _json_body(result)["data"]

        def webhook(event):
            body = json.dumps(event).encode()
            signature = hmac.digest(b"fixture-app-secret", body, "sha256").hex()
            status, _, _ = _request(fx.listen_port, "POST", "/", body=body,
                                    headers={"X-Hub-Signature-256": "sha256=" + signature})
            assert status == 200

        example = Path(__file__).resolve().parents[1] / "examples" / "flows" / "gaid.json"
        spec = json.loads(example.read_text(encoding="utf-8"))
        for node in spec["nodes"].values():
            if node["type"] == "delay":
                node["seconds"] = 0
        control("POST", "/flows", 201, spec)
        control("POST", "/flows/gaid/publish", 201)
        cid, comment = "991002", "1234567890"
        webhook(comment_env("\u0433\u0430\u0439\u0434", cid=comment, user=cid, at=int(time.time())))
        deadline = time.monotonic() + 20
        while len(sent) < 2:
            assert time.monotonic() < deadline, control("GET", "/runs?flow_id=gaid")
            time.sleep(0.05)
        assert sent[0][1]["recipient"] == {"comment_id": comment}
        assert sent[1][0] == comment + "/replies"
        button = sent[0][1]["message"]["attachment"]["payload"]["buttons"][0]
        if outcome in ("takeover", "expired"):
            thread = control("GET", "/inbox/threads")[0]
            thread_path = f"/inbox/threads/{thread['id']}"
            if outcome == "takeover":
                control("POST", thread_path + "/pause")
            press_at = time.time() - (86401 if outcome == "expired" else 0)
            webhook(postback_env(button["payload"], user=cid, mid="blocked-press", ts=int(press_at * 1000)))
            expires = time.monotonic() + 20
            while fx.stores[0].q1("SELECT 1 FROM inbox WHERE processed_at IS NULL"):
                assert time.monotonic() < expires
                time.sleep(0.05)
            expected = "paused" if outcome == "takeover" else "waiting"
            assert control("GET", "/runs?flow_id=gaid")[0]["state"] == expected
            assert len(sent) == 2
            if outcome == "takeover":
                control("POST", thread_path + "/resume")
        click = postback_env(button["payload"], user=cid, ts=int(time.time() * 1000))
        webhook(click)
        webhook(click)
        deadline = time.monotonic() + 20
        while not control("GET", "/runs?flow_id=gaid&state=done"):
            assert time.monotonic() < deadline, control("GET", "/runs?flow_id=gaid")
            time.sleep(0.05)
        assert len(sent) == 3
        assert sent[2][1]["recipient"] == {"id": cid}
        assert sent[2][1]["message"]["attachment"]["payload"]["buttons"][0]["type"] == "web_url"
        assert fx.stores[0].q1("SELECT flow_id FROM comment_claims WHERE comment_id=?", (comment,))[0] is None
        if outcome == "unconfirmed":
            assert fx.stores[0].q1("SELECT status FROM jobs WHERE kind='send_private'")[0] == "unconfirmed"


@pytest.mark.parametrize("built_spa", [False, True], ids=["fixture-ui", "built-spa"])
def test_publish_and_reply_through_the_running_service(tmp_path, monkeypatch, built_spa):
    from dmtrigger import actions

    requests = []

    def fake_http(client, job, *, dry_run):
        requests.append(json.loads(job["params"])["body"])
        return {"data": {"tier": "gold"}}

    monkeypatch.setattr(actions, "fetch_http", fake_http)
    dist = Path(__file__).resolve().parents[1] / "webui" / "dist" if built_spa else None
    if dist is not None and not (dist / "index.html").is_file():
        pytest.skip("build webui before running the built SPA integration test")
    with _running_service(tmp_path, monkeypatch, spa_dir=dist) as fx:
        auth = {"Authorization": "Bearer " + fx.admin_token}

        def api(method, path, expected=200, *, payload=None, headers=None):
            request_headers = {**auth, **(headers or {})}
            body = None
            if payload is not None:
                request_headers["Content-Type"] = "application/json"
                body = json.dumps(payload).encode("utf-8")
            status, _, data = _request(
                fx.control_port, method, "/api/v1" + path, headers=request_headers, body=body,
            )
            document = _json_body(data)
            assert status == expected, document
            return document["data"]

        example = Path(__file__).resolve().parents[1] / "examples" / "flows" / "gaid.json"
        spec = json.loads(example.read_text(encoding="utf-8"))
        draft = api("POST", "/flows", 201, payload=spec)
        flow_path = "/flows/" + draft["id"]
        published = api("POST", flow_path + "/publish", 201)
        assert api("GET", flow_path)["active_version"] == published["version"] == 1
        inputs = {
            "contact": {"username": "fixture"},
            "event": {"type": "comment"},
            "presses": ["get"],
        }
        simulation = api("POST", flow_path + "/simulate", payload=inputs)
        assert simulation["state"] == "done"
        assert [m["delivery"] for m in simulation["messages"]] == [
            "private_reply", "comment_reply", "dm",
        ]
        assert api("POST", "/flows/simulate", payload={"spec": spec, "inputs": inputs}) == simulation
        assert not fx.stores[0].q("SELECT id FROM jobs")
        api("POST", "/flows", 201, payload={
            "schema": 1, "id": "hello", "name": "Hello", "entry": "start",
            "triggers": [{"id": "keyword", "type": "dm_keyword", "match": {"equals": ["hello"]}}],
            "nodes": {"start": {"type": "start", "next": "end"}, "end": {"type": "end"}},
        })
        api("POST", "/flows/hello/publish", 201)

        contact_id = "991001"
        inbound = json.dumps(dm_env("Hello", user=contact_id, ts=int(time.time() * 1000))).encode()
        signature = hmac.digest(b"fixture-app-secret", inbound, "sha256").hex()
        status, _, _ = _request(
            fx.listen_port, "POST", "/", body=inbound,
            headers={"X-Hub-Signature-256": "sha256=" + signature},
        )
        assert status == 200

        deadline = time.monotonic() + 20
        while not (threads := api("GET", "/inbox/threads")):
            assert time.monotonic() < deadline, "webhook did not create a thread"
            time.sleep(0.05)
        assert api("GET", "/contacts/" + contact_id)["id"] == contact_id
        thread_path = f"/inbox/threads/{threads[0]['id']}"
        assert api("GET", thread_path + "/messages")[0]["text"] == "Hello"
        while True:
            runs = api("GET", f"/runs?flow_id=hello&contact_id={contact_id}&state=done")
            if runs:
                assert runs[0]["steps"] == 2
                assert api("GET", f"/runs/{runs[0]['id']}") == runs[0]
                break
            assert time.monotonic() < deadline, "published graph did not run"
            time.sleep(0.05)
        api("POST", thread_path + "/pause")

        reply_path = thread_path + "/messages"
        reply_headers = {"Idempotency-Key": "service-e2e-reply"}
        reply = api("POST", reply_path, 202, payload={"text": "Hi"}, headers=reply_headers)
        repeated = api("POST", reply_path, 202, payload={"text": "Hi"}, headers=reply_headers)
        assert reply["id"] == repeated["id"]
        deadline = time.monotonic() + 20
        while True:
            outbound = [m for m in api("GET", reply_path) if m["direction"] == "out"]
            assert len(outbound) == 1
            if outbound[0]["status"] == "delivered":
                break
            assert time.monotonic() < deadline, outbound
            time.sleep(0.05)
        api("POST", thread_path + "/resume")
        assert api("GET", "/analytics/overview")["delivered"] == 1
        stream = http.client.HTTPConnection("127.0.0.1", fx.control_port, timeout=5)
        try:
            stream.request("GET", "/api/v1/events/stream?after=0", headers=auth)
            response = stream.getresponse()
            assert response.status == 200
            for _ in range(8):
                assert response.readline().startswith(b"id: ")
                data = response.readline()
                assert data.startswith(b"data: ")
                event = _json_body(data.removeprefix(b"data: "))
                assert response.readline() == b"\n"
                if event["type"] == "message_delivered":
                    break
            else:
                pytest.fail("message_delivered missing from SSE")
            assert event["contact_id"] == contact_id
        finally:
            stream.close()
        definition = api("POST", "/sequences", 201, payload={
            "key": "welcome", "name": "Welcome", "active": True,
            "steps": [{"delay_s": 0, "message": {"text": "Welcome from the sequence"}}],
        })
        dry_run_path = "/sequences/welcome/dry-run"
        assert api("POST", dry_run_path, payload={"contact_id": contact_id}) == {
            "eligible": True, "steps": definition["steps"],
        }
        assert not fx.stores[0].q("SELECT id FROM sequence_subscriptions")
        assert not fx.stores[0].q("SELECT id FROM jobs WHERE kind='sequence_step'")
        api("POST", f"/contacts/{contact_id}/sequences/welcome")
        deadline = time.monotonic() + 20
        while True:
            messages = api("GET", reply_path)
            if any(m["text"] == "Welcome from the sequence" and m["status"] == "delivered"
                   for m in messages):
                break
            assert time.monotonic() < deadline, messages
            time.sleep(0.05)
        assert api("GET", "/analytics/overview")["delivered"] == 2
        api("POST", "/fields", 201, payload={"key": "tier", "name": "Tier", "type": "text"})
        api("POST", "/flows", 201, payload={
            "schema": 1, "id": "external", "name": "External", "entry": "start",
            "triggers": [{"id": "order", "type": "external_event", "match": {"name": "order"}}],
            "nodes": {"start": {"type": "start", "next": "update"},
                      "update": {"type": "action", "next": "end", "actions": [
                          {"type": "http_request", "method": "POST", "url": "https://example.com/lookup",
                           "body": {"id": "{{contact.ig_id}}"}, "response_map": {"tier": ["data", "tier"]}},
                          {"type": "notify_admin", "text": "Tier is {{field.tier}}"},
                      ]}, "end": {"type": "end"}},
        })
        api("POST", "/flows/external/publish", 201)
        event = {"id": "fixture-order", "name": "order", "contact_id": contact_id, "data": {"total": 10}}
        expected = {"id": "external:fixture-order", "runs_started": 1}
        assert api("POST", "/events", 202, payload=event) == expected
        assert api("POST", "/events", 202, payload=event) == expected
        deadline = time.monotonic() + 20
        while not api("GET", "/runs?flow_id=external&state=done"):
            assert time.monotonic() < deadline, api("GET", "/runs?flow_id=external")
            time.sleep(0.05)
        assert requests == [{"id": contact_id}]
        assert api("GET", f"/contacts/{contact_id}")["fields"]["tier"] == "gold"
        assert any(item["meta"].get("text") == "Tier is gold" for item in api("GET", "/events?type=owner_alert"))
        status, _, _ = _request(
            fx.control_port, "POST", "/api/v1/events",
            headers={**auth, "Content-Type": "application/json"},
            body=json.dumps({**event, "data": {"total": 11}}).encode(),
        )
        assert status == 409
        assert len(fx.stores[0].q("SELECT id FROM flow_runs WHERE flow_id='external'")) == 1
        receipts = api("GET", "/events?type=external_event&limit=1")
        assert len(receipts) == 1 and receipts[0]["contact_id"] == contact_id
        assert receipts[0]["meta"] == {}
        assert api("GET", f"/events?after={receipts[0]['id']}&type=external_event") == []

        # publication refuses a write to a missing field, so this one disappears only after it
        api("POST", "/fields", 201, payload={"key": "undefined_field", "name": "Short lived", "type": "text"})
        api("POST", "/flows", 201, payload={
            "schema": 1, "id": "rollback", "name": "Rollback", "entry": "start",
            "triggers": [{"id": "rollback", "type": "external_event", "match": {"name": "rollback"}}],
            "nodes": {"start": {"type": "start", "next": "update"},
                      "update": {"type": "action", "next": "end", "actions": [
                          {"type": "set_field", "field": "tier", "value": "silver"},
                          {"type": "set_field", "field": "undefined_field", "value": "invalid"},
                      ]}, "end": {"type": "end"}},
        })
        api("POST", "/flows/rollback/publish", 201)
        api("DELETE", "/fields/undefined_field")
        api("POST", "/events", 202, payload={**event, "id": "fixture-rollback", "name": "rollback"})
        deadline = time.monotonic() + 20
        while not api("GET", "/runs?flow_id=rollback&state=failed"):
            assert time.monotonic() < deadline, api("GET", "/runs?flow_id=rollback")
            time.sleep(0.05)
        assert api("GET", f"/contacts/{contact_id}")["fields"]["tier"] == "gold"

        broadcast = api("POST", "/broadcasts", 201, payload={
            "name": "Service broadcast", "message": {"text": "Broadcast to opted-in contacts"},
        })
        broadcast_id = broadcast["id"]
        broadcast_path = f"/broadcasts/{broadcast_id}"
        assert api("POST", broadcast_path + "/dry-run")["eligible"] == 0
        api("PATCH", f"/contacts/{contact_id}", payload={"optin": "in"})
        assert api("POST", broadcast_path + "/dry-run")["eligible"] == 1
        schedule = {"at": time.time() + 3}
        assert api("POST", broadcast_path + "/schedule", 202, payload=schedule)["status"] == "scheduled"
        assert api("POST", broadcast_path + "/schedule", 202, payload=schedule)["status"] == "scheduled"
        assert api("POST", broadcast_path + "/pause")["status"] == "paused"
        assert api("POST", broadcast_path + "/resume")["status"] == "scheduled"
        cancelled_campaign = api("POST", "/broadcasts", 201, payload={
            "name": "Cancelled campaign", "message": {"text": "Should not deliver"},
        })
        cancelled_path = f"/broadcasts/{cancelled_campaign['id']}"
        api("POST", cancelled_path + "/schedule", 202, payload={"at": time.time() + 3600})
        assert api("POST", cancelled_path + "/cancel")["status"] == "cancelled"
        deadline = time.monotonic() + 20
        while api("GET", f"/broadcasts/{broadcast_id}")["status"] != "done":
            assert time.monotonic() < deadline, "broadcast did not complete"
            time.sleep(0.05)
        assert sum(m["text"] == "Broadcast to opted-in contacts" and m["status"] == "delivered"
                   for m in api("GET", reply_path)) == 1
        assert api("GET", broadcast_path)["stats"] == {
            "recipients": 1, "delivered": 1, "failed": 0, "unconfirmed": 0, "pending": 0}
        assert not any(m["text"] == "Should not deliver" for m in api("GET", reply_path))
        contact_send = f"/contacts/{contact_id}/send"
        outbound = {"text": "One-time API reply", "buttons": [{"title": "Read", "url": "https://example.com/"}]}
        send_headers = {"Idempotency-Key": "service-e2e-contact-send"}
        sent = api("POST", contact_send, 202, payload=outbound, headers=send_headers)
        assert api("POST", contact_send, 202, payload=outbound, headers=send_headers) == sent
        deadline = time.monotonic() + 20
        while not any(m["text"] == outbound["text"] and m["status"] == "delivered"
                      for m in api("GET", reply_path)):
            assert time.monotonic() < deadline, "contact send did not deliver"
            time.sleep(0.05)
        status, headers, body = _request(fx.control_port, "GET", "/")
        assert status == 200 and headers["content-type"].startswith("text/html")
        if dist is not None:
            assert body == (dist / "index.html").read_bytes()
            for asset in (dist / "assets").iterdir():
                status, _, body = _request(fx.control_port, "GET", f"/assets/{asset.name}")
                assert status == 200 and body == asset.read_bytes()


def test_active_sse_stream_shuts_down_before_store_and_listener_close(tmp_path, monkeypatch):
    with _running_service(tmp_path, monkeypatch) as fx:
        conn = http.client.HTTPConnection("127.0.0.1", fx.control_port, timeout=5)
        try:
            conn.request(
                "GET",
                "/api/v1/events/stream",
                headers={"Authorization": "Bearer " + fx.read_token},
            )
            response = conn.getresponse()
            assert response.status == 200
            assert response.getheader("Content-Type") == "text/event-stream; charset=utf-8"

            # Shut down while the authenticated SSE stream is active and idle.
            handler = fx.handlers[signal_module.SIGTERM]
            handler(signal_module.SIGTERM, None)
            fx.thread.join(timeout=10)
            assert not fx.thread.is_alive()
            assert fx.result.get("rc") == 0
            assert "error" not in fx.result

            remaining = response.read()
            assert isinstance(remaining, bytes)
        finally:
            conn.close()

        # Both listening sockets were closed before cmd_serve returned.
        for port in (fx.control_port, fx.listen_port):
            with pytest.raises(OSError):
                sock = socket.create_connection(("127.0.0.1", port), timeout=0.5)
                sock.close()


@pytest.mark.parametrize("signum", [signal_module.SIGINT, signal_module.SIGTERM])
def test_signal_shutdown_drains_live_sse_and_inflight_sqlite_request(
    tmp_path, monkeypatch, signum
):
    original_list_contacts = api_contacts.contacts_page
    entered = threading.Event()
    release = threading.Event()

    def blocking_list_contacts(store, **kwargs):
        entered.set()
        assert release.wait(5), "in-flight request was not released"
        return original_list_contacts(store, **kwargs)

    monkeypatch.setattr(api_contacts, "contacts_page", blocking_list_contacts)

    with _running_service(tmp_path, monkeypatch) as fx:
        sse_conn = http.client.HTTPConnection("127.0.0.1", fx.control_port, timeout=5)
        try:
            sse_conn.request(
                "GET",
                "/api/v1/events/stream",
                headers={"Authorization": "Bearer " + fx.read_token},
            )
            sse_response = sse_conn.getresponse()
            assert sse_response.status == 200
            assert sse_response.getheader("Content-Type") == "text/event-stream; charset=utf-8"

            fetch_result = {}

            def fetch_contacts():
                try:
                    fetch_result["response"] = _request(
                        fx.control_port,
                        "GET",
                        "/api/v1/contacts",
                        headers={"Authorization": "Bearer " + fx.read_token},
                        timeout=10,
                    )
                except BaseException as exc:
                    fetch_result["error"] = exc

            fetch_thread = threading.Thread(target=fetch_contacts, daemon=True)
            fetch_thread.start()
            assert entered.wait(5)

            handler = fx.handlers[signum]
            handler(signum, None)

            # The live SSE stream ends while the accepted SQLite handler is still blocked.
            assert sse_response.read() == b"id: 0\n\n"
            assert fx.thread.is_alive()
            assert not fx.stores[0].closed

            release.set()
            fetch_thread.join(timeout=5)
            assert not fetch_thread.is_alive()
            assert "error" not in fetch_result
            status, _, data = fetch_result["response"]
            assert status == 200
            assert _json_body(data)["ok"] is True

            fx.thread.join(timeout=10)
            assert not fx.thread.is_alive()
            assert "error" not in fx.result
            assert fx.result.get("rc") == 0
            assert fx.stores[0].closed is True
        finally:
            release.set()
            sse_conn.close()

        for port in (fx.control_port, fx.listen_port):
            with pytest.raises(OSError):
                sock = socket.create_connection(("127.0.0.1", port), timeout=0.5)
                sock.close()


# ---------------------------------------------------------------------------
# Admin handle and Unix socket cleanup
# ---------------------------------------------------------------------------


_HAS_UNIX_SOCKETS = (
    os.name != "nt"
    and hasattr(socket, "AF_UNIX")
    and hasattr(socketserver, "ThreadingUnixStreamServer")
)


def test_admin_server_handle_stops_once_joins_closes_and_removes_path(tmp_path):
    sock_path = tmp_path / "admin.sock"
    sock_path.write_text("stale", encoding="utf-8")

    class FakeUnixServer:
        def __init__(self):
            self.release = threading.Event()
            self.shutdown_calls = 0
            self.close_calls = 0

        def serve_forever(self):
            self.release.wait(5)

        def shutdown(self):
            self.shutdown_calls += 1
            self.release.set()

        def server_close(self):
            self.close_calls += 1

    srv = FakeUnixServer()
    thread = threading.Thread(target=srv.serve_forever, name="fake-admin", daemon=True)
    thread.start()
    handle = admin.AdminServer(sock_path, srv, thread)
    assert handle.is_alive()
    handle.shutdown()
    handle.shutdown()
    handle.close(timeout=5)
    handle.close(timeout=5)
    assert srv.shutdown_calls == 1
    assert srv.close_calls == 1
    assert not handle.is_alive()
    assert not sock_path.exists()


def test_admin_serve_uses_drained_non_daemon_request_handlers(tmp_path, monkeypatch):
    monkeypatch.delenv("DMTRIGGER_ADMIN_GROUP", raising=False)
    sock_path = tmp_path / "admin.sock"
    created = []

    class FakeUnixServer:
        daemon_threads = True
        block_on_close = True

        def __init__(self, path, handler):
            self.path = path
            self.handler = handler
            self.release = threading.Event()
            self.close_calls = 0
            created.append(self)

        def serve_forever(self):
            self.release.wait(5)

        def shutdown(self):
            self.release.set()

        def server_close(self):
            self.close_calls += 1

    monkeypatch.setattr(
        socketserver, "ThreadingUnixStreamServer", FakeUnixServer, raising=False
    )
    db = Store(tmp_path / "admin_drain.db")
    try:
        handle = admin.serve(sock_path, db, lambda: 1234.0, lambda: None)
        try:
            assert handle.is_alive()
            assert created[0].daemon_threads is False
            handle.close(timeout=5)
            assert created[0].close_calls == 1
        finally:
            handle.close(timeout=5)
    finally:
        db.close()


@pytest.mark.skipif(not _HAS_UNIX_SOCKETS, reason="Unix admin sockets not supported here")
def test_unix_admin_server_handle_preserves_permissions_and_removes_socket(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("DMTRIGGER_ADMIN_GROUP", raising=False)
    db = Store(tmp_path / "admin_cleanup.db")
    sock_path = tmp_path / "admin.sock"
    handle = admin.serve(sock_path, db, lambda: 1234.0, lambda: None)
    try:
        assert handle.is_alive()
        assert sock_path.exists()
        assert os.stat(sock_path).st_mode & 0o777 == 0o600
        assert admin.call(sock_path, {"cmd": "status"})["ok"] is True
        handle.shutdown()
        handle.join(timeout=5)
        assert not handle.is_alive()
        handle.close(timeout=5)
        assert not sock_path.exists()
    finally:
        handle.close(timeout=5)
        db.close()


@pytest.mark.skipif(not _HAS_UNIX_SOCKETS, reason="Unix admin sockets not supported here")
def test_serve_removes_unix_admin_socket_on_shutdown(tmp_path, monkeypatch):
    monkeypatch.delenv("DMTRIGGER_ADMIN_GROUP", raising=False)
    with _running_service(tmp_path, monkeypatch, real_admin=True) as fx:
        sock_path = fx.paths.runtime_dir / "admin.sock"
        assert sock_path.exists()
        assert os.stat(sock_path).st_mode & 0o777 == 0o600
        assert admin.call(sock_path, {"cmd": "status"})["ok"] is True
        fx.stop()
        assert not sock_path.exists()


def test_flow_cli_saves_and_publishes_via_admin_dispatch(tmp_path, monkeypatch, capsys):
    example = Path(__file__).resolve().parents[1] / "examples" / "flows" / "gaid.json"
    spec = json.loads(example.read_text(encoding="utf-8"))
    db = Store(tmp_path / "cli.db")
    try:
        monkeypatch.setattr(admin, "call", lambda path, req: {
            "ok": True, "result": admin.dispatch(db, req, now=time.time()),
        })
        assert cli.main(["flow", "simulate", str(example)]) == 0
        assert json.loads(capsys.readouterr().out)["data"]["state"] == "waiting"
        assert cli.main(["--socket", "ignored", "flow", "save", str(example)]) == 0
        assert json.loads(capsys.readouterr().out)["result"]["id"] == spec["id"]
        assert cli.main(["--socket", "ignored", "flow", "publish", spec["id"]]) == 0
        assert json.loads(capsys.readouterr().out)["result"]["version"] == 1
        assert cli.main(["--socket", "ignored", "flow", "export", spec["id"]]) == 0
        assert json.loads(capsys.readouterr().out) == spec
        for args in (["contacts"], ["runs"], ["inbox", "--threads"]):
            assert cli.main(["--socket", "ignored", *args]) == 0
            assert json.loads(capsys.readouterr().out)["result"] == []
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Legacy path and startup failure cleanup
# ---------------------------------------------------------------------------


def test_legacy_service_without_control_uses_only_webhook_listener_and_signals(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    listen_port = _free_ports(1)[0]
    paths = _write_fixture(tmp_path, listen_port=listen_port, control_port=None)

    class FakeWebhook:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()
            self.served = 0
            self.shutdown_calls = 0
            self.closed = 0

        def serve_forever(self):
            self.served += 1
            self.started.set()
            assert self.release.wait(5)

        def shutdown(self):
            self.shutdown_calls += 1
            self.release.set()

        def server_close(self):
            self.closed += 1

    webhook = FakeWebhook()
    webhook_args = []

    def fake_webhook_server(*args, **kwargs):
        webhook_args.append((args, kwargs))
        return webhook

    monkeypatch.setattr(cli, "make_server", fake_webhook_server)

    control_calls = []

    def fail_if_control_started(*args, **kwargs):
        control_calls.append((args, kwargs))
        raise AssertionError("control listener must not start without [control]")

    monkeypatch.setattr(cli.api, "make_server", fail_if_control_started)

    admin_calls = []
    monkeypatch.setattr(
        cli.admin,
        "serve",
        lambda path, db, clock, on_change, *, tell: admin_calls.append((path, db, clock, on_change)),
    )

    handlers = {}

    def fake_signal(signum, handler):
        handlers[signum] = handler

    monkeypatch.setattr(
        cli,
        "signal",
        SimpleNamespace(
            SIGTERM=signal_module.SIGTERM,
            SIGINT=signal_module.SIGINT,
            signal=fake_signal,
        ),
    )

    stores = []

    class TrackingStore(Store):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed = False
            stores.append(self)

        def close(self):
            self.closed = True
            super().close()

    monkeypatch.setattr(cli, "Store", TrackingStore)

    result: dict[str, object] = {}

    def run():
        try:
            result["rc"] = cli.cmd_serve(
                SimpleNamespace(account=str(paths.account_path), secrets=str(paths.secrets_dir))
            )
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert webhook.started.wait(5)
    assert set(handlers) == {signal_module.SIGTERM, signal_module.SIGINT}
    assert len(admin_calls) == 1
    assert control_calls == []
    assert len(webhook_args) == 1

    handlers[signal_module.SIGTERM](signal_module.SIGTERM, None)
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert "error" not in result
    assert result.get("rc") == 0
    assert webhook.served == 1
    assert webhook.shutdown_calls >= 1
    assert webhook.closed == 1
    assert len(stores) == 1 and stores[0].closed is True


def test_control_bind_failure_closes_bound_webhook_and_store_before_background_start(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    listen_port, control_port = _free_ports(2)
    paths = _write_fixture(tmp_path, listen_port=listen_port, control_port=control_port)

    class FakeWebhook:
        def __init__(self):
            self.closed = 0

        def server_close(self):
            self.closed += 1

    webhook = FakeWebhook()
    monkeypatch.setattr(cli, "make_server", lambda *args, **kwargs: webhook)

    def fail_control_bind(*args, **kwargs):
        raise OSError("control bind failed")

    monkeypatch.setattr(cli.api, "make_server", fail_control_bind)

    admin_calls = []
    monkeypatch.setattr(
        cli.admin,
        "serve",
        lambda *args, **kwargs: admin_calls.append((args, kwargs)),
    )

    stores = []

    class TrackingStore(Store):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed = False
            stores.append(self)

        def close(self):
            self.closed = True
            super().close()

    monkeypatch.setattr(cli, "Store", TrackingStore)

    with pytest.raises(OSError, match="control bind failed"):
        cli.cmd_serve(
            SimpleNamespace(account=str(paths.account_path), secrets=str(paths.secrets_dir))
        )

    assert webhook.closed == 1
    assert admin_calls == []
    assert len(stores) == 1 and stores[0].closed is True


def test_admin_start_failure_closes_both_bound_listeners_and_store(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    listen_port, control_port = _free_ports(2)
    paths = _write_fixture(tmp_path, listen_port=listen_port, control_port=control_port)

    class FakeServer:
        def __init__(self):
            self.closed = 0

        def server_close(self):
            self.closed += 1

    webhook = FakeServer()
    control = FakeServer()
    monkeypatch.setattr(cli, "make_server", lambda *args, **kwargs: webhook)
    monkeypatch.setattr(cli.api, "make_server", lambda *args, **kwargs: control)

    def fail_admin(*args, **kwargs):
        raise RuntimeError("admin failed")

    monkeypatch.setattr(cli.admin, "serve", fail_admin)

    started_threads = []

    class RecordingThread:
        def __init__(self, *args, **kwargs):
            started_threads.append((args, kwargs))
            self.started = False

        def start(self):
            self.started = True

    monkeypatch.setattr(cli, "threading", SimpleNamespace(Thread=RecordingThread))

    stores = []

    class TrackingStore(Store):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed = False
            stores.append(self)

        def close(self):
            self.closed = True
            super().close()

    monkeypatch.setattr(cli, "Store", TrackingStore)

    with pytest.raises(RuntimeError, match="admin failed"):
        cli.cmd_serve(
            SimpleNamespace(account=str(paths.account_path), secrets=str(paths.secrets_dir))
        )

    assert started_threads == []
    assert control.closed == 1
    assert webhook.closed == 1
    assert len(stores) == 1 and stores[0].closed is True


def test_partial_startup_failure_stops_admin_and_closes_everything_before_store(
    tmp_path, monkeypatch
):
    _clean_env(monkeypatch)
    listen_port, control_port = _free_ports(2)
    paths = _write_fixture(tmp_path, listen_port=listen_port, control_port=control_port)
    events = []

    class FakeServer:
        def __init__(self, name):
            self.name = name
            self.shutdown_calls = 0
            self.close_calls = 0

        def shutdown(self):
            self.shutdown_calls += 1
            events.append(("shutdown", self.name))

        def server_close(self):
            self.close_calls += 1
            events.append(("close", self.name))

    webhook = FakeServer("webhook")
    control = FakeServer("control")

    class FakeAdminHandle:
        def shutdown(self):
            events.append(("shutdown", "admin"))

        def close(self, timeout=None):
            events.append(("close", "admin"))

    admin_handle = FakeAdminHandle()
    monkeypatch.setattr(cli, "make_server", lambda *args, **kwargs: webhook)
    monkeypatch.setattr(cli.api, "make_server", lambda *args, **kwargs: control)
    monkeypatch.setattr(cli.admin, "serve", lambda *args, **kwargs: admin_handle)

    class FailingThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("worker start failed")

    monkeypatch.setattr(cli, "threading", SimpleNamespace(Thread=FailingThread))

    stores = []

    class TrackingStore(Store):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed = False
            stores.append(self)

        def close(self):
            self.closed = True
            events.append(("close", "store"))
            super().close()

    monkeypatch.setattr(cli, "Store", TrackingStore)

    with pytest.raises(RuntimeError, match="worker start failed"):
        cli.cmd_serve(
            SimpleNamespace(account=str(paths.account_path), secrets=str(paths.secrets_dir))
        )

    assert webhook.shutdown_calls == 0
    assert control.shutdown_calls == 0
    assert webhook.close_calls == 1
    assert control.close_calls == 1
    assert events == [
        ("shutdown", "admin"),
        ("close", "control"),
        ("close", "admin"),
        ("close", "webhook"),
        ("close", "store"),
    ]
    assert len(stores) == 1 and stores[0].closed is True


def test_a_silent_model_does_not_hold_the_stop_and_the_store_outlives_its_thread(tmp_path, monkeypatch):
    made, alive_at_close = [], []

    class TrackingAnswers(cli.Answers):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

        def ask(self, *args, **kwargs):
            reply = super().ask(*args, **kwargs)
            if threading.current_thread().name == "ai-answer":
                time.sleep(0.5)                     # a thread that is slow to end
            return reply

    real_close = Store.close

    def close(store):
        alive_at_close.append([t.name for t in threading.enumerate() if t.name == "ai-answer"])
        real_close(store)

    with socket.create_server(("127.0.0.1", 0)) as silent:
        silent.settimeout(5)
        table = f'\n[ai]\nprovider = "ollama"\nurl = "http://127.0.0.1:{silent.getsockname()[1]}"\nmodel = "fake"\n'
        plain = _account_text
        monkeypatch.setitem(globals(), "_account_text", lambda **kwargs: plain(**kwargs) + table)
        monkeypatch.setattr(cli, "Answers", TrackingAnswers)
        monkeypatch.setattr(ai_answers, "begin", lambda *args, **kwargs: True)      # the job below is in no table
        with _running_service(tmp_path, monkeypatch) as fx:
            monkeypatch.setattr(Store, "close", close)
            knowledge.create_text(fx.stores[0], {"title": "Hours", "body": "We open at ten."}, now=1)
            replies = []
            asker = threading.Thread(target=lambda: replies.append(_request(
                fx.control_port, "POST", "/api/v1/ai/test", body=json.dumps({"question": "when do you open?"}),
                headers={"Authorization": "Bearer " + fx.admin_token, "Content-Type": "application/json"}, timeout=20)))
            asker.start()
            made[0].start({"id": 1, "params": json.dumps({"question": "open?", "instructions": ""})}, lambda: None)
            calls = [silent.accept()[0], silent.accept()[0]]            # both questions wait for the model
            started = time.monotonic()
            fx.stop()
            assert time.monotonic() - started < 5                       # the model has 30 seconds to answer
            asker.join(5)
            for call in calls:
                call.close()
    assert alive_at_close == [[]] and fx.stores[0].closed
    assert replies[0][0] == 200 and _json_body(replies[0][2])["data"]["reason"] == "stopped"
