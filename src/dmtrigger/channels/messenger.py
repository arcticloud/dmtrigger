"""A Facebook Page: Messenger conversations and the comments under its posts.

The Send API is the one Instagram uses, so the calls, the quota headers and most of the error handling come from
meta.Graph. What was checked in Meta's documentation, and what was not, is listed in docs/channels/messenger.md.
"""
from __future__ import annotations

import logging
from dataclasses import replace

from .. import events
from ..config import LOGIN_HOSTS, Account, Secrets
from ..entrypoints import ITEM_PREFIX
from ..meta import POLICY_BLOCK, Graph
from . import refs
from .base import Channel, Result, Transport

log = logging.getLogger("dmtrigger.messenger")

WEBHOOK_FIELDS = "messages,messaging_postbacks,messaging_referrals,feed"
# The prefix makes the core treat a tap like one on a removed menu item: a link that led here starts its flow,
# otherwise the words on the button count as a message, so a welcome flow answers them.
GET_STARTED = ITEM_PREFIX + "get_started"
MESSENGER_QUOTA = 80006                 # the Messenger quota; the other quota codes are in meta.RATE_CODES
PAGE_RESTRICTED = 1893063               # code 10: the Page may not send for a while, so every further send fails too
CONTROLLED_BY_META = 2018321            # Messenger answers the person itself for the moment; nothing was sent
PAYLOAD_MAX = 1000
SESSION_EXPIRED = 102                   # next to 190 in Meta's list for the Page endpoints


