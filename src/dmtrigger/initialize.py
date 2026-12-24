"""`dmtrigger init`: write account.toml and the credentials directory, then say exactly what to paste into Meta."""
from __future__ import annotations

import getpass
import json
import os
import re
import secrets
from pathlib import Path
from typing import Callable

from .config import _ID, _NAME, check_base_url
from .connection import (CALLBACK_PATH, DEAUTHORIZE_PATH, DELETION_PATH, SCOPES, UNIFIED_SCOPES, WEBHOOK_FIELDS,
                         WEBHOOK_PATH, write_private)

GRAPH_VERSION = "v26.0"
CONTAINER_USER = (10001, 10001)             # USER in the Dockerfile
_USERNAME = re.compile(r"[A-Za-z0-9._]{1,30}")
_SECRET = re.compile(r"[A-Za-z0-9]{16,128}")


class InitError(ValueError):
    pass


def _app_id(value: str) -> str:
    if not _ID.match(value):
        raise InitError("the app id is a number of 5 to 25 digits")
    return value


def _config_id(value: str) -> str:
    if not _ID.match(value):
        raise InitError("the configuration id is a number of 5 to 25 digits")
    return value


def _app_secret(value: str) -> str:
    if not _SECRET.fullmatch(value):
        raise InitError("the app secret is a string of 16 to 128 letters and digits")
    return value


def _public_url(value: str) -> str:
    try:
        return check_base_url(value, "public URL")
    except ValueError as exc:
        raise InitError(str(exc)) from None


def _panel_url(value: str) -> str:
    try:
        return check_base_url(value, "panel URL", schemes=("https", "http"))
    except ValueError as exc:
        raise InitError(str(exc)) from None


def _name(value: str) -> str:
    if not _NAME.match(value):
        raise InitError("the name is 1 to 32 characters: lower-case letters, digits, - and _")
    return value


def _username(value: str) -> str:
    value = value.lstrip("@")
    if value and not _USERNAME.fullmatch(value):
        raise InitError("the Instagram username may contain letters, digits, dots and underscores")
    return value


def _ask(prompt: str, check: Callable[[str], str], ask: Callable[[str], str], out: Callable[[str], None]) -> str:
    while True:
        try:
            return check(ask(prompt).strip())
        except InitError as exc:
            out(f"  {exc}")
        except EOFError:
            raise InitError("input ended before every question was answered; pass the values as flags") from None


