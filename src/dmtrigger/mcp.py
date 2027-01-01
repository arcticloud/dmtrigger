"""MCP server for coding agents (Claude Code, Codex, Cursor): build, test and publish funnels in one conversation.

It speaks JSON-RPC over stdin and stdout, one message per line, and reaches a running instance through its REST API
with an ordinary API token. The token decides what is possible: `read` lets an agent look, `draft` lets it prepare
drafts, `write` lets it publish. One key may open several accounts (Hub).
Conversations and contacts are not exposed, so a stranger's message can never become an instruction for the agent.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import sys
import time
import urllib.error
import urllib.request
from functools import partial
from typing import Any, BinaryIO, Callable, NamedTuple
from urllib.parse import urlsplit

from . import flow_library
from .api_tokens import ROLES
from .contact_attributes import _KEY_RE as _REGISTRY_KEY
from .flow_check import check
from .flow_review import _readable
from .flow_share import field_types
from .flow_spec import ValidationError, asked_links, asks_hours, parse_spec, product_buttons
from .runtime import simulate
from .texts import _KEY as _WORD_KEY

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_FLOW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_REVISION = re.compile(r"[0-9a-f]{32}")
_MAX_ANSWER = 16 * 1024 * 1024
_PEOPLE = frozenset(ROLES.values())
_NOT_FOR_AGENTS = frozenset(("publish_flow", "delete_flow", "publish_word", "switch_word", "status"))
_ABOUT = (
    "Funnels for Instagram: a person comments a code word and gets an answer in direct messages. "
    "Call list_accounts first: with several accounts every tool but list_templates needs `account`, and every answer "
    "names the account it used. "
)
_HONEST = "Never invent links, prices or promises; ask the owner for them."
INSTRUCTIONS = _ABOUT + (
    "Start with list_templates and create_flow, show the owner the conversation it returns, fix what check_flow "
    "finds, and call publish_flow only after the owner agrees: from that moment real people get these messages. "
    "A code word goes the same way: save_word, then publish_word. "
) + _HONEST
DRAFT_INSTRUCTIONS = _ABOUT + (
    "Your key prepares drafts and nothing else: make them with create_flow, save_flow or save_word, show the person "
    "the conversation and give them the review_at address. A person publishes in the panel. Never ask for another key. "
) + _HONEST


class ToolError(Exception):
    """The call cannot be done; the text tells the agent what to change."""


class Unreachable(ToolError):
    """Nothing came back from the server, so what this key may do is not known either."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                     # a redirect would carry the token to another address


