"""MCP server for coding agents (Claude Code, Codex, Cursor): build, test and publish funnels in one conversation.

It speaks JSON-RPC over stdin and stdout, one message per line, and reaches a running instance through its REST API
with an ordinary API token. The token decides what is possible: `read` lets an agent look, `write` lets it publish.
Conversations and contacts are not exposed, so a stranger's message can never become an instruction for the agent.
"""
from __future__ import annotations

import ipaddress
import json
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, BinaryIO, Callable
from urllib.parse import urlsplit

from . import flow_library
from .booking import mentioned
from .flow_check import check
from .flow_spec import ValidationError, asked_links, asks_hours, parse_spec, product_buttons
from .runtime import simulate

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_FLOW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_MAX_ANSWER = 16 * 1024 * 1024
INSTRUCTIONS = (
    "Funnels for Instagram: a person comments a code word and gets an answer in direct messages. "
    "Start with list_templates and create_flow, show the owner the conversation it returns, fix what check_flow "
    "finds, and call publish_flow only after the owner agrees: from that moment real people get these messages. "
    "Never invent links, prices or promises; ask the owner for them."
)


class ToolError(Exception):
    """The call cannot be done; the text tells the agent what to change."""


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
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def __call__(self, method: str, path: str, body: Any = None) -> Any:
        if not self.token:
            raise ToolError("No API token. Create one with `dmtrigger --socket <admin.sock> token create agent --scope write` "
                            "and pass it in DMTRIGGER_TOKEN")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=self.timeout) as answer:
                raw, status = answer.read(_MAX_ANSWER + 1), answer.status
        except urllib.error.HTTPError as exc:
            raw, status = exc.read(_MAX_ANSWER + 1), exc.code
        except (OSError, ValueError) as exc:
            raise ToolError(f"dmtrigger does not answer at {self.base}: {getattr(exc, 'reason', exc)}") from None
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or len(raw) > _MAX_ANSWER:
            raise ToolError(f"dmtrigger answered with status {status} and no readable JSON; check DMTRIGGER_URL")
        if not answer.get("ok"):
            error = answer.get("error") if isinstance(answer.get("error"), dict) else {}
            raise ApiError(status, str(error.get("code", "error")), str(error.get("message", "request failed")),
                           error.get("details"))
        return answer.get("data")


class ApiError(ToolError):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        self.status, self.code = status, code
        extra = f" {json.dumps(details, ensure_ascii=False)}" if details else ""
        super().__init__(f"{message} ({code}){extra}")


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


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


def _uses(spec: dict) -> tuple[set[str], set[str]]:
    """Tags and custom fields a flow writes to; they have to exist before it runs."""
    tags, fields = set(), set()
    for node in spec["nodes"].values():
        for action in node.get("actions", []):
            if action["type"] in ("add_tag", "remove_tag"):
                tags.add(action["tag"])
            elif action["type"] in ("set_field", "unset_field"):
                fields.add(action["field"])
        if node.get("save_to", "").startswith("field."):
            fields.add(node["save_to"][len("field."):])
    return tags, fields


