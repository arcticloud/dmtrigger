"""Per-account settings (TOML, no secrets) and secrets (systemd credentials directory)."""
from __future__ import annotations

import ipaddress
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .outbound_http import check_host

_ID = re.compile(r"^[0-9]{5,25}$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ROUTER_NAME = re.compile(r"[a-z0-9_-]{1,32}")
_VERSION = re.compile(r"^v[0-9]{2}\.[0-9]$")
_URL_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)*")
LOGIN_HOSTS = {"facebook": "https://graph.facebook.com", "instagram": "https://graph.instagram.com",
               "unified": "https://graph.facebook.com"}
PANEL_LOGINS = ("unified", "instagram")                    # the account signs in through the panel
PAYMENT_PROVIDERS = ("stripe", "prodamus", "generic")       # credential files payment_<name>, see payments.py
CHANNELS = ("instagram", "telegram", "messenger", "whatsapp", "tiktok", "vk", "max", "web")
_ACCOUNT_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}")      # TikTok ids can start with "_"
_HEX = re.compile(r"[0-9a-fA-F]+")
_CONTROL_KEYS = frozenset(("port", "host", "origins", "static_dir"))


@dataclass(frozen=True)
class Limits:
    private_replies_per_hour: int = 90      # Meta documents 750, Instagram blocked accounts at ~85-134
    private_replies_max_per_hour: int = 0   # above the line before: climb to it step by step (ramp.py); 0 = stay
    dms_per_hour: int = 600                 # answers, manual replies and API sends; Meta documents no hourly DM limit
    campaign_dms_per_hour: int = 200        # broadcasts and sequences, counted apart so that answers never wait for them
    sends_min_gap_s: float = 1.5            # between any two Graph sends of this account
    messages_per_hour: int = 0              # greetings and DMs together, see Worker.blocked_kinds; 0 = off
    comment_replies_per_hour: int = 120
    hide_comments_per_hour: int = 60        # spam under posts; Meta documents no limit of its own for hiding
    rate_limit_pause_s: int = 15 * 60       # after a Meta rate-limit refusal
    rate_limit_jitter_s: int = 120
    block_pause_s: int = 30 * 60            # after a burst of 2534001 refusals
    block_burst: int = 3
    block_window_s: int = 10 * 60
    follow_gate: bool = False               # off: the material goes to everyone who pressed
    soft_ask: tuple[str, ...] = ()          # without the gate: button titles under one soft ask to follow; each gives the material
    dm_keyword_cooldown_s: int = 10 * 60    # same person, same word, written in DM again
    catchup_after_s: int = 15 * 60          # re-try a refused greeting once, not earlier than this
    catchup_per_hour: int = 30
    catchup_gap_s: tuple[int, int] = (20, 40)
    reconcile_every_s: int = 15 * 60        # poll comments for lost webhooks
    reconcile_lookback_s: int = 72 * 3600
    reconcile_grace_s: int = 120            # give the webhook a chance first
    reconcile_media: int = 10                # newest posts
    reconcile_post_days: int = 7             # posts older than this many days are not read, each one costs a request
    reconcile_comment_pages: int = 4         # per post; 4 pages of 50 = 200 newest comments by default
    reconcile_comment_page_size: int = 50

    @property
    def follow_step(self) -> str:
        """What stands between the greeting button and the material: "gate", "soft_ask" or "none"."""
        return "gate" if self.follow_gate else "soft_ask" if self.soft_ask else "none"

    def __post_init__(self) -> None:
        titles = self.soft_ask
        if (not isinstance(titles, (list, tuple)) or len(titles) > 3
                or any(not isinstance(t, str) or not 1 <= len(t.strip()) <= 20 for t in titles)):
            raise ValueError("soft_ask must be a list of up to 3 button titles, 1-20 characters each")
        object.__setattr__(self, "soft_ask", tuple(titles))
        for name in ("dms_per_hour", "campaign_dms_per_hour"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 0:
                raise ValueError(f"{name} must be a whole number, 0 for no limit")
        top = self.private_replies_max_per_hour
        if type(top) is not int or not 0 <= top <= 750:
            raise ValueError("private_replies_max_per_hour must be a whole number in 0..750, 0 to keep the cap fixed")
        if type(self.messages_per_hour) is not int or not 0 <= self.messages_per_hour <= 10_000:
            raise ValueError("messages_per_hour must be a whole number in 0..10000, 0 for no limit")
        if type(self.reconcile_comment_pages) is not int or not 1 <= self.reconcile_comment_pages <= 20:
            raise ValueError("reconcile_comment_pages must be an integer in 1..20")
        if type(self.reconcile_comment_page_size) is not int or not 1 <= self.reconcile_comment_page_size <= 50:
            raise ValueError("reconcile_comment_page_size must be an integer in 1..50")
        if type(self.reconcile_post_days) is not int or not 1 <= self.reconcile_post_days <= 3650:
            raise ValueError("reconcile_post_days must be a whole number in 1..3650")


@dataclass(frozen=True)
class Control:
    port: int
    host: str = "127.0.0.1"
    origins: tuple[str, ...] = ()
    static_dir: Path | None = None


# Kept as a descriptive alias for callers that prefer the explicit name.
ControlConfig = Control


AI_PROVIDERS = ("ollama", "openai_compatible")
_PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


@dataclass(frozen=True)
class AI:
    """The language model of the `ai_answer` step. Without the table [ai] there is none."""
    provider: str
    url: str                     # up to the part both providers share: http://127.0.0.1:11434, https://host/v1
    model: str
    daily_limit: int = 200       # calls to the model in one day (UTC), tests in the panel included
    timeout_s: int = 30
    per_person_limit: int = 20   # questions of one person that reach the model within 24 hours

    def __post_init__(self) -> None:
        if self.provider not in AI_PROVIDERS:
            raise ValueError(f"ai.provider must be one of {', '.join(AI_PROVIDERS)}")
        if check_base_url(self.url, "ai.url", schemes=("https", "http")) != self.url:
            raise ValueError("ai.url must not end with a slash")
        if urlsplit(self.url).scheme == "http":
            self._check_plain_http(urlsplit(self.url).hostname or "")
        if (not isinstance(self.model, str) or not 1 <= len(self.model) <= 200 or not self.model.isascii()
                or not self.model.isprintable() or " " in self.model):
            raise ValueError("ai.model must be the name of a model")
        if type(self.daily_limit) is not int or not 1 <= self.daily_limit <= 100_000:
            raise ValueError("ai.daily_limit must be a whole number from 1 to 100000")
        if type(self.per_person_limit) is not int or not 1 <= self.per_person_limit <= 100_000:
            raise ValueError("ai.per_person_limit must be a whole number from 1 to 100000")
        if type(self.timeout_s) is not int or not 1 <= self.timeout_s <= 60:
            raise ValueError("ai.timeout_s must be a whole number of seconds from 1 to 60")

    def _check_plain_http(self, host: str) -> None:
        """Without encryption only inside this machine, and for Ollama inside the owner's own network."""
        try:
            ip = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
        except ValueError:
            ip = None
        if ip is not None and ip.is_loopback:
            return
        if self.provider != "ollama":
            raise ValueError("ai.url must start with https:// unless the model runs on this machine")
        if ip is None or not any(ip in network for network in _PRIVATE):
            raise ValueError("ai.url with http:// must hold the address of this machine or a private IP address")


def _load_ai(raw: object) -> AI | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("ai must be a table")
    if unknown := raw.keys() - AI.__dataclass_fields__.keys():
        raise ValueError(f"unknown ai keys: {', '.join(sorted(unknown))}")
    if missing := {"provider", "url", "model"} - raw.keys():
        raise ValueError(f"ai needs {', '.join(sorted(missing))}")
    return AI(**{**raw, "url": raw["url"].rstrip("/") if isinstance(raw["url"], str) else raw["url"]})


@dataclass(frozen=True)
class PanelAccount:
    name: str
    url: str                     # normalised by panel_address()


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
    track_links: bool = False    # link buttons of flows lead through public_url, so that clicks are counted
    limits: Limits = field(default_factory=Limits)
    control: Control | None = None
    http_hosts: tuple[str, ...] = ()
    retention_days: int = 365    # messages and personal events older than this are removed; 0 keeps them for good
    login: str = "facebook"      # which Meta login issued the token: decides host, app id/secret and token refresh
    config_id: str = ""          # Facebook Login for Business configuration, only with login = "unified"
    public_url: str = ""         # HTTPS base of the public (webhook) listener, no trailing slash
    panel_url: str = ""          # where the web panel lives when it is not on the same origin as public_url
    channel: str = "instagram"   # which messenger; ig_user_id then holds the id of our account there
    options: dict = field(default_factory=dict)      # the table named after the channel, checked by its class
    ai: AI | None = None         # the model behind AI answers, off without the table [ai]
    panel_accounts: tuple[PanelAccount, ...] = ()    # panels between which one key may switch; may name this one too
    panel_add: bool = False      # the owner may ask for another account in the panel: somebody here sets it up
    panel_profile: str = ""      # where people sign in with an e-mail and open their accounts (profile.py)
    router_name: str = ""        # the name of this instance in router.toml, when it runs behind router.py

    @property
    def counts_links(self) -> bool:
        return self.track_links and bool(self.public_url)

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
    refresh_token: str = field(default="", repr=False)      # only channels whose access tokens are short-lived
    payments: dict[str, str] = field(default_factory=dict, repr=False)      # provider: what it signs with
    ai_key: str = field(default="", repr=False)             # key of the model behind AI answers, when it needs one
    panel_secret: str = field(default="", repr=False)       # the same in all accounts of one panel (panel_tickets.py)

    @property
    def signing_secrets(self) -> tuple[str, ...]:
        # an empty secret must never sign anything
        return tuple(secret for secret in (self.app_secret, self.meta_app_secret) if secret)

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


PANEL_ADDRESS_MAX = 256     # a ticket carries a list of these and has to stay within panel_tickets.MAX_LEN


def panel_address(value: object, name: str) -> str:
    """One spelling per panel, because a ticket names it as text. No ticket goes over plain http to another computer."""
    value = check_base_url(value, name, schemes=("https", "http"))
    parsed = urlsplit(value)
    if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError(f"{name} must start with https://, only an address on this computer may start with http://")
    host = parsed.netloc.lower().removesuffix(":443" if parsed.scheme == "https" else ":80")
    address = f"{parsed.scheme}://{host}{parsed.path}"
    if len(address) > PANEL_ADDRESS_MAX:
        raise ValueError(f"{name} must have at most {PANEL_ADDRESS_MAX} characters")
    return address


def _load_panel_accounts(raw: object, *, panel_url: object) -> tuple[PanelAccount, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ValueError("panel must be a table")
    if unknown := set(raw) - {"accounts", "add_accounts", "profile"}:
        raise ValueError(f"unknown panel keys: {', '.join(sorted(unknown))}")
    if type(raw.get("add_accounts", False)) is not bool:
        raise ValueError("panel.add_accounts must be true or false")
    entries = raw.get("accounts", [])
    if not isinstance(entries, list):
        raise ValueError("panel.accounts must be an array of tables")
    found = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"name", "url"}:
            raise ValueError("every entry of panel.accounts needs name and url, and nothing else")
        name = entry["name"].strip() if isinstance(entry["name"], str) else ""
        if not 1 <= len(name) <= 60 or not name.isprintable():
            raise ValueError("panel.accounts: a name must have 1 to 60 printable characters")
        found.append(PanelAccount(name, panel_address(entry["url"], "panel.accounts url")))
    if len({account.url for account in found}) != len(found):
        raise ValueError("panel.accounts names the same url twice")
    if found:
        if not panel_url:
            raise ValueError("panel.accounts needs panel_url, the address under which the browser opens this panel")
        # Programs name an account by its address without the scheme (api_accounts.py), so that has to be unique too.
        urls = {panel_address(panel_url, "panel_url"), *(account.url for account in found)}
        if len({url.split("://", 1)[1] for url in urls}) != len(urls):
            raise ValueError("panel.accounts names the same address with http and with https")
    return tuple(found)


def _load_panel_profile(raw: object, *, panel_url: object, accounts: tuple[PanelAccount, ...]) -> str:
    """The profile signs people in here like a listed account, so it must not be mistaken for one."""
    if not raw or "profile" not in raw:
        return ""
    profile = panel_address(raw["profile"], "panel.profile")
    if not panel_url:
        raise ValueError("panel.profile needs panel_url, the address under which the browser opens this panel")
    taken = {panel_address(panel_url, "panel_url"), *(account.url for account in accounts)}
    if profile.split("://", 1)[1] in {url.split("://", 1)[1] for url in taken}:
        raise ValueError("panel.profile must differ from panel_url and from every url in panel.accounts")
    return profile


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


def _instagram_ids(raw: dict, login: str) -> tuple[str, str, str]:
    if not _ID.match(str(raw["app_id"])):
        raise ValueError("bad app_id")
    # A login through the panel reports the account id itself; with a token from the server it has to be configured.
    ig_user_id = str(raw["ig_user_id"] if login == "facebook" else raw.get("ig_user_id", ""))
    if not _ID.match(ig_user_id) and (ig_user_id or login == "facebook"):
        raise ValueError("bad ig_user_id")
    username = str(raw["username"] if login == "facebook" else raw.get("username", "")).lstrip("@")
    return str(raw["app_id"]), ig_user_id, username


def load_account(path: Path, *, state_dir: str | None = None, runtime_dir: str | None = None) -> Account:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    name = str(raw["name"])
    if not _NAME.match(name):
        raise ValueError(f"bad account name {name!r}")
    login = raw.get("login")
    if login is not None and login not in LOGIN_HOSTS:
        raise ValueError('login must be "unified", "instagram" or "facebook"')
    host = str(raw.get("graph_host", LOGIN_HOSTS[login or "facebook"]))
    if host not in LOGIN_HOSTS.values():
        raise ValueError("graph_host must be a Meta Graph host")
    if login is None:
        login = "instagram" if host == LOGIN_HOSTS["instagram"] else "facebook"
    elif host != LOGIN_HOSTS[login]:
        raise ValueError(f'graph_host does not belong to login = "{login}"')
    config_id = str(raw.get("config_id", ""))
    if login == "unified" and not _ID.match(config_id):
        raise ValueError('login = "unified" needs config_id, the number of the configuration in Facebook Login for Business')
    if config_id and login != "unified":
        raise ValueError('config_id is a setting of login = "unified"')
    channel = raw.get("channel", "instagram")
    if channel not in CHANNELS:
        raise ValueError(f"channel must be one of {', '.join(CHANNELS)}")
    options = raw.get(channel, {}) if channel != "instagram" else {}
    if not isinstance(options, dict):
        raise ValueError(f"{channel} must be a table")
    if channel == "instagram":
        app_id, ig_user_id, username = _instagram_ids(raw, login)
    else:
        if "login" in raw:
            raise ValueError("login is a setting of Instagram accounts")
        app_id, ig_user_id = str(raw.get("app_id", "")), raw.get("account_id")
        if app_id and not _ACCOUNT_ID.fullmatch(app_id):
            raise ValueError("bad app_id")
        if not isinstance(ig_user_id, str) or not _ACCOUNT_ID.fullmatch(ig_user_id):
            raise ValueError("bad account_id")
        username = str(raw.get("username", "")).lstrip("@")
    version = str(raw.get("graph_version", "v24.0"))
    if not _VERSION.match(version):
        raise ValueError("bad graph_version")
    limits = Limits(**raw.get("limits", {}))
    retention_days = raw.get("retention_days", 365)
    if type(retention_days) is not int or retention_days < 0:
        raise ValueError("retention_days must be a whole number of days, 0 to keep everything")
    listen_port = int(raw.get("listen_port", 8701))
    control = _load_control(raw.get("control"), listen_port=listen_port, account_dir=path.parent)
    router_name = raw.get("router_name", "")
    if not isinstance(router_name, str) or router_name and not ROUTER_NAME.fullmatch(router_name):
        raise ValueError("router_name is 1 to 32 characters: lower-case letters, digits, - and _")
    if router_name and channel != "instagram":
        # A notice that the app was removed goes to every instance, and the other channels stop sending on any of them.
        raise ValueError("router_name is a setting of Instagram accounts")
    http_hosts = raw.get("http_hosts", [])
    if not isinstance(http_hosts, list):
        raise ValueError("http_hosts must be an array of HTTPS hostnames")
    panel_accounts = _load_panel_accounts(raw.get("panel"), panel_url=raw.get("panel_url"))
    return Account(
        name=name,
        username=username,
        ig_user_id=ig_user_id,
        app_id=app_id,
        graph_host=host,
        graph_version=version,
        listen_host=str(raw.get("listen_host", "127.0.0.1")),
        listen_port=listen_port,
        state_dir=Path(state_dir or os.environ.get("STATE_DIRECTORY") or raw.get("state_dir", "/var/lib/dmtrigger")),
        runtime_dir=Path(runtime_dir or os.environ.get("RUNTIME_DIRECTORY") or raw.get("runtime_dir", "/run/dmtrigger")),
        dry_run=bool(raw.get("dry_run", False)),
        signature=bool(raw.get("signature", False)),
        track_links=bool(raw.get("track_links", False)),
        limits=limits,
        control=control,
        http_hosts=tuple(check_host(host) for host in http_hosts),
        retention_days=retention_days,
        login=login,
        config_id=config_id,
        public_url=check_base_url(raw["public_url"], "public_url") if raw.get("public_url") else "",
        panel_url=(check_base_url(raw["panel_url"], "panel_url", schemes=("https", "http"))
                   if raw.get("panel_url") else ""),
        channel=channel,
        options=options,
        ai=_load_ai(raw.get("ai")),
        panel_accounts=panel_accounts,
        panel_add=(raw.get("panel") or {}).get("add_accounts", False),
        panel_profile=_load_panel_profile(raw.get("panel"), panel_url=raw.get("panel_url"), accounts=panel_accounts),
        router_name=router_name,
    )


def _check_panel_secret(value: str) -> str:
    """At least 32 bytes: 64 hexadecimal digits, or 32 characters of anything else."""
    size = len(value) // 2 if _HEX.fullmatch(value) else len(value.encode())
    if value and size < 32:
        raise RuntimeError("credential panel_secret is too short, create it with: openssl rand -hex 32")
    return value


def _check_private(path: Path) -> None:
    """Whoever reads panel_secret can sign in as the owner of every account that has it."""
    if os.name == "posix" and path.stat().st_mode & 0o026:
        raise RuntimeError(f"other users of this computer can open the credential {path.name}: chmod 600 {path}")


def load_secrets(directory: str | None = None, *, require_token: bool = True,
                 require_app_secret: bool = True, require_verify_token: bool = True) -> Secrets:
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

    ai_key = optional("ai_key")
    if not ai_key.isascii() or not ai_key.isprintable() or " " in ai_key:
        raise RuntimeError("credential ai_key is not a key")

    panel_secret = _check_panel_secret(optional("panel_secret"))
    if panel_secret and str(d) != os.environ.get("CREDENTIALS_DIRECTORY"):
        _check_private(d / "panel_secret")

    return Secrets(
        access_token=read("access_token") if require_token else optional("access_token"), 
        app_secret=read("app_secret") if require_app_secret else optional("app_secret"),
        verify_token=read("verify_token") if require_verify_token else optional("verify_token"),
        alert_webhook=read("alert_webhook") if (d / "alert_webhook").is_file() else None,
        meta_app_secret=optional("meta_app_secret") or None,
        refresh_token=optional("refresh_token"),
        payments={name: secret for name in PAYMENT_PROVIDERS if (secret := optional(f"payment_{name}"))},
        ai_key=ai_key,
        panel_secret=panel_secret,
    )