class Api:
    """The few REST calls the tools need. Connects on the first call, so templates work without a server."""

    def __init__(self, url: str, token: str | None, *, timeout: float = 20):
        try:
            parts = urlsplit(url)
            host, _ = parts.hostname or "", parts.port
        except ValueError:
            raise ToolError("DMTRIGGER_URL is not a valid address") from None
        if parts.scheme not in ("http", "https") or not host or parts.username or parts.query or parts.fragment:
            raise ToolError("DMTRIGGER_URL must look like http://127.0.0.1:8702")
        if parts.scheme == "http" and not _loopback(host):
            raise ToolError("DMTRIGGER_URL must use https, or http on this computer only: the token would travel in the open")
        self.base, self.token, self.timeout = url.rstrip("/"), token, timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect, *self._handlers())

    def _handlers(self) -> tuple[urllib.request.BaseHandler, ...]:
        """What a subclass puts in place of the usual handlers."""
        return ()

    def __call__(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> Any:
        if not self.token:
            raise ToolError("No API token. Create one with `dmtrigger --socket <admin.sock> token create agent --scope write` "
                            "and pass it in DMTRIGGER_TOKEN")
        return self._send(method, path, body, {**(headers or {}), "Authorization": f"Bearer {self.token}"})

    def enter(self, ticket: str) -> str:
        """The key that a ticket of another panel gives here: the one request that goes without a key."""
        return self._send("POST", "/api/v1/accounts/enter", {"ticket": ticket}, {})["token"]

    def _send(self, method: str, path: str, body: Any, headers: dict[str, str]) -> Any:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers["Accept"] = "application/json"
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            try:
                with self.opener.open(request, timeout=self.timeout) as answer:
                    raw, status = answer.read(_MAX_ANSWER + 1), answer.status
            except urllib.error.HTTPError as exc:
                status = exc.code
                try:
                    raw = exc.read(_MAX_ANSWER + 1)
                except (OSError, http.client.HTTPException):
                    if status != 401:
                        raise
                    raw = b""               # the status alone says that the key is refused
        except (OSError, http.client.HTTPException) as exc:
            raise Unreachable(f"dmtrigger does not answer at {self.base}: {getattr(exc, 'reason', exc)}") from None
        except ValueError:          # its text would repeat the header with the token
            raise ToolError(f"No request can be made to {self.base}: check the address and the token") from None
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or len(raw) > _MAX_ANSWER:
            if status == 401:               # whatever the body, so that a sign-in elsewhere is renewed
                raise ApiError(401, "unauthorized", "dmtrigger refused the key")
            kind = Unreachable if status in (502, 503, 504) else ToolError
            raise kind(f"dmtrigger answered with status {status} and no readable JSON; check DMTRIGGER_URL")
        if not answer.get("ok"):
            error = answer.get("error") if isinstance(answer.get("error"), dict) else {}
            raise ApiError(status, str(error.get("code", "error")), str(error.get("message", "request failed")),
                           error.get("details"))
        return answer.get("data")


class ApiError(ToolError):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        self.status, self.code, self.message = status, code, message
        extra = f" {json.dumps(details, ensure_ascii=False)}" if details else ""
        super().__init__(f"{message} ({code}){extra}")


def _no_route(exc: ApiError) -> bool:
    """What a server answers for a route it lacks. A missing flow or word says which one."""
    return (exc.status, exc.code, exc.message) == (404, "not_found", "Not found")


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class At(NamedTuple):
    """One account, resolved: where the calls of one tool go."""
    id: str
    url: str | None
    api: Callable[..., Any]

    def answer(self, result: Any) -> dict:
        return {"account": self.id, "result": result}

    def review_at(self, kind: str, name: str) -> str | None:
        return f"{self.url}/#/{kind}/{name}" if self.url else None


class Hub:
    """The accounts behind one key: the home panel and those it signs tickets for."""

    def __init__(self, api: Callable[..., Any], make: Callable[..., Any] = Api):
        self.api, self.make = api, make
        self._role: str | None = None
        self._others: dict[str, Any] = {}       # by address: signed in with a ticket, the key stays in memory

    def role(self) -> str:
        """Empty when the server answers but does not tell. An unreachable one raises and is asked again."""
        if self._role is None:
            try:
                self._role = str(self.api("GET", "/api/v1/me")["role"])
            except Unreachable:
                raise
            except (ToolError, KeyError, TypeError):
                self._role = ""
        return self._role

    def accounts(self) -> list[dict]:
        return [{**item, "name": item["name"] or item["id"]} for item in self._listed()]

    def _listed(self) -> list[dict]:
        """As accounts(), but a missing name stays empty: the id shown in its place must not match as a name."""
        try:
            data = self.api("GET", "/api/v1/accounts")
        except ApiError as exc:
            if not _no_route(exc):
                raise
            return [{"id": "local", "name": "local", "url": None, "current": True}]
        # a key that gets no ticket has nothing but its own account
        others = data["accounts"] if data.get("shared", True) else []
        return [{"id": item.get("id") or (item["url"] or "local").split("://", 1)[-1],
                 "name": str(item.get("name") or "").strip(), "url": item["url"],
                 **({"channel": item["channel"]} if "channel" in item else {}), "current": item is data["current"]}
                for item in (data["current"], *others)]

    def api_for(self, account: str | None) -> At:
        """The account a tool works in, decided before anything is sent to it."""
        known = self._listed()
        found = known if account is None else self._meant(known, account)
        if len(found) != 1:
            why = "Several accounts are open to this key" if account is None else f"No single account is {account!r}"
            # an id that fits two accounts would be refused again, so then the reader is not sent to the id
            if any(len(self._meant(known, item["id"])) > 1 for item in known):
                how = "as account a name or id that only one of them has"
            else:
                how = "account" if account is None else "its id"
            listed = ", ".join(f"{item['id']} ({item['name'] or item['id']})" for item in known)
            raise ToolError(f"{why}, pass {how}. Accounts: {listed}")
        item = found[0]
        api = self.api if item["current"] else partial(self._elsewhere, item["url"])
        return At(item["id"], item["url"], api)

    @staticmethod
    def _meant(known: list[dict], account: str) -> list[dict]:
        """By id and by name together: a text that is the id of one account and the name of another chooses neither."""
        given = account.strip()
        name = given.casefold()
        return [item for item in known if item["id"] == given or (name and item["name"].casefold() == name)]

    def _elsewhere(self, url: str, method: str, path: str, body: Any = None, headers: dict | None = None) -> Any:
        for last in (False, True):
            api = self._others.get(url) or self._enter(url)
            try:
                return api(method, path, body, headers)
            except ApiError as exc:     # 401 comes before anything is done, so asking again is safe
                if exc.status != 401:
                    raise
                self._refused(url)
                if last:
                    raise

    def _refused(self, url: str) -> None:
        self._others.pop(url, None)             # a refused session is never used again

    def _enter(self, url: str) -> Any:
        try:
            ticket = self.api("POST", "/api/v1/accounts/ticket", {"url": url})["ticket"]
            api = self.make(url, None)          # checks the address as it does that of the home panel
            api.token = api.enter(ticket)
        except ToolError as exc:                # no ApiError: nobody may read it as an answer of the account itself
            raise ToolError(f"Could not sign in to the account at {url}: {exc}") from None
        self._others[url] = api
        return api


def _talk(result: dict, since: float = 0) -> list[dict]:
    """The simulated conversation the way the owner reads it."""
    where = {"private_reply": "direct message", "dm": "direct message", "comment_reply": "reply under the comment"}
    out = []
    for item in result["messages"]:
        line = {"where": where.get(item["delivery"], item["delivery"]), "step": item["node_id"], "text": item["text"],
                "after_seconds": round(item["at"] - since)}
        buttons = item.get("buttons", []) + item.get("quick_replies", [])
        buttons += [button for card in item.get("cards", []) for button in card.get("buttons", [])]
        if buttons:
            line["buttons"] = [{key: button[key] for key in ("id", "title", "url") if key in button} for button in buttons]
        out.append(line)
    return out


def _uses(spec: dict) -> set[str]:
    """Tags a flow puts on or takes off; they have to exist before it runs, as its fields (`field_types`) do."""
    return {action["tag"] for node in spec["nodes"].values() for action in node.get("actions", [])
            if action["type"] in ("add_tag", "remove_tag")}


def _written(spec: dict) -> set[str]:
    """Fields a flow puts a value into: only there does the type of a field that exists matter."""
    nodes = spec["nodes"].values()
    return ({action["field"] for node in nodes for action in node.get("actions", []) if action["type"] == "set_field"}
            | {node["save_to"][len("field."):] for node in nodes if node.get("save_to", "").startswith("field.")})


def _refuse_keys(spec: dict) -> None:
    """A tag or field the registry would refuse must stop the save: afterwards the draft is already stored."""
    for kind, keys in (("tag", _uses(spec)), ("field", field_types(spec))):
        for key in sorted(keys):
            if not _REGISTRY_KEY.fullmatch(key):
                raise ToolError(f"Nothing was saved: {key!r} cannot be the key of a {kind}. A key starts with a latin "
                                "letter or digit and has at most 40 latin letters, digits, '_' and '-'")


def _over(replace: bool, revision: str | None) -> str | None:
    """The revision to write over, None for a new flow. Asked for before anything is sent."""
    if replace and revision is None:
        raise ToolError("replace: true needs revision: call get_flow and pass the revision it returns")
    return revision if replace else None


def _saved(at: At, flow: dict) -> dict:
    return {"id": flow["id"], "status": "draft, nobody gets it until it is published", "revision": flow["revision"],
            "review_at": at.review_at("flows", flow["id"])}


def _word(at: At, method: str, path: str, body: Any = None) -> Any:
    try:
        return at.api(method, path, body)
    except ApiError as exc:
        if not _no_route(exc):
            raise
        raise ToolError("No code words here: only Instagram accounts have them, and an older server does not "
                        "list them") from None


class Tools:
    def __init__(self, api: Callable[..., Any], make: Callable[..., Any] = Api):
        self.hub = Hub(api, make)

    def hidden(self) -> frozenset[str]:
        """The tools this key is not shown and cannot call. A server started without a key shows them all."""
        if getattr(self.hub.api, "token", 0) in (None, "") or self.hub.role() in _PEOPLE:
            return frozenset()
        return _NOT_FOR_AGENTS

    def _flow(self, at: At, flow_id: str) -> dict:
        return at.api("GET", f"/api/v1/flows/{flow_id}")

    def _flows(self, at: At) -> list[dict]:
        out: list[dict] = []
        while True:
            page = at.api("GET", f"/api/v1/flows?limit=200&offset={len(out)}")
            out += page
            if len(page) < 200:
                return out

    def _check(self, at: At, flow_id: str, lang: str, revision: str | None = None) -> list[dict]:
        """With `revision` the findings are about that draft only: another one is a conflict."""
        try:
            return at.api("GET", f"/api/v1/flows/{flow_id}/check?lang={lang}", None,
                          {} if revision is None else {"If-Match": revision})
        except ApiError as exc:
            if not _no_route(exc):
                raise
        try:
            flow = self._flow(at, flow_id)
            if revision is not None and flow["revision"] != revision:
                raise ApiError(409, "conflict", "the draft was changed since this revision")
            # An unfinished draft cannot be walked: name what it lacks, as /check does.
            blocking = [issue for issue in flow.get("issues") or () if issue["blocking"]]
            if blocking:
                return [{"level": "error", "rule": "unfinished", "text": f"{issue['path']}: {issue['message']}"}
                        for issue in blocking]
            return self._check_here(at, flow["draft"], lang)
        except ApiError as exc:
            if exc.status != 403:
                raise
            raise ToolError("The check is not available: this server has no check of its own, and this key may not "
                            "read what the check needs") from None

    def _check_here(self, at: At, spec: dict, lang: str) -> list[dict]:
        """For an older server: put the findings together from what it does tell."""
        hours_set = not any(map(asks_hours, spec["nodes"].values())) or at.api("GET", "/api/v1/hours") is not None
        counted = (not any(map(asked_links, spec["nodes"].values()))
                   or at.api("GET", "/api/v1/connection")["track_links"])
        others = [other for flow in self._flows(at) if (other := _readable(flow["draft"]))]   # as the server does
        return check(spec, others, lang=lang, hours_set=hours_set, links_counted=counted, unpaid=self._unpaid(at, spec))

    def _unpaid(self, at: At, spec: dict) -> list[str]:
        if not any(map(product_buttons, spec["nodes"].values())):
            return []
        ready = {item["id"] for item in at.api("GET", "/api/v1/payments")["providers"] if item["has_secret"]}
        return [item["id"] for item in at.api("GET", "/api/v1/payment-products") if item["provider"] not in ready]

    def _advice(self, at: At, flow_id: str, revision: str, lang: str) -> list[dict]:
        """The check after a save: the draft is stored, so a check that fails must not read as a failed save."""
        try:
            found = self._check(at, flow_id, lang, revision)
            now = self._flow(at, flow_id)["revision"]      # an older server ignores the revision sent to its check
        except ToolError as exc:
            if not (isinstance(exc, ApiError) and exc.code == "conflict"):
                return [{"level": "warn", "rule": "unavailable", "text": str(exc)}]
            now = None
        except Exception as exc:        # the draft is stored whatever broke here
            print(f"dmtrigger mcp: check after a save: {type(exc).__name__}", file=sys.stderr)
            return [{"level": "warn", "rule": "unavailable",
                     "text": "The draft is saved, but the check failed, so nothing is known about it"}]
        if now != revision:
            return [{"level": "warn", "rule": "changed", "text": "Somebody changed this draft after the save, so it was "
                     "not checked. Call get_flow to see it"}]
        return found

    def _store(self, at: At, spec: dict, revision: str | None, names: dict[str, str]) -> tuple[dict, list[dict]]:
        """Save the draft first, then create the tags and fields it needs: a refused draft leaves nothing behind.
        Once it is stored, what could not be created is returned as findings: an error would read as a failed save."""
        if revision is not None:
            saved = at.api("PUT", f"/api/v1/flows/{spec['id']}", spec, {"If-Match": revision})
        else:
            try:
                saved = at.api("POST", "/api/v1/flows", spec)
            except ApiError as exc:
                if exc.code != "already_exists":
                    raise
                raise ToolError(f"The id {spec['id']!r} is taken. If get_flow shows the flow, it already exists: pass "
                                "replace: true with its revision to overwrite its draft; if it does not, the flow was "
                                "deleted and its id stays taken: choose another id") from None
        tags, fields, written = _uses(spec), field_types(spec), _written(spec)
        missing, down, types = [], None, None

        def add(rule: str, text: str) -> None:
            missing.append({"level": "warn", "rule": rule, "text": f"The draft is saved, but {text}"})

        for path, kind, keys in (("tags", "tag", tags), ("fields", "field", fields)):
            for key in sorted(keys):
                if down is not None:            # a server that is gone is not waited for once per key
                    add("not_confirmed", f"the {kind} {key!r} was not tried: {down}")
                    continue
                extra = {"type": fields[key]} if kind == "field" else {}
                try:
                    at.api("POST", f"/api/v1/{path}", {"key": key, "name": names.get(f"{path}/{key}", key), **extra})
                except Unreachable as exc:      # the request may have arrived
                    down = str(exc)
                    add("not_confirmed", f"it is not known whether the {kind} {key!r} was created: {down}")
                except ToolError as exc:
                    if not (isinstance(exc, ApiError) and exc.status == 409):
                        add("not_created", f"the {kind} {key!r} was not created: {exc}")
                    elif kind == "field" and key in written:
                        try:
                            types = self._field_types(at) if types is None else types
                        except ToolError as failed:
                            if isinstance(failed, Unreachable):
                                down = str(failed)
                            add("field_type", f"the type of the field {key!r} could not be read: {failed}")
                            continue
                        if types.get(key, fields[key]) != fields[key]:
                            add("field_type", f"the field {key!r} already exists with the type {types[key]}, and the "
                                              f"flow writes {fields[key]} to it")
        return saved, missing

    def _field_types(self, at: At) -> dict[str, str]:
        out: dict[str, str] = {}
        while True:
            page = at.api("GET", f"/api/v1/fields?limit=200&offset={len(out)}")
            out.update((item["key"], item["type"]) for item in page)
            if len(page) < 200:
                return out

    def list_accounts(self) -> Any:
        return self.hub.accounts()

    def list_templates(self, lang: str = "en") -> Any:
        return flow_library.catalogue(lang)

    def create_flow(self, template: str, lang: str = "en", params: dict | None = None, id: str | None = None,
                    name: str | None = None, greetings: int = flow_library.GREETINGS, replace: bool = False,
                    revision: str | None = None, account: str | None = None) -> Any:
        revision = _over(replace, revision)
        made = flow_library.build(template, lang=lang, params=params, flow_id=id, name=name, greetings=greetings)
        spec = made["spec"]
        names = {f"{kind}/{item['key']}": item["name"] for kind in ("tags", "fields") for item in made[kind]}
        _refuse_keys(spec)
        at = self.hub.api_for(account)
        saved, missing = self._store(at, spec, revision, names)
        return at.answer({**_saved(at, saved), "caption_for_the_post": made["post"],
                          "conversation": _talk(simulate(spec, made["inputs"])),
                          "check": missing + self._advice(at, spec["id"], saved["revision"], lang)})

    def save_flow(self, spec: dict, replace: bool = False, revision: str | None = None, lang: str = "en",
                  account: str | None = None) -> Any:
        revision = _over(replace, revision)
        spec = parse_spec(spec)
        _refuse_keys(spec)
        at = self.hub.api_for(account)
        saved, missing = self._store(at, spec, revision, {})
        return at.answer({**_saved(at, saved), "check": missing + self._advice(at, spec["id"], saved["revision"], lang)})

    def list_flows(self, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        return at.answer([self._listing(at, flow) for flow in self._flows(at)])

    def _listing(self, at: At, flow: dict) -> dict:
        """One line of list_flows. `starts_on` is what answers now, which a saved draft does not change."""
        status = flow.get("status")
        published = flow["active_version"] is not None if status is None else status == "live"
        starts_on = flow.get("live_triggers") if published else []
        if starts_on is None:               # an older server: its list holds the draft only
            try:
                starts_on = at.api("GET", f"/api/v1/flows/{flow['id']}/review")["triggers"]["before"]
            except ApiError as exc:
                if not _no_route(exc):
                    raise
        return {"id": flow["id"], "name": flow["name"], "published": published, "starts_on": starts_on,
                "draft_starts_on": flow["draft"].get("triggers", []), "stats": flow.get("stats")}

    def get_flow(self, id: str, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        return at.answer(self._flow(at, id))

    def check_flow(self, id: str, lang: str = "en", account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        return at.answer(self._check(at, id, lang))

    def simulate_flow(self, id: str, event: str = "comment", presses: list | None = None, answers: list | None = None,
                      follower: bool = True, is_open: bool = True, opened: list | None = None, paid: list | None = None,
                      ai_exits: list | None = None, seed: int = 0, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        now = int(time.time())              # free times are counted from the present
        inputs = {
            "now": now,
            "event": {"type": event}, "presses": presses or [], "answers": answers or [], "seed": seed,
            "ai_exits": ai_exits or [],
            "contact": {"username": "anna", "first_name": "Anna", "is_follower": follower},
            "account": {"is_open": is_open}, "links": {str(link): True for link in opened or []},
            "payments": {str(product): True for product in paid or []}}
        result = at.api("POST", f"/api/v1/flows/{id}/simulate", inputs)
        return at.answer({"state": result["state"], "last_step": result["trace"][-1]["node_id"],
                          "conversation": _talk(result, now)})

    def publish_flow(self, id: str, revision: str, account: str | None = None, lang: str = "en") -> Any:
        at = self.hub.api_for(account)
        try:
            seen = at.api("GET", f"/api/v1/flows/{id}/review")
        except ApiError as exc:
            if not _no_route(exc):
                raise
            where = at.review_at("flows", id) or "the panel of this account"
            raise ToolError("Not published: this server cannot tell what would be published. "
                            f"Publish it at {where}") from None
        stale = ("Not published: the draft was changed since this revision. Call get_flow, show the owner what is there "
                 "now and ask again")
        if seen["revision"] != revision:
            raise ToolError(stale)
        try:
            found = self._check(at, id, lang, revision)
        except ApiError as exc:
            if exc.code != "conflict":
                raise
            raise ToolError(stale) from None
        errors = [item["text"] for item in found if item["level"] == "error"]
        if errors:
            raise ToolError("Not published. " + " ".join(errors))
        version = at.api("POST", f"/api/v1/flows/{id}/publish", None, {"If-Match": revision})
        return at.answer({"id": id, "version": version["version"], "status": "live", "check": found})

    def delete_flow(self, id: str, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        self._flow(at, id)
        return at.answer(at.api("DELETE", f"/api/v1/flows/{id}"))

    def flow_stats(self, id: str, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        self._flow(at, id)
        return at.answer(at.api("GET", f"/api/v1/flows/{id}/stats"))

    def status(self, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        return at.answer(at.api("GET", "/api/v1/connection"))

    def list_words(self, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        return at.answer(_word(at, "GET", "/api/v1/words"))

    def get_word(self, key: str, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        return at.answer(_word(at, "GET", f"/api/v1/words/{key}"))

    def save_word(self, spec: dict, revision: str | None, live: str | None, account: str | None = None) -> Any:
        key = spec.get("key")
        if not isinstance(key, str) or not _WORD_KEY.fullmatch(key):
            raise ToolError("spec.key takes latin lowercase letters, digits and '-', 2 to 32 characters")
        at = self.hub.api_for(account)
        draft = _word(at, "PUT", f"/api/v1/words/{key}/draft", {"spec": spec, "revision": revision, "live": live})["draft"]
        result = {"key": key, "status": "draft, nothing changes until it is published",
                  "revision": draft["revision"], "issues": draft["issues"], "review_at": at.review_at("words", key)}
        if draft.get("outdated"):
            # Later saves keep the base of the draft, so writing over it does not help.
            result["outdated"] = True
            result["status"] = ("outdated draft, publishing it will be refused (word_changed): the published word changed "
                                "after this draft was started. Call get_word and take the published text into account, "
                                "ask a person to discard the draft in the panel, then start again with save_word")
        return at.answer(result)

    def publish_word(self, key: str, revision: str, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        live = _word(at, "POST", f"/api/v1/words/{key}/publish", {"revision": revision})
        return at.answer({"status": "live", **live})

    def switch_word(self, key: str, active: bool, account: str | None = None) -> Any:
        at = self.hub.api_for(account)
        return at.answer(_word(at, "POST", f"/api/v1/words/{key}/active", {"active": active}))


_ID = {"type": "string", "description": "Flow id, for example spring-guide"}
_LANG = {"type": "string", "enum": list(flow_library.LANGS), "description": "Language of the texts and advice"}
_REPLACE = {"type": "boolean", "description": "Overwrite the draft of an existing flow, with its revision. The published "
            "version keeps running"}
_REV = {"type": "string", "description": "Revision of the draft, from get_flow or from the last save"}
_KEY = {"type": "string", "description": "Key of the code word, for example job"}
_ACCOUNT = {"type": "string", "description": "The account to work in: an id from list_accounts, or a name that only one "
            "account has. Needed when there are several"}


def _tool(name: str, title: str, text: str, properties: dict, required: tuple = (), *, reads: bool = False,
          destroys: bool = False) -> dict:
    if name not in ("list_accounts", "list_templates"):
        properties = {**properties, "account": _ACCOUNT}
    return {"name": name, "title": title, "description": text,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False},
            "annotations": {"readOnlyHint": reads, "destructiveHint": destroys, "openWorldHint": name in ("publish_flow", "publish_word", "switch_word")}}


TOOLS = [
    _tool("list_accounts", "Accounts", "The accounts this key opens, with the id that the other tools take as account.",
          {}, reads=True),
    _tool("list_templates", "Ready funnels", "Ready funnels with their purpose, the line for the post and the parameters "
          "to ask the owner about. Works without a running server.", {"lang": _LANG}, reads=True),
    _tool("create_flow", "Create from a template", "Build a funnel from a template and save it as a draft: 20 greetings, "
          "12 replies under the comment and pauses are added for you. Returns the conversation to show the owner.", {
              "template": {"type": "string", "enum": list(flow_library.ids())}, "lang": _LANG,
              "params": {"type": "object", "description": "Values for the parameters from list_templates",
                         "additionalProperties": {"type": "string"}},
              "id": _ID, "name": {"type": "string", "description": "Name the owner sees in the panel"},
              "greetings": {"type": "integer", "minimum": 1, "maximum": flow_library.GREETINGS,
                            "description": "Different first messages. Keep 20 unless the owner asks for less"},
              "replace": _REPLACE, "revision": _REV}, ("template",)),
    _tool("save_flow", "Save your own graph", "Save a complete FlowSpec document as a draft. Take one from get_flow, change "
          "it and send it back with replace: true and the revision. Errors name the exact place.", {
              "spec": {"type": "object"}, "replace": _REPLACE, "revision": _REV, "lang": _LANG}, ("spec",)),
    _tool("list_flows", "All funnels", "Flows of this account: whether each is published (answers now), starts_on (what "
          "starts the published version, empty when nothing is live, null when an old server cannot tell), "
          "draft_starts_on (what the draft would start on once published), and the results of the last days.", {},
          reads=True),
    _tool("get_flow", "One funnel", "The full FlowSpec document of a flow and the revision of its draft. A token that "
          "may not change flows gets the outgoing requests without their path, content and variables.", {"id": _ID}, ("id",),
          reads=True),
    _tool("check_flow", "Check a funnel", "What would make Instagram drop the answers or leave people without one: example "
          "links, too few greetings, words used twice, messages after the 24-hour window.", {"id": _ID, "lang": _LANG},
          ("id",), reads=True),
    _tool("simulate_flow", "Try a funnel", "Walk through a draft without sending anything. Pass the ids of the buttons to "
          "press and the answers to questions, in order. A booking step offers the real free times and books "
          "nothing.", {
              "id": _ID, "event": {"type": "string", "enum": ["comment", "dm", "story_reply", "story_mention", "welcome", "live_comment"]},
              "presses": {"type": "array", "items": {"type": "string"}},
              "answers": {"type": "array", "items": {"type": ["string", "null"]}, "description": "null means the person never answered"},
              "follower": {"type": "boolean"},
              "is_open": {"type": "boolean", "description": "false walks the way outside the working hours"},
              "opened": {"type": "array", "items": {"type": "string"},
                         "description": "Links the person opened, each as <step>.<button id>. The others stay unopened"},
              "paid": {"type": "array", "items": {"type": "string"},
                       "description": "Ids of the payment products the person has paid for"},
              "ai_exits": {"type": "array", "items": {"type": "string", "enum": ["answered", "unsure", "failed"]},
                           "description": "What comes out of the AI answers, in order. The model is not asked here"},
              "seed": {"type": "integer", "description": "Another number picks another greeting"}},
          ("id",), reads=True),
    _tool("publish_flow", "Publish", "Make the draft live. Real people start getting these messages, so ask the owner "
          "first and pass the revision they approved. Refuses while example links are left.",
          {"id": _ID, "revision": _REV, "lang": _LANG}, ("id", "revision"), destroys=True),
    _tool("delete_flow", "Stop and delete", "Stop a flow and remove it from the list. Ask the owner first.", {"id": _ID},
          ("id",), destroys=True),
    _tool("flow_stats", "Results", "Starts, taps and deliveries of one flow, step by step.", {"id": _ID}, ("id",), reads=True),
    _tool("status", "Instagram connection", "Whether an Instagram account is connected and what is wrong if it is not.", {},
          reads=True),
    _tool("list_words", "Code words", "A code word is a word that a person comments or sends, answered with a greeting, a "
          "button and a link. The words of this account, and which of them have a draft.", {}, reads=True),
    _tool("get_word", "One code word", "One code word in full. revision and spec are the published word, draft.revision and "
          "draft.spec the draft; save_word needs both revisions.", {"key": _KEY}, ("key",), reads=True),
    _tool("save_word", "Save a code word", "Save a draft of a code word; it changes nothing until it is published. "
          "A word takes exactly 20 greetings and 10 to 15 replies under the comment, and no text of another word: take "
          "the spec from get_word as the pattern. Returns the issues that keep it from being published.", {
              "spec": {"type": "object", "description": "The whole word, with its key"},
              "revision": {"type": ["string", "null"], "description": "draft.revision from get_word, null without a draft"},
              "live": {"type": ["string", "null"], "description": "revision from get_word, null for a new word"}},
          ("spec", "revision", "live")),
    _tool("publish_word", "Publish a code word", "Make the draft of a code word live: from now on real people get it. "
          "Pass draft.revision of what the owner agreed to. Refused while issues are left.",
          {"key": _KEY, "revision": {"type": "string", "description": "revision from save_word or draft.revision from get_word"}},
          ("key", "revision"), destroys=True),
    _tool("switch_word", "Switch a code word on or off", "Stop a published code word from answering, or let it answer "
          "again. Its texts stay.", {"key": _KEY, "active": {"type": "boolean"}}, ("key", "active"), destroys=True),
]
_SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in TOOLS}
_TYPES = {"string": str, "integer": int, "boolean": bool, "object": dict, "array": list, "null": type(None)}
_HEX = "must be a revision as the server gave it, 32 hex digits"
_FORMS = {      # these go into addresses and headers, so their form is checked before the first request
    "id": (_FLOW_ID, "id takes letters, digits, '-' and '_', at most 40 characters"),
    "key": (_WORD_KEY, "key takes latin lowercase letters, digits and '-', 2 to 32 characters"),
    "revision": (_REVISION, f"revision {_HEX}"),
    "live": (_REVISION, f"live {_HEX}"),
}


def _arguments(name: str, given: Any) -> dict:
    schema = _SCHEMAS[name]
    if not isinstance(given, dict):
        raise ToolError("arguments must be an object")
    for key in schema["required"]:
        if key not in given:
            raise ToolError(f"missing argument: {key}")
    for key, value in given.items():
        rule = schema["properties"].get(key)
        if rule is None:
            raise ToolError(f"unknown argument: {key}")
        kinds = rule["type"] if isinstance(rule["type"], list) else [rule["type"]]
        if not isinstance(value, tuple(map(_TYPES.get, kinds))) or "integer" in kinds and isinstance(value, bool):
            raise ToolError(f"{key} must be of type {' or '.join(kinds)}")
        if "enum" in rule and value not in rule["enum"]:
            raise ToolError(f"{key} must be one of: {', '.join(rule['enum'])}")
        if key in _FORMS and value is not None and not _FORMS[key][0].fullmatch(value):
            raise ToolError(_FORMS[key][1])
    return given


def _call(tools: Tools, params: dict) -> dict:
    try:
        data = getattr(tools, params["name"])(**_arguments(params["name"], params.get("arguments") or {}))
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=1)}], "isError": False}
    except (ToolError, flow_library.LibraryError, ValidationError) as exc:
        return _failed(str(exc))


def _failed(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _left_out(tools: Tools) -> frozenset[str]:
    try:
        return tools.hidden()
    except Unreachable:
        return _NOT_FOR_AGENTS


def handle(tools: Tools, message: Any) -> dict | None:
    """One JSON-RPC message in, one answer out; notifications have none."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        if (isinstance(message, dict) and message.get("jsonrpc") == "2.0" and "method" not in message
                and ("result" in message or "error" in message)):
            return None                 # an answer to a request this server never sends
        return _error(None, -32600, "Invalid request")
    if "id" not in message:
        return None
    if not _is_id(message["id"]):       # before anything is done: the answer could not carry it back
        return _error(None, -32600, "id must be a string or an integer")
    method, params = message["method"], message.get("params") or {}
    if not isinstance(params, dict):
        return _error(message["id"], -32602, "params must be an object")
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "dmtrigger", "title": "DM Trigger", "version": "1.1.0"},
                  "instructions": DRAFT_INSTRUCTIONS if _left_out(tools) else INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        left_out = _left_out(tools)
        result = {"tools": [tool for tool in TOOLS if tool["name"] not in left_out]}
    elif method == "tools/call":
        name = params.get("name")
        if name not in _SCHEMAS:
            return _error(message["id"], -32602, "Unknown tool")
        try:
            if name in _NOT_FOR_AGENTS and name in tools.hidden():
                return _error(message["id"], -32602, "Unknown tool")
            result = _call(tools, params)
        except Unreachable as exc:      # whether this key may call it cannot be told, so nothing is sent
            result = _failed(str(exc))
    else:
        return _error(message["id"], -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def _is_id(value: Any) -> bool:
    if isinstance(value, str):
        return not any("\ud800" <= char <= "\udfff" for char in value)      # half a character cannot be sent
    return isinstance(value, int) and not isinstance(value, bool)


def _error(request_id: Any, code: int, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}}


def serve(tools: Tools, source: BinaryIO, sink: BinaryIO) -> None:
    for line in source:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            answer = _error(None, -32700, "Parse error")
        else:
            try:
                answer = handle(tools, message)
            except Exception as exc:    # one broken call must not end the agent's session
                print(f"dmtrigger mcp: {type(exc).__name__}: {exc}", file=sys.stderr)
                answer = _error(message.get("id") if isinstance(message, dict) else None, -32603, "Internal error")
        if answer is not None:
            sink.write(json.dumps(answer, ensure_ascii=False).encode() + b"\n")
            sink.flush()


def run(url: str, token: str | None) -> int:
    try:
        api = Api(url, token)
    except ToolError as exc:
        print(f"dmtrigger mcp: {exc}", file=sys.stderr)
        return 1
    try:
        serve(Tools(api), sys.stdin.buffer, sys.stdout.buffer)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    return 0