class Tools:
    def __init__(self, api: Callable[..., Any]):
        self.api = api

    def _flow(self, flow_id: str) -> dict:
        if not _FLOW_ID.fullmatch(flow_id):
            raise ToolError("id takes letters, digits, '-' and '_', at most 40 characters")
        return self.api("GET", f"/api/v1/flows/{flow_id}")

    def _flows(self) -> list[dict]:
        out: list[dict] = []
        while True:
            page = self.api("GET", f"/api/v1/flows?limit=200&offset={len(out)}")
            out += page
            if len(page) < 200:
                return out

    def _check(self, spec: dict, lang: str) -> list[dict]:
        hours_set = not any(map(asks_hours, spec["nodes"].values())) or self.api("GET", "/api/v1/hours") is not None
        counted = not any(map(asked_links, spec["nodes"].values())) or self.status()["track_links"]
        return check(spec, [flow["draft"] for flow in self._flows()], lang=lang, hours_set=hours_set,
                     links_counted=counted, unpaid=self._unpaid(spec))

    def _unpaid(self, spec: dict) -> list[str]:
        if not any(map(product_buttons, spec["nodes"].values())):
            return []
        ready = {item["id"] for item in self.api("GET", "/api/v1/payments")["providers"] if item["has_secret"]}
        return [item["id"] for item in self.api("GET", "/api/v1/payment-products") if item["provider"] not in ready]

    def _store(self, spec: dict, replace: bool, names: dict[str, str]) -> None:
        """Save the draft first, then create the tags and fields it needs: a refused draft leaves nothing behind."""
        try:
            self.api("POST", "/api/v1/flows", spec)
        except ApiError as exc:
            if exc.code != "already_exists":
                raise
            if not replace:
                raise ToolError(f"The flow {spec['id']!r} already exists. Choose another id, or pass replace: true "
                                "to overwrite its draft") from None
            self.api("PUT", f"/api/v1/flows/{spec['id']}", spec)
        tags, fields = _uses(spec)
        for path, keys, extra in (("tags", tags, {}), ("fields", fields, {"type": "text"})):
            for key in sorted(keys):
                try:
                    self.api("POST", f"/api/v1/{path}", {"key": key, "name": names.get(f"{path}/{key}", key), **extra})
                except ApiError as exc:
                    if exc.status != 409:
                        raise

    def list_templates(self, lang: str = "en") -> Any:
        return flow_library.catalogue(lang)

    def create_flow(self, template: str, lang: str = "en", params: dict | None = None, id: str | None = None,
                    name: str | None = None, greetings: int = flow_library.GREETINGS, replace: bool = False) -> Any:
        made = flow_library.build(template, lang=lang, params=params, flow_id=id, name=name, greetings=greetings)
        spec = made["spec"]
        names = {f"{kind}/{item['key']}": item["name"] for kind in ("tags", "fields") for item in made[kind]}
        self._store(spec, replace, names)
        return {"id": spec["id"], "status": "draft, nobody gets it until publish_flow", "caption_for_the_post": made["post"],
                "conversation": _talk(simulate(spec, made["inputs"])), "check": self._check(spec, lang)}

    def save_flow(self, spec: dict, replace: bool = False, lang: str = "en") -> Any:
        spec = parse_spec(spec)
        self._store(spec, replace, {})
        return {"id": spec["id"], "status": "draft, nobody gets it until publish_flow", "check": self._check(spec, lang)}

    def list_flows(self) -> Any:
        return [{"id": flow["id"], "name": flow["name"], "published": flow["active_version"] is not None,
                 "starts_on": flow["draft"]["triggers"], "stats": flow.get("stats")} for flow in self._flows()]

    def get_flow(self, id: str) -> Any:
        return self._flow(id)

    def check_flow(self, id: str, lang: str = "en") -> Any:
        return self._check(self._flow(id)["draft"], lang)

    def simulate_flow(self, id: str, event: str = "comment", presses: list | None = None, answers: list | None = None,
                      follower: bool = True, is_open: bool = True, opened: list | None = None, paid: list | None = None,
                      ai_exits: list | None = None, seed: int = 0) -> Any:
        spec = self._flow(id)["draft"]
        inputs = {
            "event": {"type": event}, "presses": presses or [], "answers": answers or [], "seed": seed,
            "ai_exits": ai_exits or [],
            "contact": {"username": "anna", "first_name": "Anna", "is_follower": follower},
            "account": {"is_open": is_open}, "links": {str(link): True for link in opened or []},
            "payments": {str(product): True for product in paid or []}}
        if any(node["type"] == "booking" or mentioned(node) for node in spec["nodes"].values()):
            # only the server knows the free times
            inputs["now"] = int(time.time())
            result = self.api("POST", "/api/v1/flows/simulate", {"spec": spec, "inputs": inputs})
        else:
            result = simulate(spec, inputs)
        return {"state": result["state"], "last_step": result["trace"][-1]["node_id"],
                "conversation": _talk(result, inputs.get("now", 0))}

    def publish_flow(self, id: str, lang: str = "en") -> Any:
        found = self._check(self._flow(id)["draft"], lang)
        errors = [item["text"] for item in found if item["level"] == "error"]
        if errors:
            raise ToolError("Not published. " + " ".join(errors))
        version = self.api("POST", f"/api/v1/flows/{id}/publish")
        return {"id": id, "version": version["version"], "status": "live", "check": found}

    def delete_flow(self, id: str) -> Any:
        self._flow(id)
        return self.api("DELETE", f"/api/v1/flows/{id}")

    def flow_stats(self, id: str) -> Any:
        self._flow(id)
        return self.api("GET", f"/api/v1/flows/{id}/stats")

    def status(self) -> Any:
        return self.api("GET", "/api/v1/connection")


