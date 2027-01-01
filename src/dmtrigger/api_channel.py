"""What the panel has to know about the messenger behind this server, and the connection of the ones without a login."""
from __future__ import annotations

from .api import APIError, Request, Response, Route, json_ok
from .config import Account
from .connection import WEBHOOK_PATH
from .window import NO_WINDOW

CHANNEL_PATH = "/api/v1/channel"
CONNECTION_PATH = "/api/v1/connection"

PROBLEMS = {
    "not_connected": "There is no access token in the credentials directory.",
    "not_checked": "The messenger has not told yet whose access token this is. Messages wait until it does.",
    "token_rejected": "The messenger rejected the access token. Put a new one on the server and restart the bot.",
}
# Everything else can start a flow in every messenger.
ENTRY_TRIGGERS = ("comment_keyword", "live_comment", "story_reply", "story_mention", "ref_link", "ad_click")


def describe(acc: Account, graph) -> dict:
    who = acc.username or None
    window = getattr(graph, "dm_window", None)
    step = acc.limits.follow_step
    return {
        "channel": graph.name,
        "title": graph.title,
        "window_hours": None if window == NO_WINDOW else round(window / 3600),
        "has_comments": graph.has_comments,
        "has_menu": graph.has_profile,
        "can_hide_comments": graph.can_hide_comments,
        "knows_followers": bool(graph.knows_followers),
        "allows_mailings": bool(graph.allows_mailings),
        "missing_triggers": [kind for kind in ENTRY_TRIGGERS if kind not in graph.entry_triggers],
        "chat_link": graph.chat_link.format(who) if graph.chat_link and who else None,
        "link_label_max": graph.ref_max,
        "profile_link": graph.profile_link,
        "digital_goods": graph.digital_goods,
        "post_link": graph.post_link.format(acc.ig_user_id) if graph.post_link else None,
        "site_chat": graph.site_chat,
        "delivery": {"follow": step, "buttons": list(acc.limits.soft_ask) if step == "soft_ask" else []},
    }


def status(acc: Account, graph, store) -> dict:
    """The same shape as Connection.status(): these channels take their token from the credentials directory."""
    blocked = bool(store.get_state("token_blocked"))
    last_event_at = store.get_state("webhook_last_event_at") or store.q1("SELECT MAX(received_at) t FROM inbox")["t"]
    waits = bool(graph.token_fp) and not blocked and not graph.ready
    found = {"not_connected": not graph.token_fp, "token_rejected": blocked, "not_checked": waits}
    return {
        "connected": bool(graph.token_fp) and not blocked and not waits,
        "login": "server",
        "username": acc.username or None,
        "ig_user_id": acc.ig_user_id,
        "previous_username": None,
        "token_expires_at": None,
        "scopes": [],
        "webhook": {"callback_url": acc.public_url + WEBHOOK_PATH if acc.public_url else None, "verified_at": None,
                    "last_event_at": last_event_at, "fields": None},
        "dry_run": acc.dry_run,
        "signature": acc.signature,
        "track_links": acc.counts_links,
        "app_configured": True,
        "problems": [{"code": code, "message": PROBLEMS[code]} for code, on in found.items() if on],
    }


def channel_routes(acc: Account, graph, *, connection: bool) -> tuple[Route, ...]:
    """``connection``: also answer for the connection, when the account has no login of its own."""
    def route(path: str, answer, agent: bool = False) -> Route:
        def handler(req: Request) -> Response:
            if req.query:
                raise APIError(422, "invalid_query", "unknown query parameter")
            return json_ok(answer(req), headers={"Cache-Control": "no-store"})
        return Route("GET", path, "read", handler, agent)

    routes = (route(CHANNEL_PATH, lambda req: describe(acc, graph), agent=True),)
    if connection:
        routes += (route(CONNECTION_PATH, lambda req: status(acc, graph, req.store)),)
    return routes
