"""Per-account settings (TOML, no secrets) and secrets (systemd credentials directory)."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .outbound_http import check_host

_ID = re.compile(r"^[0-9]{5,25}$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_VERSION = re.compile(r"^v[0-9]{2}\.[0-9]$")
_URL_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)*")
LOGIN_HOSTS = {"facebook": "https://graph.facebook.com", "instagram": "https://graph.instagram.com"}
_CONTROL_KEYS = frozenset(("port", "host", "origins", "static_dir"))


@dataclass(frozen=True)
class Limits:
    private_replies_per_hour: int = 90      # Meta documents 750, Instagram blocked accounts at ~85-134
    dms_per_hour: int = 600                 # answers, manual replies and API sends; Meta documents no hourly DM limit
    campaign_dms_per_hour: int = 200        # broadcasts and sequences, counted apart so that answers never wait for them
    sends_min_gap_s: float = 1.5            # between any two Graph sends of this account
    comment_replies_per_hour: int = 120
    rate_limit_pause_s: int = 15 * 60       # after a Meta rate-limit refusal
    rate_limit_jitter_s: int = 120
    block_pause_s: int = 30 * 60            # after a burst of 2534001 refusals
    block_burst: int = 3
    block_window_s: int = 10 * 60
    follow_gate: bool = False               # off: no follow check, one soft ask, material to everyone
    dm_keyword_cooldown_s: int = 10 * 60    # same person, same word, written in DM again
    catchup_after_s: int = 15 * 60          # re-try a refused greeting once, not earlier than this
    catchup_per_hour: int = 30
    catchup_gap_s: tuple[int, int] = (20, 40)
    reconcile_every_s: int = 15 * 60        # poll comments for lost webhooks
    reconcile_lookback_s: int = 72 * 3600
    reconcile_grace_s: int = 120            # give the webhook a chance first
    reconcile_media: int = 10                # newest posts; only those <= 7 days old are read
    reconcile_comment_pages: int = 4         # per post; 4 pages of 50 = 200 newest comments by default
    reconcile_comment_page_size: int = 50

    def __post_init__(self) -> None:
        for name in ("dms_per_hour", "campaign_dms_per_hour"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 0:
                raise ValueError(f"{name} must be a whole number, 0 for no limit")
        if type(self.reconcile_comment_pages) is not int or not 1 <= self.reconcile_comment_pages <= 20:
            raise ValueError("reconcile_comment_pages must be an integer in 1..20")
        if type(self.reconcile_comment_page_size) is not int or not 1 <= self.reconcile_comment_page_size <= 50:
            raise ValueError("reconcile_comment_page_size must be an integer in 1..50")


@dataclass(frozen=True)
class Control:
    port: int
    host: str = "127.0.0.1"
    origins: tuple[str, ...] = ()
    static_dir: Path | None = None


# Kept as a descriptive alias for callers that prefer the explicit name.
ControlConfig = Control


@dataclass(frozen=True)
class Account:
    name: str                    # short id, also the systemd instance name
    username: str                # instagram handle without @
    ig_user_id: str
    app_id: str
    graph_host: str = "https://graph.facebook.com"
    graph_version: str = "v24.0"
    listen_host: str = "127.0.0.1"
    listen_port: int = 8701
    state_dir: Path = Path("/var/lib/dmtrigger")
    runtime_dir: Path = Path("/run/dmtrigger")
    dry_run: bool = False        # log sends instead of calling Meta
    signature: bool = False      # one line about the program under the first flow message a person gets
    limits: Limits = field(default_factory=Limits)
    control: Control | None = None
    http_hosts: tuple[str, ...] = ()
    retention_days: int = 365    # messages and personal events older than this are removed; 0 keeps them for good
    login: str = "facebook"      # which Meta login issued the token: decides host, app id/secret and token refresh
    public_url: str = ""         # HTTPS base of the public (webhook) listener, no trailing slash
    panel_url: str = ""          # where the web panel lives when it is not on the same origin as public_url

    @property
    def db_path(self) -> Path:
        return self.state_dir / "dmtrigger.db"

    @property
    def admin_socket(self) -> Path:
        return self.runtime_dir / "admin.sock"


@dataclass(frozen=True)
class Secrets:
    access_token: str = field(repr=False)
    app_secret: str = field(repr=False)
    verify_token: str = field(repr=False)
    alert_webhook: str | None = field(default=None, repr=False)
    # App settings > Basic secret. Instagram Login apps have a second, separate Instagram app secret (app_secret above)
    # and Meta does not document which of the two signs webhooks, so a signature by either is accepted.
    meta_app_secret: str | None = field(default=None, repr=False)

    @property
    def signing_secrets(self) -> tuple[str, ...]:
        return (self.app_secret, self.meta_app_secret) if self.meta_app_secret else (self.app_secret,)

    def __repr__(self) -> str:  # never leak into logs or tracebacks
        return "Secrets(<redacted>)"


def _validate_control_port(value: object, listen_port: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("control.port must be an integer")
    if not 1 <= value <= 65535:
        raise ValueError("control.port must be between 1 and 65535")
    if value == listen_port:
        raise ValueError("control.port must differ from listen_port")
    return value


def _validate_control_host(value: object) -> str:
    if not isinstance(value, str) or not value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise ValueError("bad control.host")
    return value


def _validate_origin(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("bad control origin")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("bad control origin")
    if "*" in value or "\\" in value or "?" in value or "#" in value:
        raise ValueError("bad control origin")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("bad control origin") from None
    if parsed.scheme not in ("http", "https"):
        raise ValueError("bad control origin")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("bad control origin")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError("bad control origin")
    if parsed.netloc.endswith(":"):
        raise ValueError("bad control origin")
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError("bad control origin")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("bad control origin")
    return value


def check_base_url(value: object, name: str, *, schemes: tuple[str, ...] = ("https",)) -> str:
    """A URL we append paths to: no credentials, query, fragment or odd characters; returned without a final slash."""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    value = value.rstrip("/")
    parsed = urlsplit(value)
    try:
        _validate_origin(f"{parsed.scheme}://{parsed.netloc}")
    except ValueError:
        raise ValueError(f"bad {name}") from None
    if (parsed.scheme not in schemes or not value.isascii() or not _URL_PATH.fullmatch(parsed.path)
            or any(ch in value for ch in "?#\\")):
        raise ValueError(f"{name} must be a plain {' or '.join(schemes)} URL without a query")
    return value


def _load_control(raw: object, *, listen_port: int, account_dir: Path) -> Control | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("control must be a table")
    unknown = set(raw) - _CONTROL_KEYS
    if unknown:
        raise ValueError(f"unknown control keys: {', '.join(sorted(unknown))}")
    if "port" not in raw:
        raise ValueError("control.port is required")
    port = _validate_control_port(raw["port"], listen_port)
    host = _validate_control_host(raw.get("host", "127.0.0.1"))
    raw_origins = raw.get("origins", [])
    if not isinstance(raw_origins, list):
        raise ValueError("control.origins must be a list")
    origins = tuple(_validate_origin(origin) for origin in raw_origins)
    static_dir: Path | None = None
    if "static_dir" in raw:
        raw_static = raw["static_dir"]
        if not isinstance(raw_static, str) or not raw_static:
            raise ValueError("bad control.static_dir")
        path = Path(raw_static)
        if not path.is_absolute():
            path = account_dir / path
        static_dir = path.resolve(strict=False)
    return Control(port=port, host=host, origins=origins, static_dir=static_dir)


def load_account(path: Path, *, state_dir: str | None = None, runtime_dir: str | None = None) -> Account:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    name = str(raw["name"])
    if not _NAME.match(name):
        raise ValueError(f"bad account name {name!r}")
    login = raw.get("login")
    if login is not None and login not in LOGIN_HOSTS:
        raise ValueError('login must be "facebook" or "instagram"')
    host = str(raw.get("graph_host", LOGIN_HOSTS[login or "facebook"]))
    if host not in LOGIN_HOSTS.values():
        raise ValueError("graph_host must be a Meta Graph host")
    if login is None:
        login = "instagram" if host == LOGIN_HOSTS["instagram"] else "facebook"
    elif host != LOGIN_HOSTS[login]:
        raise ValueError(f'graph_host does not belong to login = "{login}"')
    if not _ID.match(str(raw["app_id"])):
        raise ValueError("bad app_id")
    # Instagram Login reports the account id itself; with Facebook Login it has to be configured.
    ig_user_id = str(raw["ig_user_id"] if login == "facebook" else raw.get("ig_user_id", ""))
    if not _ID.match(ig_user_id) and (ig_user_id or login == "facebook"):
        raise ValueError("bad ig_user_id")
    username = str(raw["username"] if login == "facebook" else raw.get("username", "")).lstrip("@")
    version = str(raw.get("graph_version", "v24.0"))
    if not _VERSION.match(version):
        raise ValueError("bad graph_version")
    limits = Limits(**raw.get("limits", {}))
    retention_days = raw.get("retention_days", 365)
    if type(retention_days) is not int or retention_days < 0:
        raise ValueError("retention_days must be a whole number of days, 0 to keep everything")
    listen_port = int(raw.get("listen_port", 8701))
    control = _load_control(raw.get("control"), listen_port=listen_port, account_dir=path.parent)
    http_hosts = raw.get("http_hosts", [])
    if not isinstance(http_hosts, list):
        raise ValueError("http_hosts must be an array of HTTPS hostnames")
    return Account(
        name=name,
        username=username,
        ig_user_id=ig_user_id,
        app_id=str(raw["app_id"]),
        graph_host=host,
        graph_version=version,
        listen_host=str(raw.get("listen_host", "127.0.0.1")),
        listen_port=listen_port,
        state_dir=Path(state_dir or os.environ.get("STATE_DIRECTORY") or raw.get("state_dir", "/var/lib/dmtrigger")),
        runtime_dir=Path(runtime_dir or os.environ.get("RUNTIME_DIRECTORY") or raw.get("runtime_dir", "/run/dmtrigger")),
        dry_run=bool(raw.get("dry_run", False)),
        signature=bool(raw.get("signature", False)),
        limits=limits,
        control=control,
        http_hosts=tuple(check_host(host) for host in http_hosts),
        retention_days=retention_days,
        login=login,
        public_url=check_base_url(raw["public_url"], "public_url") if raw.get("public_url") else "",
        panel_url=(check_base_url(raw["panel_url"], "panel_url", schemes=("https", "http"))
                   if raw.get("panel_url") else ""),
    )


def load_secrets(directory: str | None = None, *, require_token: bool = True) -> Secrets:
    """Secrets come from systemd LoadCredential= ($CREDENTIALS_DIRECTORY) or an explicit directory.

    Without ``require_token`` a missing or empty access_token file means "not connected yet".
    """
    d = Path(directory or os.environ.get("CREDENTIALS_DIRECTORY") or "")
    if not str(d) or not d.is_dir():
        raise RuntimeError("no credentials directory (set CREDENTIALS_DIRECTORY or --secrets)")

    def read(name: str) -> str:
        value = (d / name).read_text(encoding="utf-8").strip()
        if not value:
            raise RuntimeError(f"credential {name} is empty")
        return value

    def optional(name: str) -> str:
        path = d / name
        return path.read_text(encoding="utf-8").strip() if path.is_file() else ""

    return Secrets(
        access_token=read("access_token") if require_token else optional("access_token"), app_secret=read("app_secret"), verify_token=read("verify_token"),
        alert_webhook=read("alert_webhook") if (d / "alert_webhook").is_file() else None,
        meta_app_secret=optional("meta_app_secret") or None,
    )
