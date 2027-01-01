"""dmtrigger command line.

  dmtrigger demo                                              # try the panel with sample data, no Meta account needed
  dmtrigger init                                              # create account.toml and credentials for a Meta app
  dmtrigger serve   --account /etc/dmtrigger/studio.toml            # run one account (systemd dmtrigger@studio)
  dmtrigger router  --config router.toml                      # one Meta app for several accounts, docs/router.md
  dmtrigger router add NAME --config router.toml              # create the instance of a new customer
  dmtrigger profile --config profile.toml                     # one e-mail sign-in for several accounts
  dmtrigger profile person EMAIL --account URL --role owner --config profile.toml     # on the server only
  dmtrigger check   word.toml                                 # validate a word spec offline
  dmtrigger --socket /run/dmtrigger/studio/admin.sock word add word.toml [--replace]
  dmtrigger --socket ... word list | word export | word disable KEY | word enable KEY | status | flows
  dmtrigger --socket ... token create NAME --scope admin [--scope ...] [--shared]
  dmtrigger --socket ... token list | token revoke ID
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
import tomllib
from pathlib import Path
from typing import Callable

from . import admin, api, api_tokens
from .ai_answers import Answers
from .ai_client import Model
from .api_ai import ai_routes
from .api_audit import audit_routes
from .api_bookings import booking_routes
from .api_broadcasts import broadcast_routes
from .api_accounts import account_routes, closing, known_panels
from .api_channel import channel_routes, describe
from .api_connection import connection_routes
from .api_contacts import contact_routes
from .api_event_hooks import event_hook_routes
from .api_draws import draw_routes
from .api_events import event_routes, events_stream_route
from .api_flow_share import flow_share_routes
from .api_flows import flow_routes, reserved_id_routes
from .api_hours import hours_routes
from .api_inbox import inbox_routes
from .api_knowledge import knowledge_routes
from .api_mcp import mcp_routes
from .api_faces import Faces, face_routes
from .api_media import MediaFeed, media_routes
from .api_messaging_profile import messaging_profile_routes
from .api_moderation import moderation_routes
from .api_observability import observability_routes
from .api_payments import payment_routes
from .api_registries import registry_routes
from .api_runs import run_routes
from .api_saved_replies import saved_reply_routes
from .api_send import contact_send_route
from .api_sequences import sequence_routes
from .api_token_routes import token_routes
from .api_words import word_routes
from .booking_feed import Feed
from .channels import channel_class, claim_database, make_channel
from .config import PANEL_LOGINS, Account, Secrets, load_account, load_secrets
from .connection import Connection, MetaCallbacks, effective
from .event_hooks import EventSender
from .flow import Engine
from .flow_spec import load_spec
from .links import Links
from .meta import Graph, Result
from .payments import Payments
from .runtime import simulate
from .store import Store
from .texts import SpecError, parse_spec
from .webchat import WebChat
from .webhook import make_server
from .worker import Worker


class DryGraph(Graph):
    """Logs instead of sending. follows_us says yes."""

    def _call(self, method, path, *, params=None, body=None):
        logging.getLogger("dmtrigger.dry").info("DRY %s %s", method, path.split("/")[-1])
        if method == "GET":
            return Result("ok", 200, data={"is_user_follow_business": True, "data": []})
        return Result("ok", 200, data={"id": "dry"})


def read_spec(path: str) -> dict:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    return tomllib.loads(text) if p.suffix == ".toml" else json.loads(text)


def _control_routes(connection: Connection | None = None, media: MediaFeed | None = None, channel=(),
                    messenger=None, public_url: str = "", payments: Payments | None = None, answers: Answers | None = None,
                    accounts=(), tell=lambda *key: None, panels=lambda: ("", ()),
                    control: Callable[[], tuple] | None = None, panel_url: str = "", faces: Faces | None = None):
    return (
        *channel,
        *accounts,
        *(connection_routes(connection) if connection is not None else ()),
        *(media_routes(media) if media is not None else ()),
        *(contact_routes(faces.forget) if faces is not None else contact_routes()),
        *(face_routes(faces) if faces is not None else ()),
        contact_send_route(),
        *inbox_routes(),
        *saved_reply_routes(),
        *knowledge_routes(),
        *ai_routes(answers),
        *hours_routes(),
        *registry_routes(),
        *flow_routes(None if payments is None else payments.view),
        *(word_routes() if connection is not None else ()),     # code words exist for Instagram accounts only
        *draw_routes(),
        *flow_share_routes(messenger),
        *reserved_id_routes(),
        *messaging_profile_routes(),
        *moderation_routes(),
        *(payment_routes(payments) if payments is not None else ()),
        *sequence_routes(),
        *token_routes(tell, panels),
        *observability_routes(),
        *broadcast_routes(),
        *run_routes(),
        *booking_routes(public_url),
        *event_routes(),
        events_stream_route(),
        *event_hook_routes(),
        *audit_routes(),
        *(mcp_routes(control, panel_url) if control else ()),   # it calls this very listener
    )


def _secrets(acc: Account, directory: str | None) -> Secrets:
    if acc.channel == "instagram":
        return load_secrets(directory, require_token=acc.login not in PANEL_LOGINS)
    cls = channel_class(acc.channel)
    return load_secrets(directory, require_token=cls.needs_secrets, require_verify_token=cls.needs_secrets,
                        require_app_secret=cls.needs_secrets and cls.needs_app_secret)


def cmd_serve(a) -> int:
    acc = load_account(Path(a.account))
    sec = _secrets(acc, a.secrets)
    instagram = acc.channel == "instagram"
    acc.state_dir.mkdir(parents=True, exist_ok=True)
    acc.runtime_dir.mkdir(parents=True, exist_ok=True)
    store = Store(acc.db_path)
    srv = None
    chat = None
    control_srv = None
    control_thread = None
    control_started = False
    control_shutdown_started = False
    admin_server = None
    worker = None
    worker_thread = None
    worker_started = False
    answers = None
    sender = None
    sender_thread = None
    webhook_serving = False
    webhook_shutdown_started = False
    try:
        try:
            claim_database(store, acc)
            graph = (DryGraph if acc.dry_run else Graph)(acc, sec) if instagram else make_channel(acc, sec)
            engine = Engine(acc, store, graph)
            connection = Connection(acc, sec, store) if instagram else None
            if connection is not None:
                connection.attach(engine)
            # Meta also posts its deauthorize and data-deletion forms to the channels without a login of their own.
            callbacks = MetaCallbacks(acc, sec, store) if acc.channel in ("messenger", "whatsapp") else connection
            answers = Answers(store, Model(acc.ai, sec.ai_key)) if acc.ai is not None else None
            worker = Worker(engine, alert_webhook=getattr(sec, "alert_webhook", None), connection=callbacks,
                            answers=answers)
            if callbacks is not None:
                callbacks.wake = worker.wake.set
            payments = Payments(store, sec.payments, acc.public_url, worker.wake.set)
            if acc.channel == "web":
                chat = WebChat(engine, wake=worker.wake.set)
            srv = make_server(acc.listen_host, acc.listen_port, app_secret=sec.signing_secrets,
                              verify_token=sec.verify_token, ingest=engine.ingest, wake=worker.wake.set,
                              connection=callbacks, channel=None if instagram else graph,
                              links=Links(store, acc.public_url), payments=payments, chat=chat,
                              feed=Feed(store, acc.public_url))
            # Request handlers are drained by server_close() before the Store is closed.
            srv.daemon_threads = False
            tell = closing(lambda: engine.acc, sec.panel_secret)
            if acc.control is not None:
                faces = Faces(graph, store)
                control_srv = api.make_server(
                    acc.control.host,
                    acc.control.port,
                    store=store,
                    wake=worker.wake.set,
                    static_dir=acc.control.static_dir,
                    origins=acc.control.origins,
                    panel_url=acc.panel_url,
                    routes=_control_routes(connection, MediaFeed(graph, store) if instagram else None,
                                           channel_routes(acc, graph, connection=not instagram),
                                           lambda: describe(acc, graph), acc.public_url, payments, answers,
                                           account_routes(lambda: engine.acc, graph, sec.panel_secret, faces.account),
                                           tell,
                                           known_panels(lambda: engine.acc),
                                           lambda: control_srv.server_address, acc.panel_url, faces),
                )
            # Both listening sockets must be bound before any background work starts.
            admin_server = admin.serve(acc.admin_socket, store, time.time, worker.wake.set, tell=tell)
            sender = EventSender(store, lambda: engine.acc, dry_run=acc.dry_run)
            sender.start()                                  # before the worker: it adds events
            worker_thread = threading.Thread(target=worker.run, name="worker", daemon=True)
            worker_thread.start()
            worker_started = True
            sender_thread = threading.Thread(target=sender.run, name="events", daemon=True)
            sender_thread.start()
            if control_srv is not None:
                control_thread = threading.Thread(
                    target=control_srv.serve_forever,
                    kwargs={"poll_interval": 0.1},
                    name="control",
                    daemon=True,
                )
                control_thread.start()
                control_started = True

            def bye(*_):
                nonlocal webhook_shutdown_started, control_shutdown_started
                sender.stop.set()
                worker.stop.set()
                worker.wake.set()
                if not webhook_shutdown_started:
                    webhook_shutdown_started = True
                    threading.Thread(target=srv.shutdown, name="webhook-shutdown", daemon=True).start()
                if control_srv is not None and not control_shutdown_started:
                    control_shutdown_started = True
                    threading.Thread(
                        target=control_srv.shutdown, name="control-shutdown", daemon=True
                    ).start()

            signal.signal(signal.SIGTERM, bye)
            signal.signal(signal.SIGINT, bye)
            if control_srv is not None:
                logging.info("dmtrigger %s listening on %s:%d and control on %s:%d (dry_run=%s)",
                             acc.name, acc.listen_host, acc.listen_port,
                             acc.control.host, acc.control.port, acc.dry_run)
            else:
                logging.info("dmtrigger %s listening on %s:%d (dry_run=%s)",
                             acc.name, acc.listen_host, acc.listen_port, acc.dry_run)
            webhook_serving = True
            srv.serve_forever()
        finally:
            # Single cleanup path for normal shutdown and partial startup failure:
            # stop admission, wake SSE streams, drain accepted handlers and the
            # worker, then let the outer finally close the Store.
            if sender is not None:
                sender.stop.set()
            if worker is not None:
                worker.stop.set()
                worker.wake.set()
            if answers is not None:
                answers.stop()                          # or a slow model would hold up everything below
            if chat is not None:
                chat.stop()
            if control_srv is not None and control_started and not control_shutdown_started:
                control_shutdown_started = True
                control_srv.shutdown()
            if srv is not None and webhook_serving and not webhook_shutdown_started:
                webhook_shutdown_started = True
                srv.shutdown()
            if admin_server is not None:
                admin_server.shutdown()
            if control_started and control_thread is not None:
                control_thread.join(timeout=30)
            if control_srv is not None:
                control_srv.server_close()
            if admin_server is not None:
                admin_server.close(timeout=30)
            if srv is not None:
                srv.server_close()
            if worker_started and worker_thread is not None:
                worker_thread.join()
                if answers is not None:
                    answers.join()
                getattr(graph, "close", lambda: None)()
            if sender_thread is not None:
                sender_thread.join(timeout=1)       # not for a request in flight: its event is sent again later
    finally:
        store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="dmtrigger")
    ap.add_argument("--socket", help="admin socket of a running instance")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("serve", "check-meta"):
        config = sub.add_parser(name)
        config.add_argument("--account", required=True)
        config.add_argument("--secrets", help="directory with access_token, app_secret, verify_token")
    n = sub.add_parser("init", help="create account.toml and the credentials directory")
    n.add_argument("--dir", default=".", help="where to write account.toml and credentials/ (default: here)")
    n.add_argument("--name", help="short account name, also the systemd instance name")
    n.add_argument("--username", help="Instagram username; only this account can then be connected")
    n.add_argument("--login", choices=PANEL_LOGINS, default="unified",
                   help="unified for every new Meta app, instagram for an older app with API setup with Instagram login")
    n.add_argument("--app-id", help="App ID")
    n.add_argument("--config-id", help="ID of the configuration in Facebook Login for Business (login unified)")
    n.add_argument("--app-secret", help="App secret (visible in the shell history: prefer the prompt)")
    n.add_argument("--app-secret-file", help="file with the app secret")
    n.add_argument("--public-url", help="public HTTPS address that reaches the webhook listener")
    n.add_argument("--panel-url", help="address of the web panel (default: http://127.0.0.1:8702)")
    n.add_argument("--dry-run", action="store_true", help="log messages instead of sending them")
    n.add_argument("--docker", action="store_true", help="write settings for the Docker image")
    n.add_argument("--force", action="store_true", help="overwrite existing settings")
    r = sub.add_parser("router", help="pass the requests of one Meta app on to several instances")
    r.add_argument("--config", help="router.toml")
    r.add_argument("--secrets", help="directory with app_secret, verify_token (default: credentials_dir in router.toml)")
    radd = r.add_subparsers(dest="router_action").add_parser("add", help="create the instance of a new customer")
    radd.add_argument("name", help="short name of the customer, also the systemd instance name")
    radd.add_argument("--config", default=argparse.SUPPRESS, help="router.toml")
    radd.add_argument("--secrets", default=argparse.SUPPRESS, help="as above")
    radd.add_argument("--panel-url", help="address of the web panel (default: its port on this computer)")
    radd.add_argument("--username", help="Instagram username; only this account can then be connected")
    radd.add_argument("--dry-run", action="store_true", help="log messages instead of sending them")
    pr = sub.add_parser("profile", help="sign in with an e-mail and open several accounts")
    pr.add_argument("--config", help="profile.toml")
    pr.add_argument("--secrets", help="directory with panel_secret and mail_key")
    person = pr.add_subparsers(dest="profile_action").add_parser("person", help="give a person access to an account")
    person.add_argument("email")
    person.add_argument("--account", required=True, help="the address of the account, as [[accounts]] has it")
    person.add_argument("--role", required=True, choices=tuple(api_tokens.ROLES.values()))
    person.add_argument("--config", default=argparse.SUPPRESS, help="profile.toml")
    person.add_argument("--secrets", default=argparse.SUPPRESS, help="as above")
    d = sub.add_parser("demo")
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--port", type=int, default=8702)
    d.add_argument("--lang", choices=["en", "ru"], default="en")
    d.add_argument("--static", type=Path, default=Path("webui/dist"), help="directory with the built web panel")
    c = sub.add_parser("check")
    c.add_argument("spec")
    w = sub.add_parser("word")
    w.add_argument("action", choices=["add", "list", "export", "enable", "disable"])
    w.add_argument("arg", nargs="?")
    w.add_argument("--replace", action="store_true")
    sub.add_parser("status")
    i = sub.add_parser("inbox")
    i.add_argument("--limit", type=int, default=20)
    i.add_argument("--threads", action="store_true")
    for name in ("contacts", "runs"):
        sub.add_parser(name).add_argument("--limit", type=int, default=20)
    f = sub.add_parser("flows")
    f.add_argument("--limit", type=int, default=20)
    graph = sub.add_parser("flow")
    graphs = graph.add_subparsers(dest="flow_action", required=True)
    save = graphs.add_parser("save")
    save.add_argument("spec")
    save.add_argument("--replace", action="store_true")
    pub = graphs.add_parser("publish")
    pub.add_argument("id")
    export = graphs.add_parser("export")
    export.add_argument("id")
    sim = graphs.add_parser("simulate")
    sim.add_argument("spec")
    sim.add_argument("--inputs")
    new = graphs.add_parser("new", help="print a ready funnel built from a template")
    new.add_argument("template")
    new.add_argument("--id", dest="flow_id", help="flow id (default: the template name)")
    new.add_argument("--lang", choices=["en", "ru"], default="en")
    new.add_argument("--set", dest="params", action="append", default=[], metavar="KEY=VALUE", help="template parameter")
    tpl = graphs.add_parser("templates", help="list ready funnels and their parameters")
    tpl.add_argument("--lang", choices=["en", "ru"], default="en")
    m = sub.add_parser("mcp", help="MCP server for coding agents, over stdin and stdout")
    m.add_argument("--url", default=os.environ.get("DMTRIGGER_URL", "http://127.0.0.1:8702"),
                   help="address of the panel (default: DMTRIGGER_URL or http://127.0.0.1:8702)")
    m.add_argument("--token-file", help="file with an API token (default: the DMTRIGGER_TOKEN variable)")
    t = sub.add_parser("token")
    tsub = t.add_subparsers(dest="token_action", required=True)
    tc = tsub.add_parser("create")
    tc.add_argument("name")
    tc.add_argument("--scope", dest="scopes", action="append", choices=api_tokens.SCOPES + (api_tokens.AGENT,),
                    required=True, help=f"{api_tokens.AGENT}: the key of an AI agent, not combined with another scope")
    tc.add_argument("--shared", action="store_true",
                    help="the key also opens the other accounts of [panel] accounts in account.toml")
    tsub.add_parser("list")
    tr = tsub.add_parser("revoke")
    tr.add_argument("token_id")
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        return cmd_serve(a)
    if a.cmd == "init":
        from .initialize import run as run_init
        return run_init(a)
    if a.cmd == "router":
        from . import router
        if not a.config:
            ap.error("router needs --config")
        return router.add(a) if a.router_action == "add" else router.serve(Path(a.config).resolve(), a.secrets)
    if a.cmd == "profile":
        from . import profile
        if not a.config:
            ap.error("profile needs --config")
        if a.profile_action == "person":
            return profile.add_person(a)
        return profile.serve(Path(a.config).resolve(), a.secrets)
    if a.cmd == "demo":
        from .demo import run as run_demo
        return run_demo(host=a.host, port=a.port, lang=a.lang, static_dir=a.static)
    if a.cmd == "check-meta":
        acc = load_account(Path(a.account))
        sec = _secrets(acc, a.secrets)
        if acc.channel == "instagram":
            acc, sec = effective(acc, sec)
        graph = (Graph(acc, sec) if acc.channel == "instagram"
                 else make_channel(acc, sec, channel_class(acc.channel).network()))
        result = graph.token_health()
        print(json.dumps({"ok": result.ok, "outcome": result.outcome, "code": result.code}))
        return 0 if result.ok else 1
    if a.cmd == "check":
        try:
            spec = parse_spec(read_spec(a.spec))
        except SpecError as e:
            print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "key": spec.key, "aliases": list(spec.aliases)}, ensure_ascii=False))
        return 0
    if a.cmd == "mcp":
        from .mcp import run as run_mcp
        token = Path(a.token_file).read_text(encoding="utf-8").strip() if a.token_file else os.environ.get("DMTRIGGER_TOKEN")
        return run_mcp(a.url, token)
    if a.cmd == "flow" and a.flow_action in ("new", "templates"):
        from . import flow_library
        try:
            if a.flow_action == "templates":
                out = {"ok": True, "data": flow_library.catalogue(a.lang)}
            else:
                if bad := [item for item in a.params if "=" not in item]:
                    raise ValueError(f"--set needs KEY=VALUE, got {bad[0]!r}")
                out = flow_library.build(a.template, lang=a.lang, flow_id=a.flow_id,
                                         params=dict(item.split("=", 1) for item in a.params))["spec"]
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if a.cmd == "flow" and a.flow_action == "simulate":
        try:
            spec = load_spec(Path(a.spec).read_text(encoding="utf-8"))
            result = simulate(spec, read_spec(a.inputs) if a.inputs else {})
        except (OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "data": result}, ensure_ascii=False, indent=2))
        return 0
    if not a.socket:
        ap.error("--socket is required for this command")
    if a.cmd == "word":
        if a.action == "add":
            req = {"cmd": "word.add", "spec": read_spec(a.arg), "replace": a.replace}
        elif a.action == "list":
            req = {"cmd": "word.list"}
        elif a.action == "export":
            req = {"cmd": "word.export"}
        else:
            req = {"cmd": "word.set_active", "key": a.arg, "active": a.action == "enable"}
    elif a.cmd == "status":
        req = {"cmd": "status"}
    elif a.cmd == "inbox":
        req = {"cmd": "inbox.threads" if a.threads else "inbox.recent", "limit": a.limit}
    elif a.cmd in ("contacts", "runs"):
        req = {"cmd": f"{a.cmd}.list", "limit": a.limit}
    elif a.cmd == "flows":
        req = {"cmd": "flows.recent", "limit": a.limit}
    elif a.cmd == "flow":
        if a.flow_action == "save":
            try:
                spec = load_spec(Path(a.spec).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
                return 1
            req = {"cmd": "flow.save", "spec": spec, "replace": a.replace}
        else:
            req = {"cmd": f"flow.{a.flow_action}", "id": a.id}
    elif a.cmd == "token":
        if a.token_action == "create":
            req = {"cmd": "token.create", "name": a.name, "scopes": a.scopes, **({"shared": True} if a.shared else {})}
        elif a.token_action == "list":
            req = {"cmd": "token.list"}
        else:
            req = {"cmd": "token.revoke", "token_id": a.token_id}
    else:
        req = {"cmd": "flows.recent", "limit": a.limit}
    out = admin.call(Path(a.socket), req)
    if a.cmd == "flow" and a.flow_action == "export" and out.get("ok"):
        print(json.dumps(out["result"], ensure_ascii=True, indent=2))
        return 0
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