class Messenger(Graph):
    name = "messenger"
    knows_followers = False
    has_photos = False
    title = "Messenger"
    entry_triggers = ("comment_keyword", "ref_link", "ad_click")
    chat_link = "https://m.me/{}?ref="
    profile_link = None

    def __init__(self, account: Account, secrets: Secrets, transport: Transport | None = None):
        if account.options:
            raise ValueError("[messenger] has no settings")
        if not account.ig_user_id.isdigit():
            raise ValueError("account_id must be the numeric id of the Facebook Page")
        if account.graph_host != LOGIN_HOSTS["facebook"]:
            raise ValueError(f"Messenger works on {LOGIN_HOSTS['facebook']} only")
        if account.limits.follow_gate:
            raise ValueError("follow_gate has to be off: Meta does not tell whether a person follows a Page")
        self._lookback = account.limits.reconcile_lookback_s
        super().__init__(account, secrets, transport)

    def __repr__(self) -> str:
        return Channel.__repr__(self)

    # ---- webhook ----
    def parse(self, envelope: object, account_id: str) -> list[events.Event]:
        if not isinstance(envelope, dict) or envelope.get("object") != "page":
            return []
        entries, out = envelope.get("entry"), []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or events._s(entry.get("id")) != account_id:
                continue
            changes = entry.get("changes")
            for change in changes if isinstance(changes, list) else []:
                self._note_edit(change)
                comment = _comment(change, account_id)
                if comment is not None:
                    out.append(comment)
            # an item of `messaging` has the same shape for both products
            out += events.parse({"object": "instagram", "entry": [
                {"id": account_id, "messaging": entry.get("messaging")}]}, account_id, payload_max=PAYLOAD_MAX)
        return out

    def _note_edit(self, change: object) -> None:
        """Polling shows an edited comment with its new text only, and the bot answers what was written first."""
        value = change.get("value") if isinstance(change, dict) and change.get("field") == "feed" else None
        if isinstance(value, dict) and value.get("item") == "comment" and value.get("verb") in ("edit", "edited"):
            comment_id = events._s(value.get("comment_id"))
            if comment_id and self.store is not None:
                refs.mark(self.store, "edited:" + comment_id)

    def start(self) -> bool:
        """Install the app on the Page. The list replaces the previous one, so repeating it is harmless."""
        result = self._call("POST", f"{self.ig}/subscribed_apps", params={"subscribed_fields": WEBHOOK_FIELDS})
        self.note(result)
        if result.outcome in ("retry", "rate_limit", "unconfirmed") or result.code == POLICY_BLOCK:
            return False
        if not result.ok:
            log.error("Meta refused to subscribe the Page to the app (code %s/%s): no events will arrive. Check the "
                      "token and its permissions, then restart", result.code, result.subcode)
        return True

    # ---- http ----
    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Result:
        if path == f"{self.ig}/messages":
            body = {"messaging_type": "RESPONSE", **(body or {})}
        result = super()._call(method, path, params=params, body=body)
        if result.outcome == "thread_refused":
            return replace(result, outcome="permanent")         # a block that only Instagram has
        if result.outcome in ("permanent", "blocked"):
            if result.code == MESSENGER_QUOTA or result.subcode == PAGE_RESTRICTED:
                return replace(result, outcome="rate_limit")
            if result.code == SESSION_EXPIRED:
                return replace(result, outcome="token")
            if CONTROLLED_BY_META in (result.code, result.subcode):
                return replace(result, outcome="retry")
        return result

    # ---- sends ----
    def comment_reply(self, comment_id: str, text: str) -> Result:
        return self._call("POST", f"{comment_id}/comments", body={"message": text})

    def hide_comment(self, comment_id: str, hidden: bool) -> Result:
        return self._call("POST", comment_id, body={"is_hidden": hidden})

    # ---- starters and menu ----
    def set_messenger_profile(self, part: str, value: list[dict]) -> Result:
        body = {part: value}
        if part == "persistent_menu":
            # Meta refuses a menu without a Get Started button. One call for both keeps within 10 in 10 minutes.
            body = {"get_started": {"payload": GET_STARTED}, **body}
        return self._messenger_profile("POST", body)

    def _messenger_profile(self, method: str, body: dict) -> Result:
        return self._call(method, f"{self.ig}/messenger_profile", body=body)

    # ---- reads ----
    def caption(self, media_id: str) -> Result:
        result = self.get(media_id, {"fields": "message"})
        return replace(result, data={"caption": (result.data or {}).get("message")}) if result.ok else result

    def recent_media(self, limit: int, after: str | None = None) -> Result:
        params = {"fields": "id,created_time", "limit": str(limit), **({"after": after} if after else {})}
        return _renamed(self.get(f"{self.ig}/published_posts", params))

    def post_time(self, media_id: str) -> Result:
        result = self.get(media_id, {"fields": "created_time"})
        return replace(result, data={"timestamp": (result.data or {}).get("created_time")}) if result.ok else result

    def media_comments(self, media_id: str, after: str | None = None, *, limit: int = 50) -> Result:
        # `stream` includes answers to comments, as the webhook does
        params = {"fields": "id,message,created_time,from,is_hidden", "filter": "stream",
                  "order": "reverse_chronological", "limit": str(limit)}
        if self.store is not None:                      # Meta may rank the comments of a post in spite of `order`
            params["since"] = str(int(self.store.clock() - self._lookback))
        if after:
            params["after"] = after
        result = _renamed(self.get(f"{media_id}/comments", params))
        rows = result.data.get("data") if result.ok and result.data else None
        if not isinstance(rows, list):
            return result
        return replace(result, data={**result.data, "data": [
            {**row, "from": {**row["from"], "first_name": _first_name(row["from"].get("name"))}}
            for row in rows if isinstance(row, dict) and isinstance(row.get("from"), dict)
            and row.get("is_hidden") is not True and not self._edited(row.get("id"))]})

    def _edited(self, comment_id: object) -> bool:
        return self.store is not None and isinstance(comment_id, str) and refs.marked(self.store, "edited:" + comment_id)

    def follows_us(self, contact: str) -> tuple[bool | None, str | None, Result]:
        return Channel.follows_us(self, contact)        # Meta tells nobody whether a person follows a Page


def _comment(change: object, page_id: str) -> events.Comment | None:
    """A new comment of somebody else. Without `from`, which needs a permission, nobody could be answered."""
    if not isinstance(change, dict) or change.get("field") != "feed":
        return None
    value = change.get("value")
    if not isinstance(value, dict) or value.get("item") != "comment" or value.get("verb") != "add":
        return None
    if value.get("is_hidden") is True:
        return None
    author = value.get("from") if isinstance(value.get("from"), dict) else {}
    comment_id, sender, post_id = (events._s(v) for v in (value.get("comment_id"), author.get("id"), value.get("post_id")))
    text, at = value.get("message"), value.get("created_time")
    if not comment_id or not sender or not post_id or not isinstance(text, str) or sender == page_id:
        return None
    at = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0
    return events.Comment(comment_id, sender, None, post_id, text, at, first_name=_first_name(author.get("name")))


def _first_name(name: object) -> str | None:
    return name.split()[0] if isinstance(name, str) and name.strip() else None


def _renamed(result: Result) -> Result:
    """A page of posts or comments with the names of the Instagram fields, which the core reads."""
    rows = result.data.get("data") if result.ok and result.data else None
    if not isinstance(rows, list):
        return result
    names = {"message": "text", "created_time": "timestamp"}
    return replace(result, data={**result.data, "data": [
        {names.get(key, key): value for key, value in row.items()} for row in rows if isinstance(row, dict)]})