def _account_toml(v: dict, root: Path, container: bool) -> str:
    lines = [
        "# Written by `dmtrigger init`. No secrets here: they are in the credentials directory.",
        f'name = "{v["name"]}"',
        f'login = "{v["login"]}"',
        f'app_id = "{v["app_id"]}"' + ("            # Instagram app ID, not the Meta app ID" if v["login"] == "instagram" else ""),
        *([f'config_id = "{v["config_id"]}"            # Facebook Login for Business > Configurations']
          if v["login"] == "unified" else []),
        f'graph_version = "{GRAPH_VERSION}"',
        f'public_url = "{v["public_url"]}"',
        f'panel_url = "{v["panel_url"]}"',
    ]
    if v["username"]:
        lines.append(f'username = "{v["username"]}"            # only this account can be connected')
    lines.append(f'listen_host = "{"0.0.0.0" if container else "127.0.0.1"}"')
    lines.append(f"listen_port = {v['listen_port']}")
    if v["router_name"]:
        lines.append(f'router_name = "{v["router_name"]}"            # as in router.toml, see docs/router.md')
    lines.append(f"dry_run = {str(v['dry_run']).lower()}")
    lines.append('# One line "Answered by DM Trigger" under the first message a person gets. false turns it off.')
    lines.append("signature = true")
    if not container:                        # systemd and Docker set these directories through the environment
        for key, folder in (("state_dir", "state"), ("runtime_dir", "run")):
            lines.append(f"{key} = {json.dumps((root / folder).as_posix(), ensure_ascii=False)}")
    lines += ["", "[control]", f'host = "{"0.0.0.0" if container else "127.0.0.1"}"', f"port = {v['control_port']}"]
    if container:
        lines.append('static_dir = "/app/webui/dist"')
    elif v["static_dir"]:
        lines.append(f"static_dir = {json.dumps(v['static_dir'], ensure_ascii=False)}")
    elif Path("webui/dist/index.html").is_file():
        lines.append(f"static_dir = {json.dumps(Path('webui/dist').resolve().as_posix(), ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def dashboard_text(public_url: str, verify_token: str, login: str = "unified") -> str:
    if login == "unified":
        return f"""Paste these into the Meta app dashboard (docs/meta-setup.md shows where):

Instagram API > API setup with Unified login > Configure webhooks
  Callback URL                {public_url}{WEBHOOK_PATH}
  Verify token                {verify_token}
  Fields to subscribe         {", ".join(WEBHOOK_FIELDS)}

Facebook Login for Business > Settings
  Valid OAuth redirect URI    {public_url}{CALLBACK_PATH}
  Deauthorize callback URL    {public_url}{DEAUTHORIZE_PATH}
  Data deletion request URL   {public_url}{DELETION_PATH}

Permissions in the configuration
  {", ".join(UNIFIED_SCOPES)}"""
    return f"""Paste these into the Meta app dashboard (docs/meta-setup.md shows where):

Configure webhooks
  Callback URL                {public_url}{WEBHOOK_PATH}
  Verify token                {verify_token}
  Fields to subscribe         {", ".join(WEBHOOK_FIELDS)}

Set up Instagram business login > Business login settings
  OAuth redirect URI          {public_url}{CALLBACK_PATH}
  Deauthorize callback URL    {public_url}{DEAUTHORIZE_PATH}
  Data deletion request URL   {public_url}{DELETION_PATH}

Permissions
  {", ".join(SCOPES)}"""


def run(a, *, ask: Callable[[str], str] = input, ask_secret: Callable[[str], str] = getpass.getpass,
        out: Callable[[str], None] = print) -> int:
    root = Path(a.dir).resolve()
    account, credentials = root / "account.toml", root / "credentials"
    try:
        existing = [str(p) for p in (account, credentials) if p.exists()]
        if existing and not a.force:
            raise InitError(f"already exists: {', '.join(existing)}. Use --force to overwrite the settings")
        given = {"name": (a.name, _name), "app_id": (a.app_id, _app_id), "public_url": (a.public_url, _public_url),
                 "username": (a.username, _username), "panel_url": (a.panel_url, _panel_url)}
        login = getattr(a, "login", None) or "unified"
        unified = login == "unified"
        if unified:
            given["config_id"] = (getattr(a, "config_id", None), _config_id)
        elif getattr(a, "config_id", None):
            raise InitError("--config-id belongs to --login unified")
        secret = a.app_secret
        if a.app_secret_file:
            try:
                secret = Path(a.app_secret_file).read_text(encoding="utf-8").strip()
            except (OSError, ValueError):
                raise InitError("cannot read --app-secret-file") from None
        v = {key: check(value) for key, (value, check) in given.items() if value is not None}
        if secret is not None:
            secret = _app_secret(secret)
        questions = (
            ("name", "Short name for this account, for example mybrand: "),
            ("username", "Instagram username that will be connected (Enter to accept any): "),
            ("app_id", "App ID (App settings > Basic): " if unified else
             "Instagram app ID (Instagram > API setup with Instagram login): "),
            *([("config_id", "Configuration ID (Facebook Login for Business > Configurations): ")] if unified else []),
            ("public_url", "Public HTTPS address of this server, for example https://bot.example.com: "),
        )
        interactive = secret is None or any(
            k not in v for k in ("name", "app_id", "public_url", *(["config_id"] if unified else [])))
        for key, prompt in questions:
            if key not in v:
                if key == "username" and not interactive:
                    v[key] = ""
                else:
                    v[key] = _ask(prompt, given[key][1], ask, out)
        if secret is None:
            secret = _ask(f"{'App' if unified else 'Instagram app'} secret (not shown while you type): ", _app_secret, ask_secret, out)
        v.setdefault("panel_url", "http://127.0.0.1:8702")
        v["dry_run"], v["login"] = a.dry_run, login
        for key, usual in (("listen_port", 8701), ("control_port", 8702), ("router_name", ""), ("static_dir", None)):
            v[key] = getattr(a, key, usual)         # only `router add` sets them

        verify_token = secrets.token_urlsafe(24)
        root.mkdir(parents=True, exist_ok=True)
        credentials.mkdir(mode=0o700, exist_ok=True)
        os.chmod(credentials, 0o700)
        # The empty access_token means "not connected yet"; systemd's LoadCredential needs the file to exist.
        files = {"app_secret": secret, "verify_token": verify_token}
        if not (credentials / "access_token").exists():
            files["access_token"] = ""
        for name, value in files.items():
            write_private(credentials / name, value.encode("ascii"))
        write_private(account, _account_toml(v, root, a.docker).encode("utf-8"))
        os.chmod(account, 0o644)
        if a.docker and hasattr(os, "geteuid") and os.geteuid() == 0:
            for path in (credentials, *credentials.iterdir()):
                os.chown(path, *CONTAINER_USER)
            owner = root.stat()                 # the person on the host keeps the settings file
            os.chown(account, owner.st_uid, owner.st_gid)
    except InitError as exc:
        out(f"dmtrigger init: {exc}")
        return 1
    except OSError as exc:
        out(f"dmtrigger init: cannot write to {root}: {exc.strerror}")
        return 1

    start = ("docker compose up -d --build\n"
             "  docker compose exec dmtrigger dmtrigger --socket /run/dmtrigger/admin.sock token create owner --scope admin"
             if a.docker else
             f'dmtrigger serve --account "{account}" --secrets "{credentials}"\n'
             f'  dmtrigger --socket "{root / "run" / "admin.sock"}" token create owner --scope admin')
    out(f"""Settings are in {account.name} and {credentials.name}/ (keep that folder private).

{dashboard_text(v["public_url"], verify_token, login)}

Start the service first: Meta checks the webhook address when you save it.
  {start}
Then open {v["panel_url"]}, sign in with the token from the second command, and connect Instagram in the settings.""")
    return 0