_ID = {"type": "string", "description": "Flow id, for example spring-guide"}
_LANG = {"type": "string", "enum": list(flow_library.LANGS), "description": "Language of the texts and advice"}
_REPLACE = {"type": "boolean", "description": "Overwrite the draft of an existing flow. The published version keeps running"}


def _tool(name: str, title: str, text: str, properties: dict, required: tuple = (), *, reads: bool = False,
          destroys: bool = False) -> dict:
    return {"name": name, "title": title, "description": text,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False},
            "annotations": {"readOnlyHint": reads, "destructiveHint": destroys, "openWorldHint": name == "publish_flow"}}


TOOLS = [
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
              "replace": _REPLACE}, ("template",)),
    _tool("save_flow", "Save your own graph", "Save a complete FlowSpec document as a draft. Take one from get_flow, change "
          "it and send it back with replace: true. Errors name the exact place.", {
              "spec": {"type": "object"}, "replace": _REPLACE, "lang": _LANG}, ("spec",)),
    _tool("list_flows", "All funnels", "Flows of this account: what starts them, whether they are published, and the "
          "results of the last days.", {}, reads=True),
    _tool("get_flow", "One funnel", "The full FlowSpec document of a flow. A token that "
          "may not change flows gets the outgoing requests without their path, content and variables.", {"id": _ID}, ("id",), reads=True),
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
          "first. Refuses while example links are left.", {"id": _ID, "lang": _LANG}, ("id",), destroys=True),
    _tool("delete_flow", "Stop and delete", "Stop a flow and remove it from the list. Ask the owner first.", {"id": _ID},
          ("id",), destroys=True),
    _tool("flow_stats", "Results", "Starts, taps and deliveries of one flow, step by step.", {"id": _ID}, ("id",), reads=True),
    _tool("status", "Instagram connection", "Whether an Instagram account is connected and what is wrong if it is not.", {},
          reads=True),
]
_SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in TOOLS}
_TYPES = {"string": str, "integer": int, "boolean": bool, "object": dict, "array": list}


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
        if not isinstance(value, _TYPES[rule["type"]]) or rule["type"] == "integer" and isinstance(value, bool):
            raise ToolError(f"{key} must be of type {rule['type']}")
        if "enum" in rule and value not in rule["enum"]:
            raise ToolError(f"{key} must be one of: {', '.join(rule['enum'])}")
    return given


def _call(tools: Tools, params: dict) -> dict:
    try:
        data = getattr(tools, params["name"])(**_arguments(params["name"], params.get("arguments") or {}))
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=1)}], "isError": False}
    except (ToolError, flow_library.LibraryError, ValidationError) as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}


def handle(tools: Tools, message: Any) -> dict | None:
    """One JSON-RPC message in, one answer out; notifications have none."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        if isinstance(message, dict) and "method" not in message and ("result" in message or "error" in message):
            return None                 # an answer to a request this server never sends
        return _error(None, -32600, "Invalid request")
    if "id" not in message:
        return None
    method, params = message["method"], message.get("params") or {}
    if not isinstance(params, dict):
        return _error(message["id"], -32602, "params must be an object")
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "dmtrigger", "title": "DM Trigger", "version": "0.1.0"}, "instructions": INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        if params.get("name") not in _SCHEMAS:
            return _error(message["id"], -32602, "Unknown tool")
        result = _call(tools, params)
    else:
        return _error(message["id"], -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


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
