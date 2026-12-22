"""The code-word state machine.

comment/DM keyword -> greet (one message, button, no link, no delay)
  -> [comment source] public reply under the comment, after the greet attempt (it carries the DM fallback)
  -> button press (postback) -> pause 5/10/15 s -> follow check (re-checks)
       -> follower: material with link buttons
       -> not yet / unknown: "not seeing a follow" with a reusable "check again" button

Flow states: new, greeted, greet_unconfirmed, refused, failed, expired, pressed, checking, not_subscribed,
delivered, unconfirmed, stale (a press-chain ran out of the 24 h window; a new press restarts it).

Every job result is committed in ONE transaction: job status, flow state, successor jobs, send log, account pauses.
Network calls happen outside transactions.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import random
import re
import secrets as pysecrets
import sqlite3
import time
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable

from . import events as ev
from . import alerts, analytics, broadcast_delivery, messaging_profile
from .config import Account
from .contacts import (ContactError, _valid_id, ensure_contact, erased_since, is_stop, opted_out, remember_stop,
                       set_consent)
from .entrypoints import ITEM_PREFIX
from .erasure import forget_older
from .flow_messages import SIGNATURE_KEY
from .flow_spec import TEXT_BUTTONS_CHARS
from .inbox import _check_reply_text, is_paused, mark_taken, record_inbound
from .matching import find, find_home, normalize
from .meta import RATE_CODES, Graph, Result
from .store import Store
from .texts import WordSpec, press_delay_s, render_greeting, spec_from_json

log = logging.getLogger("dmtrigger.flow")

DAY = 86400.0
PRIVATE_REPLY_WINDOW = 7 * DAY - 3600       # Meta: 7 days after the comment; keep an hour of margin
LIVE_REPLY_WINDOW = 600                     # Meta: only while the broadcast runs, and nothing tells us it ended
DM_WINDOW = DAY - 300                       # 24 h after the user's last action
RECHECK_AFTER_GREETING = [20]               # after the first check, if not following yet
RECHECK_AFTER_RECHECK = [20, 20]            # "check again": +20 s, +40 s (Meta updates the follow late)
MAX_RETRIES = 5
INBOX_KEEP = 7 * DAY
SEEN_KEEP = 9 * DAY
HOME_RECHECK_S = 6 * 3600                   # a caption without a code word is re-read at most every 6 h
CAPTION_BACKOFF_S = 60                      # after a failed caption read, so comments do not wait on Meta one by one

# Caption "comment 'BAKTOOL'" / 'напиши «промпт»' / 'слово "гайд"' ... -- the word a reel advertises,
# straight quotes or paired curly/guillemets, bounded keywords only.
_CAPTION_QUOTES = r'(?:"([^"\n]{2,40})"|\'([^\'\n]{2,40})\'|\u201c([^\u201c\u201d\n]{2,40})\u201d|' \
                  r'\u00ab([^\u00ab\u00bb\n]{2,40})\u00bb|\u2018([^\u2018\u2019\n]{2,40})\u2019|' \
                  r'\u201e([^\u201e\u201c\n]{2,40})\u201c)'
_HOME_CAPTION = re.compile(
    r"(?<!\w)(?:comment|\u043d\u0430\u043f\u0438\u0448\u0438|\u043f\u0438\u0448\u0438|\u043a\u043e\u043c\u043c\u0435\u043d\u0442|"
    r"\u0441\u043b\u043e\u0432\u043e)(?!\w)\s*[:\u2014\u2013-]?\s*" + _CAPTION_QUOTES,
    re.IGNORECASE)
_CURSOR = re.compile(r"^[A-Za-z0-9._~+/=-]+$")

PRIO = {"check": 0, "material": 0, "not_subscribed": 0, "send_dm": 0, "greet_dm": 1, "greet_comment": 2,
        "send_private": 2, "send_comment": 3, "comment_reply": 3, "greet_catchup": 4, "sequence_step": 5}
PRODUCT_SEND_KINDS = frozenset({"send_dm", "send_private", "send_comment"})
PRIVATE_KINDS = ("greet_comment", "greet_catchup", "send_private")
PRESSABLE = ("new", "greeted", "greet_unconfirmed", "stale")
# a DM keyword is not a new start while one of these is in progress or just happened
DM_BUSY = ("new", "greeted", "pressed", "checking", "not_subscribed", "delivered")


@dataclass
class Word:
    id: int
    spec: WordSpec


class Engine:
    def __init__(self, account: Account, store: Store, graph: Graph, *, rng: random.Random | None = None,
                 clock=time.time):
        self.acc = account
        self.lim = account.limits
        self.db = store
        self.graph = graph
        self.rng = rng or random.SystemRandom()
        self.clock = clock
        self._caption_retry_at = 0.0
        if bool(store.get_state(SIGNATURE_KEY)) != account.signature:
            with store.tx() as c:
                store.set_state(c, SIGNATURE_KEY, account.signature)

    def use_account(self, ig_user_id: str, username: str) -> None:
        """The connected account changed while running (see connection.py)."""
        self.acc = replace(self.acc, ig_user_id=ig_user_id, username=username)

    # ------------------------------------------------------------------ inbox
    def ingest(self, raw: bytes) -> bool:
        """Persist a verified webhook body. Returns False for an exact duplicate delivery."""
        digest = hashlib.sha256(raw).hexdigest()
        with self.db.tx() as c:
            Store.set_state(c, "webhook_last_event_at", self.clock())
            if not getattr(self.graph, "token_fp", "-"):
                return False                    # no account connected: nothing to answer, keep no personal data
            cur = c.execute("INSERT OR IGNORE INTO inbox (received_at, digest, body) VALUES (?, ?, ?)",
                            (self.clock(), digest, raw))
            return cur.rowcount == 1

    def process_inbox(self, limit: int = 100) -> int:
        if not self.acc.ig_user_id:
            return 0                            # the account id is still being looked up: keep the events queued
        rows = self.db.q("SELECT id, body FROM inbox WHERE processed_at IS NULL ORDER BY id LIMIT ?", (limit,))
        for row in rows:
            errors = []
            try:
                envelope = json.loads(bytes(row["body"]).decode("utf-8"))
                events = ev.parse(envelope, self.acc.ig_user_id)
                stories = {
                    (event["contact_id"], event["id"].partition(":")[2]): event
                    for event in ev.parse_product(envelope, self.acc.ig_user_id)
                    if event["type"] in ("story_reply", "story_mention")
                }
            except Exception as exc:          # malformed but signed: quarantine, never block the queue
                events, stories, errors = [], {}, [type(exc).__name__]
            for e in events:                    # one bad event must not drop its neighbours
                try:
                    story = stories.pop((e.igsid, e.mid), None) if isinstance(e, ev.DirectText) else None
                    if story is None:
                        self.handle(e)
                    else:
                        self.on_direct(e, story=story)
                except Exception as exc:
                    errors.append(type(exc).__name__)
                    log.error("inbox %s: %s while handling %s", row["id"], type(exc).__name__, type(e).__name__)
            for (contact_id, mid), story in stories.items():
                try:
                    self.on_direct(ev.DirectText(mid, contact_id, story["text"], story["at"]), story=story)
                except Exception as exc:
                    errors.append(type(exc).__name__)
                    log.error("inbox %s: %s while handling a story", row["id"], type(exc).__name__)
            with self.db.tx() as c:
                c.execute("UPDATE inbox SET processed_at=?, error=? WHERE id=?",
                          (self.clock(), ",".join(errors) or None, row["id"]))
        return len(rows)

    def housekeeping(self) -> None:
        now = self.clock()
        with self.db.tx() as c:
            c.execute("DELETE FROM inbox WHERE processed_at IS NOT NULL AND received_at<?", (now - INBOX_KEEP,))
            c.execute("DELETE FROM seen_events WHERE at<?", (now - SEEN_KEEP,))
            # by now nothing from before the erasure can arrive again; only a STOP is kept for good
            c.execute("DELETE FROM erased_contacts WHERE opted_out=0 AND erased_at<?", (now - SEEN_KEEP,))
        if self.acc.retention_days:
            forget_older(self.db, now - self.acc.retention_days * 86400)

    def handle(self, e: ev.Event) -> None:
        if isinstance(e, ev.Comment):
            self.on_comment(e)
        elif isinstance(e, ev.DirectText):
            self.on_direct(e)
        elif isinstance(e, ev.Postback):
            self.on_postback(e)
        elif isinstance(e, ev.ReferralOpen):
            self.on_referral(e)

    # ------------------------------------------------------------------ words
    def aliases(self) -> dict[str, int]:
        rows = self.db.q("SELECT a.alias, a.word_id FROM aliases a JOIN words w ON w.id=a.word_id WHERE w.active=1")
        return {r["alias"]: r["word_id"] for r in rows}

    def word(self, word_id: int) -> Word:
        row = self.db.q1("SELECT id, spec FROM words WHERE id=?", (word_id,))
        if row is None:
            raise LookupError(word_id)
        return Word(row["id"], spec_from_json(json.loads(row["spec"])))

    def _media_ok(self, word_id: int, media_id: str) -> bool:
        rows = self.db.q("SELECT media_id FROM word_media WHERE word_id=?", (word_id,))
        return not rows or any(r["media_id"] == media_id for r in rows)

    def _home_word(self, media_id: str) -> int | None:
        """The word this reel advertises in its caption; the generous matching applies only under it.
        A media-bound word answers without an API call, the caption lookup is cached per media."""
        bound = self.db.q("SELECT wm.word_id FROM word_media wm JOIN words w ON w.id=wm.word_id "
                          "WHERE wm.media_id=? AND w.active=1", (media_id,))
        if len(bound) == 1:
            return bound[0]["word_id"]
        now = self.clock()
        row = self.db.q1("SELECT word_id, checked_at FROM media_home WHERE media_id=?", (media_id,))
        if row is not None:
            if row["word_id"] is not None:
                active = self.db.q1("SELECT 1 FROM words WHERE id=? AND active=1", (row["word_id"],))
                return row["word_id"] if active else None
            if now - row["checked_at"] < HOME_RECHECK_S:
                return None
        if (now < self._caption_retry_at or self.db.get_state("token_blocked")
                or float(self.db.get_state("pause_all_until", 0) or 0) > now):
            return None                    # reconcile brings the comment back once Meta answers again
        res = self.graph.get(media_id, {"fields": "caption"})
        if not self._read_ok(res):
            self._caption_retry_at = now + CAPTION_BACKOFF_S
            return None                    # no cache write: a lost lookup is retried on the next comment
        word_id = None
        caption = (res.data or {}).get("caption") or ""
        aliases = self.aliases()
        for m in _HOME_CAPTION.finditer(caption):
            phrase = next((g for g in m.groups() if g is not None), "")
            word_id = aliases.get(normalize(phrase))
            if word_id is not None:
                break
        with self.db.tx() as c:
            c.execute("INSERT INTO media_home (media_id, word_id, checked_at) VALUES (?, ?, ?) "
                      "ON CONFLICT(media_id) DO UPDATE SET word_id=excluded.word_id, checked_at=excluded.checked_at",
                      (media_id, word_id, now))
        return word_id

    # ------------------------------------------------------------------ events
    def _start_comment_graph(self, c, e: ev.Comment, commented_at: float, *, now: float) -> bool:
        """Offer the comment to the published graphs. True when it is settled and nobody else may answer it."""
        from .flow_dispatch import dispatch

        if not c.execute("SELECT 1 FROM flow_defs WHERE active_version IS NOT NULL AND deleted_at IS NULL "
                         "LIMIT 1").fetchone():
            return False
        if c.execute("SELECT 1 FROM comment_claims WHERE comment_id=?", (e.comment_id,)).fetchone():
            return True
        if erased_since(c, e.igsid, commented_at):
            return True
        _upsert_contact(c, e.igsid, username=e.username, now=now)
        event = {"id": "comment:" + e.comment_id, "type": "live_comment" if e.live else "comment",
                 "at": commented_at, "contact_id": e.igsid, "comment_id": e.comment_id,
                 "media_id": e.media_id, "text": e.text}
        claimed = c.execute("SELECT 1 FROM flow_runs WHERE contact_id=? AND source_event_id=? LIMIT 1",
                            (e.igsid, event["id"])).fetchone()
        if claimed:
            return True
        if not dispatch(c, event, now=now):
            return False
        _transcribe(c, e.igsid, event["id"], e.text, kind="comment", media_id=e.media_id, now=now)
        return True

    def on_comment(self, e: ev.Comment) -> None:
        now = self.clock()
        if e.live:
            # Only graphs listen to broadcasts, and an answer makes sense only while one is running.
            commented_at = min(e.at or now, now)
            if _valid_id(e.igsid) and now - commented_at < LIVE_REPLY_WINDOW:
                with self.db.tx() as c:
                    self._start_comment_graph(c, e, commented_at, now=now)
            return
        hit = find(e.text, self.aliases())
        if not hit:
            with self.db.tx() as c:
                existing = c.execute("SELECT 1 FROM contacts WHERE igsid=?", (e.igsid,)).fetchone()
                if existing is not None and _contact_opted_out(c, e.igsid):
                    return
            # Under the reel advertising the word, a viewer's typos still match.
            home = self._home_word(e.media_id)
            if home:
                hit = find_home(e.text, {a: w for a, w in self.aliases().items() if w == home})
                if hit:
                    log.info("home match media %s word %s", e.media_id, hit[0])
        if hit and not self._media_ok(hit[0], e.media_id):
            hit = None
        commented_at = min(e.at or now, now)
        if now - commented_at > PRIVATE_REPLY_WINDOW:
            return
        if not hit and _valid_id(e.igsid):
            with self.db.tx() as c:
                if self._start_comment_graph(c, e, commented_at, now=now):
                    return
        if not hit:
            return
        word_id, _ = hit
        with self.db.tx() as c:
            if erased_since(c, e.igsid, commented_at):
                return
            if c.execute("SELECT 1 FROM flow_runs WHERE source_event_id=? LIMIT 1",
                         ("comment:" + e.comment_id,)).fetchone():
                return
            existing = c.execute("SELECT 1 FROM contacts WHERE igsid=?", (e.igsid,)).fetchone()
            if existing is not None and _contact_opted_out(c, e.igsid):
                return
            try:
                c.execute("INSERT INTO comment_claims (comment_id, igsid, media_id, created_at) VALUES (?, ?, ?, ?)",
                          (e.comment_id, e.igsid, e.media_id, now))
            except sqlite3.IntegrityError:
                return       # this comment, or this person under this post, already got the one message
            _upsert_contact(c, e.igsid, username=e.username, now=now)
            if _contact_opted_out(c, e.igsid):
                return
            fid = self._new_flow(c, word_id, e.igsid, e.username, "comment", e.comment_id, e.media_id, commented_at)
            c.execute("UPDATE comment_claims SET flow_id=? WHERE comment_id=?", (fid, e.comment_id))
            self._job(c, fid, "greet_comment", now, deadline=commented_at + PRIVATE_REPLY_WINDOW)
            _transcribe(c, e.igsid, "comment:" + e.comment_id, e.text, kind="comment", media_id=e.media_id, now=now)
        log.info("comment -> flow %s (word %s)", fid, word_id)

    def on_direct(self, e: ev.DirectText, *, story: dict | None = None, tap=None) -> None:
        """The person wrote to us, so the 24 h window is open. A keyword here is the advertised fallback.

        ``tap`` is the open transaction of a tapped starter or menu item that started nothing: its title counts as
        a typed message, except that it does not answer an open question.
        """
        now = self.clock()
        stopped = is_stop(e.text)
        hit = None if stopped else find(e.text, self.aliases())
        action_at = min(e.at or now, now)
        with self.db.tx() if tap is None else nullcontext(tap) as c:
            if erased_since(c, e.igsid, action_at):
                if stopped:
                    remember_stop(c, e.igsid)
                return
            if not self._first_seen(c, "mid:" + e.mid):
                return
            row = c.execute("SELECT deleted_at FROM contacts WHERE igsid=?", (e.igsid,)).fetchone()
            tombstoned = row is not None and row["deleted_at"] is not None
            if stopped:
                if tombstoned:
                    return                     # tombstones stay redacted and already opt out fail-closed
                _upsert_contact(c, e.igsid, action_at=action_at, now=now)
                try:
                    record_inbound(c, e.igsid, external_id="dm:" + e.mid, text=e.text.strip(), now=now)
                    mark_taken(c, "dm:" + e.mid, stop=1)
                except ContactError:
                    log.warning("opt-out transcript failed validation")      # the opt-out itself must stand
                set_consent(c, e.igsid, "out", now=now)
                return
            if row is not None and _contact_opted_out(c, e.igsid):
                return
            _upsert_contact(c, e.igsid, action_at=action_at, now=now)
            if _contact_opted_out(c, e.igsid):
                return
            event_id = story["id"] if story is not None else "dm:" + e.mid
            if e.text.strip():
                try:
                    record_inbound(c, e.igsid, external_id=event_id, text=e.text, now=now)
                except ContactError:
                    # A transcript validation failure must not change legacy keyword matching.
                    log.warning("DM transcript failed validation")
            origin = e.referral.fields() if e.referral else {}
            if e.referral and _valid_id(e.igsid) and action_at + DM_WINDOW > now:
                from .flow_dispatch import dispatch_referral

                if dispatch_referral(c, {"id": event_id, "contact_id": e.igsid, "at": action_at, "text": e.text},
                                     e.referral, now=now):
                    _taken_by_run(c, e.igsid, event_id)
                    return
            if not e.text.strip() and story is None:
                return
            if story is None and tap is None and _valid_id(e.igsid):
                from .questions import answer

                if answer(c, e.igsid, e.text, external_id=event_id, at=action_at, now=now):
                    return                     # the DM is the answer to a question and starts nothing else
            if not hit and _valid_id(e.igsid) and action_at + DM_WINDOW > now:
                from .flow_dispatch import dispatch

                event = {**(story or {}), "id": event_id, "type": story["type"] if story else "dm",
                         "contact_id": e.igsid, "at": action_at, "text": e.text, **origin}
                if dispatch(c, event, now=now):
                    _taken_by_run(c, e.igsid, event_id)
            if not hit:
                return
            word_id, _ = hit
            busy = c.execute(
                f"SELECT 1 FROM flows WHERE igsid=? AND word_id=? AND created_at>? "
                f"AND state IN ({','.join('?' * len(DM_BUSY))}) LIMIT 1",
                (e.igsid, word_id, now - self.lim.dm_keyword_cooldown_s, *DM_BUSY)).fetchone()
            if busy:
                return
            username = self._username(c, e.igsid)
            fid = self._new_flow(c, word_id, e.igsid, username, "dm", None, None, None)
            mark_taken(c, event_id, flow_id=fid)
            self._job(c, fid, "greet_dm", now, deadline=action_at + DM_WINDOW)
        log.info("dm keyword -> flow %s (word %s)", fid, word_id)

    def on_postback(self, e: ev.Postback) -> None:
        now = self.clock()
        key = "pb:" + (e.mid or f"{e.igsid}:{e.payload}:{e.at}")
        parts = e.payload.split(":")
        press_id = "postback:" + (e.mid or hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest())
        with self.db.tx() as c:
            if erased_since(c, e.igsid, min(e.at or now, now)):
                return
            if not self._first_seen(c, key):
                return
            if e.at and now - e.at > DM_WINDOW:
                return                       # a press delivered too late: the window it opened is gone
            if e.payload.startswith("dmtrigger2:"):
                if _valid_id(e.igsid):
                    from .flow_runs import postback

                    if postback(c, contact_id=e.igsid, payload=e.payload, now=now):
                        _upsert_contact(c, e.igsid, action_at=min(e.at or now, now), now=now)
                    if not _contact_opted_out(c, e.igsid):
                        _transcribe(c, e.igsid, press_id, e.title, kind="press", now=now)
                return
            row = c.execute("SELECT deleted_at FROM contacts WHERE igsid=?", (e.igsid,)).fetchone()
            if row is not None and _contact_opted_out(c, e.igsid):
                return
            _upsert_contact(c, e.igsid, action_at=min(e.at or now, now), now=now)
            if _contact_opted_out(c, e.igsid):
                return
            if e.payload.startswith(ITEM_PREFIX):
                self._item_tap(c, e, press_id, now)
                return
            _transcribe(c, e.igsid, press_id, e.title, kind="press", now=now)
            if len(parts) != 4 or parts[0] != "dmtrigger" or not parts[1].isdigit():
                if _valid_id(e.igsid) and not e.payload.startswith("dmtrigger:"):
                    from .flow_dispatch import dispatch, dispatch_referral

                    event = {"id": "postback:" + key[3:], "contact_id": e.igsid, "at": min(e.at or now, now)}
                    if not (e.referral and dispatch_referral(c, event, e.referral, now=now)):
                        dispatch(c, {**event, "type": "postback", "payload": e.payload,
                                     **(e.referral.fields() if e.referral else {})}, now=now)
                return
            flow = c.execute("SELECT * FROM flows WHERE id=?", (int(parts[1]),)).fetchone()
            if flow is None or flow["igsid"] != e.igsid or not pysecrets.compare_digest(flow["nonce"], parts[3]):
                log.warning("postback for unknown or foreign flow ignored")
                return
            kind = parts[2]
            if kind == "g":
                if flow["state"] not in PRESSABLE:
                    return                   # one-time greeting button
                self._set(c, flow["id"], "pressed", pressed_at=now)
                if not self.lim.follow_gate:
                    # no follow check: the material goes right away to everyone who pressed
                    self._job(c, flow["id"], "material", now, seq=f"p{int(now * 1000)}")
                    return
                delay = press_delay_s(flow["greeting_idx"])
                self._job(c, flow["id"], "check", now + delay, params={"left": RECHECK_AFTER_GREETING},
                          seq=f"g{flow['checks']}-{int(now * 1000)}")
            elif flow["state"] in ("not_subscribed", "stale") and (
                    kind == f"r{flow['prompt_gen']}"
                    or (flow["state"] == "stale" and kind == f"r{flow['prompt_gen'] - 1}")):
                # an expired chain left the user holding the previous button: let it start a new chain
                # "check again": reusable, but each prompt generation starts at most one chain
                c.execute("UPDATE flows SET prompt_gen=prompt_gen+1 WHERE id=?", (flow["id"],))
                self._set(c, flow["id"], "checking")
                self._job(c, flow["id"], "check", now + 3, params={"left": RECHECK_AFTER_RECHECK},
                          seq=f"r{flow['prompt_gen']}")

    def _item_tap(self, c, e: ev.Postback, press_id: str, now: float) -> None:
        """A tap on one of our starters or menu items. The payload only names a row: it never names a flow."""
        from .flow_dispatch import dispatch_referral, start_item

        item = messaging_profile.find_item(c, e.payload)
        title = item["title"] if item else e.title
        if _valid_id(e.igsid):
            event = {"id": press_id, "contact_id": e.igsid, "at": min(e.at or now, now), "text": title}
            origin = e.referral.fields() if e.referral else {}
            if (e.referral and dispatch_referral(c, event, e.referral, now=now)) or (
                    item and item["flow_id"]
                    and start_item(c, item["flow_id"], {**event, **origin, "type": item["kind"]}, now=now)):
                _transcribe(c, e.igsid, press_id, title, kind="press", now=now)
                return
        if title.strip():
            # A removed item, a stopped flow or a payload we never issued: the same as writing these words.
            mid = "tap:" + hashlib.sha256(press_id.encode("utf-8", "surrogatepass")).hexdigest()[:32]
            self.on_direct(ev.DirectText(mid, e.igsid, title, e.at, e.referral), tap=c)

    def on_referral(self, e: ev.ReferralOpen) -> None:
        """The person opened the existing chat through a link or an ad and has written nothing yet.

        Meta says that an ig.me link opens the 24 h window. For an ad the window opens with the first message after
        the click, so an ad alone can only be answered while an earlier window is still open.
        """
        now = self.clock()
        at = min(e.at or now, now)
        if not _valid_id(e.igsid) or at + DM_WINDOW <= now:
            return
        from .flow_dispatch import dispatch_referral

        # Meta sends no id with this event
        key = json.dumps([e.igsid, e.at, e.referral.kind, e.referral.ref, e.referral.ad_id])
        event_id = "referral:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        with self.db.tx() as c:
            if erased_since(c, e.igsid, at) or not self._first_seen(c, event_id):
                return
            known = c.execute("SELECT 1 FROM contacts WHERE igsid=?", (e.igsid,)).fetchone()
            if known and _contact_opted_out(c, e.igsid):
                return
            if e.referral.kind == "ref_link":
                _upsert_contact(c, e.igsid, action_at=at, now=now)
                if _contact_opted_out(c, e.igsid):
                    return                   # an earlier STOP came back with the contact
            elif not known or not self._window_open(e.igsid):
                return
            dispatch_referral(c, {"id": event_id, "contact_id": e.igsid, "at": at}, e.referral, now=now)

    # ------------------------------------------------------------------ catch-up and reconcile
    def schedule_catchups(self) -> int:
        """One more private reply to people whose greeting Instagram refused (account-wide block, not their DMs):
        once per flow, >= 15 min after the comment, within 7 days, 20-40 s apart, a different greeting variant."""
        now = self.clock()
        # skip people who meanwhile reached us another way (DM keyword, another post) for the same word
        rows = self.db.q("SELECT f.id, f.word_id, f.greeting_idx, f.commented_at FROM flows f WHERE f.source='comment' "
                         "AND f.state='refused' AND f.catchup_at IS NULL AND f.created_at<=? AND f.commented_at>? "
                         "AND NOT EXISTS (SELECT 1 FROM flows o WHERE o.igsid=f.igsid AND o.word_id=f.word_id "
                         "AND o.id>f.id) ORDER BY f.id LIMIT ?",
                         (now - self.lim.catchup_after_s, now - PRIVATE_REPLY_WINDOW, self.lim.catchup_per_hour))
        if not rows:
            return 0
        greeting_counts: dict[int, int] = {}
        scheduled = 0
        with self.db.tx() as c:
            due = max(now, float(self.db.get_state("catchup_next_due", 0) or 0))
            for f in rows:
                cur = c.execute(
                    "SELECT id, igsid, word_id, greeting_idx, commented_at, source, state, catchup_at, created_at "
                    "FROM flows WHERE id=?", (f["id"],)).fetchone()
                if (cur is None or cur["source"] != "comment" or cur["state"] != "refused"
                        or cur["catchup_at"] is not None or cur["created_at"] > now - self.lim.catchup_after_s
                        or cur["commented_at"] is None
                        or cur["commented_at"] <= now - PRIVATE_REPLY_WINDOW):
                    continue                 # stale candidate: state moved while waiting for the transaction
                if c.execute("SELECT 1 FROM flows o WHERE o.igsid=? AND o.word_id=? AND o.id>?",
                             (cur["igsid"], cur["word_id"], cur["id"])).fetchone():
                    continue                 # reached us another way meanwhile
                if _contact_opted_out(c, cur["igsid"]):
                    continue
                wid = cur["word_id"]
                if wid not in greeting_counts:
                    greeting_counts[wid] = len(self.word(wid).spec.greetings)
                n = greeting_counts[wid]
                old = cur["greeting_idx"] % n
                idx = 0 if n == 1 else (old + 1 + self.rng.randrange(n - 1)) % n
                c.execute("UPDATE flows SET catchup_at=?, greeting_idx=?, updated_at=? WHERE id=?",
                          (now, idx, now, cur["id"]))
                self._job(c, cur["id"], "greet_catchup", due,
                          deadline=cur["commented_at"] + PRIVATE_REPLY_WINDOW)
                due += self.rng.uniform(*self.lim.catchup_gap_s)
                scheduled += 1
            if scheduled:
                Store.set_state(c, "catchup_next_due", due)
        if scheduled:
            log.info("catch-up scheduled for %d refused greetings", scheduled)
        return scheduled

    def reconcile(self) -> int:
        """Poll recent comments and feed the ones the webhook lost through the normal path (claims dedupe)."""
        now = self.clock()
        r = self.graph.recent_media(self.lim.reconcile_media)
        if not self._read_ok(r):
            return 0
        found = 0
        for m in r.data.get("data") or []:
            if not isinstance(m, dict) or not isinstance(m.get("id"), str):
                continue
            if now - _ts(m.get("timestamp"), now) > PRIVATE_REPLY_WINDOW:
                continue
            after = None
            seen: set[str] = set()
            for _ in range(self.lim.reconcile_comment_pages):
                cr = self.graph.media_comments(m["id"], after, limit=self.lim.reconcile_comment_page_size)
                if not self._read_ok(cr):
                    return found               # quota or error: stop the whole pass, try next time
                for cm in cr.data.get("data") or []:
                    e = self._comment_from_api(cm, m["id"], now)
                    if e is None:
                        continue
                    if self.db.q1("SELECT 1 FROM comment_claims WHERE comment_id=?", (e.comment_id,)):
                        continue
                    if find(e.text, self.aliases()):
                        found += 1
                        log.info("reconcile: comment the webhook missed")
                    self.on_comment(e)
                nxt = _next_after(cr.data)
                if nxt is None or nxt in seen:
                    break
                seen.add(nxt)
                after = nxt
        return found

    def _read_ok(self, r: Result) -> bool:
        """Polling shares the app's quota with sends: honour quota headers and rate limits right away."""
        if r.pause_s or r.outcome == "rate_limit":
            with self.db.tx() as c:
                pause(c, "pause_all_until", self.clock() + max(r.pause_s, self.lim.rate_limit_pause_s
                                                               if r.outcome == "rate_limit" else 0))
        return r.ok and isinstance(r.data, dict) and not r.pause_s

    def note_limits(self, r: Result) -> None:
        """What an answer outside the job queue says about the whole account: quota pauses and a dead token."""
        self._read_ok(r)
        if r.outcome == "token":
            with self.db.tx() as c:
                self._token_rejected(c, self.clock())

    def _comment_from_api(self, cm: object, media_id: str, now: float) -> ev.Comment | None:
        if not isinstance(cm, dict):
            return None
        frm = cm.get("from") if isinstance(cm.get("from"), dict) else {}
        cid, text, sender = cm.get("id"), cm.get("text"), frm.get("id")
        if not (isinstance(cid, str) and isinstance(text, str) and isinstance(sender, str)):
            return None
        if sender == self.acc.ig_user_id or frm.get("username") == self.acc.username:
            return None
        at = _ts(cm.get("timestamp"), 0.0)
        if not at or now - at > self.lim.reconcile_lookback_s or now - at < self.lim.reconcile_grace_s:
            return None
        uname = frm.get("username") if isinstance(frm.get("username"), str) else None
        return ev.Comment(cid, sender, uname, media_id, text, at)

    # ------------------------------------------------------------------ jobs
    def run_job(self, job: sqlite3.Row) -> Result | None:
        """Execute one job already marked 'sending'. Returns the Graph result (None if nothing was sent)."""
        if job["flow_id"] is None:
            return self._run_product_job(job)
        kind = job["kind"]
        now = self.clock()
        status, note, flow = self._preflight(job)
        if status is not None:
            return self._commit(job, None, status, note)
        assert flow is not None
        if job["deadline_at"] and now > job["deadline_at"]:
            return self._commit(job, None, "expired", "deadline",
                                lambda c: kind.startswith("greet") and self._set(c, flow["id"], "expired"))
        if kind in ("check", "material", "not_subscribed"):
            if flow["state"] == "delivered":
                return self._commit(job, None, "cancelled", "already delivered")
            if not self._window_open(flow["igsid"]):
                return self._commit(job, None, "expired", "24h window closed",
                                    lambda c: self._set(c, flow["id"], "stale"))
        word = self.word(flow["word_id"])
        if kind in ("greet_comment", "greet_dm", "greet_catchup"):
            return self._greet(job, flow, word)
        if kind == "comment_reply":
            if not word.spec.comment_replies:
                return self._commit(job, None, "cancelled", "no replies")
            r = self.graph.comment_reply(flow["comment_id"], self.rng.choice(word.spec.comment_replies))
            return self._commit(job, r)
        if kind == "check":
            return self._check(job, flow)
        if kind == "material":
            buttons = [{"type": "web_url", "url": b.url, "title": b.title} for b in word.spec.material_buttons]
            r = self.graph.dm_buttons(flow["igsid"], word.spec.material, buttons)

            def after(c):
                if r.ok:
                    self._set(c, flow["id"], "delivered", delivered_at=now)
                elif r.outcome == "unconfirmed":
                    self._set(c, flow["id"], "unconfirmed")
                elif r.outcome == "permanent":
                    self._set(c, flow["id"], "failed")
            return self._commit(job, r, after=after)
        if kind == "not_subscribed":
            payload = f"dmtrigger:{flow['id']}:r{flow['prompt_gen']}:{flow['nonce']}"
            r = self.graph.dm_buttons(flow["igsid"], word.spec.not_subscribed,
                                      [{"type": "postback", "title": word.spec.recheck_button, "payload": payload}])
            return self._commit(job, r, after=lambda c: r.outcome in ("ok", "unconfirmed", "permanent")
                                and self._set(c, flow["id"], "not_subscribed"))
        return self._commit(job, None, "failed", "unknown kind")

    def _run_product_job(self, job: sqlite3.Row) -> Result | None:
        kind = job["kind"]
        if kind == "read_follower":
            return self._read_follower(job)
        if kind not in PRODUCT_SEND_KINDS:
            return self._commit(job, None, "failed", "unknown kind")
        status, note, _ = self._preflight(job)
        if status is not None:
            return self._commit(job, None, status, note)
        now = self.clock()
        if job["deadline_at"] and now >= job["deadline_at"]:
            return self._commit(job, None, "expired", "deadline")
        igsid = job["contact_id"]
        if kind == "send_dm" and (not isinstance(igsid, str) or not self._product_window_open(igsid, now)):
            return self._commit(job, None, "expired", "24h window closed")
        try:
            params = json.loads(job["params"] or "{}")
        except (TypeError, ValueError):
            return self._commit(job, None, "failed", "invalid params")
        if not isinstance(params, dict):
            return self._commit(job, None, "failed", "invalid params")
        sequence_send = _is_sequence_send(job)
        automated = (job["run_id"] is not None or sequence_send or _is_contact_send(job)
                     or broadcast_delivery.is_broadcast_send(job))
        if params.get("author_type") != ("automation" if automated else "agent"):
            return self._commit(job, None, "failed", "unsupported author_type")
        buttons = params.get("buttons", [])
        if not isinstance(buttons, list) or (buttons and not automated):
            return self._commit(job, None, "failed", "unsupported buttons")
        try:
            text = params["text"] if job["run_id"] is not None else _check_reply_text(params.get("text"))
            if buttons and len(text) > TEXT_BUTTONS_CHARS:
                raise ValueError("text is too long for a message with buttons")
        except ValueError:
            return self._commit(job, None, "failed", "invalid text")
        # Plain-text DM: same endpoint as dm_buttons, without the button template wrapper.
        # The response id is intentionally not persisted (external_id stays NULL).
        if kind == "send_private":
            r = self.graph.private_reply_button(params["comment_id"], text, buttons[0]["title"], buttons[0]["payload"])
        elif kind == "send_comment":
            r = self.graph.comment_reply(params["comment_id"], text)
        elif params.get("image"):
            r = self.graph.dm_image(igsid, params["image"])
        elif params.get("cards"):
            r = self.graph.dm_cards(igsid, params["cards"])
        elif params.get("quick_replies"):
            r = self.graph.dm_quick_replies(igsid, text, params["quick_replies"])
        elif buttons:
            r = self.graph.dm_buttons(igsid, text, buttons)
        else:
            r = self.graph.dm_text(igsid, text)
        if not sequence_send or not r.ok:
            return self._commit(job, r)

        from .sequence_delivery import SequenceError, complete_step

        def after(c):
            try:
                complete_step(c, subscription_id=params["subscription_id"],
                              position=params["position"], status="done", now=self.clock())
            except SequenceError as exc:
                log.warning("sequence send %s did not advance: %s", job["id"], exc.code)

        return self._commit(job, r, after=after)

    def _read_follower(self, job: sqlite3.Row) -> Result | None:
        """The live read behind `contact.is_follower`; any failure is an unknown status, not a failed run."""
        from .actions import complete_follower

        status, note, _ = self._preflight(job)
        if status is not None:
            return self._commit(job, None, status, note)
        following, _, r = self.graph.follows_us(job["contact_id"])
        if r.outcome == "rate_limit" or (r.outcome == "retry" and job["attempts"] < MAX_RETRIES):
            return self._commit(job, r, log_send=False)
        return self._commit(job, r, "done", json.dumps({"following": following}), log_send=False,
                            after=lambda c: complete_follower(c, job, following, now=self.clock()))

    def _product_window_open(self, igsid: str, now: float) -> bool:
        """Current normal messaging window for a product send: closed exactly at DM_WINDOW."""
        row = self.db.q1("SELECT last_user_action_at FROM contacts WHERE igsid=?", (igsid,))
        if row is None:
            return False
        last_action = row["last_user_action_at"]
        if isinstance(last_action, bool) or not isinstance(last_action, (int, float)):
            return False
        try:
            last_action = float(last_action)
        except (OverflowError, ValueError):
            return False
        return math.isfinite(last_action) and last_action != 0.0 and now - last_action < DM_WINDOW

    def _greet(self, job: sqlite3.Row, flow: sqlite3.Row, word: Word) -> Result:
        greeting = word.spec.greetings[flow["greeting_idx"] % len(word.spec.greetings)]
        text = render_greeting(greeting, flow["username"])
        payload = f"dmtrigger:{flow['id']}:g:{flow['nonce']}"
        if job["kind"] in PRIVATE_KINDS:
            r = self.graph.private_reply_button(flow["comment_id"], text, word.spec.greeting_button, payload)
        else:
            r = self.graph.dm_buttons(flow["igsid"], text,
                                      [{"type": "postback", "title": word.spec.greeting_button, "payload": payload}])
        now = self.clock()

        def after(c):
            state = {"ok": "greeted", "unconfirmed": "greet_unconfirmed", "thread_refused": "refused",
                     "permanent": "failed", "token": "failed"}.get(r.outcome)
            if state:
                self._set(c, flow["id"], state)
            if (job["kind"] == "greet_comment" and word.spec.comment_replies
                    and r.outcome in ("ok", "unconfirmed", "thread_refused")):
                # the reply under the comment carries the fallback "write the word in DM",
                # which is exactly what a person needs when the DM did not arrive
                self._job(c, flow["id"], "comment_reply", now + self.rng.uniform(2, 8))
        return self._commit(job, r, after=after)

    def _check(self, job: sqlite3.Row, flow: sqlite3.Row) -> Result:
        following, username, r = self.graph.follows_us(flow["igsid"])
        params = json.loads(job["params"] or "{}")
        left = list(params.get("left") or [])
        now = self.clock()
        if r.outcome in ("rate_limit", "token") or (r.outcome == "retry" and job["attempts"] < MAX_RETRIES):
            return self._commit(job, r)      # re-queued or blocked as a whole, no state change

        def after(c):
            if username:
                _upsert_contact(c, flow["igsid"], username=username)
            c.execute("UPDATE flows SET checks=checks+1, updated_at=? WHERE id=?", (now, flow["id"]))
            if following is True:
                self._set(c, flow["id"], "checking")
                self._job(c, flow["id"], "material", now, seq=job["dedupe_key"])
            elif left:
                self._job(c, flow["id"], "check", now + left[0], params={"left": left[1:]},
                          seq=f"{job['dedupe_key']}+")
            else:
                # not following, or Meta never said: ask again, the "check again" button recovers both
                self._job(c, flow["id"], "not_subscribed", now, seq=job["dedupe_key"])
        return self._commit(job, r, "done", json.dumps({"following": following}), after, log_send=False)

    # ------------------------------------------------------------------ commit
    def _commit(self, job: sqlite3.Row, r: Result | None, status: str | None = None, note: str | None = None,
                after: Callable | None = None, *, log_send: bool = True) -> Result | None:
        """One transaction for everything a job result changes."""
        now = self.clock()
        requeue_at = None
        if r is not None and status is None:
            if r.outcome == "rate_limit":
                requeue_at = now + self.lim.rate_limit_pause_s + self.rng.uniform(0, self.lim.rate_limit_jitter_s)
            elif r.outcome == "retry":
                if job["attempts"] < MAX_RETRIES:
                    requeue_at = now + 30 * job["attempts"]
                else:
                    status, note = "failed", "not sent after retries"
            if status is None and requeue_at is None:
                status = {"ok": "done", "unconfirmed": "unconfirmed"}.get(r.outcome, "failed")
                note = json.dumps({"outcome": r.outcome, "code": r.code, "sub": r.subcode})
        with self.db.tx() as c:
            cur_job = c.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
            probe = cur_job if cur_job is not None else job
            suppressed = (
                (cur_job is not None and cur_job["status"] == "cancelled")
                or job_suppressed(c, probe) is not None
            )
            if suppressed:
                # An in-flight result/audit is preserved, but cancelled or suppressed work
                # must not resume: no requeue, no flow transition, no successor jobs.
                if requeue_at is not None:
                    status = "cancelled"
                    note = json.dumps({"outcome": r.outcome, "code": r.code, "sub": r.subcode,
                                       "suppressed": True})
                requeue_at = None
                after = None
            if requeue_at is not None:
                c.execute("UPDATE jobs SET status='pending', due_at=?, updated_at=? WHERE id=?",
                          (requeue_at, now, job["id"]))
                sync_linked_message(c, job["id"], "pending")
            else:
                c.execute("UPDATE jobs SET status=?, result=?, updated_at=? WHERE id=?",
                          (status, note, now, job["id"]))
                if after is not None:
                    after(c)
                sync_linked_message(c, job["id"], status)
            if r is not None:
                self._account_effects(c, job, r, now, log_send)
        return r

    def _account_effects(self, c, job: sqlite3.Row, r: Result, now: float, log_send: bool) -> None:
        igsid = ""
        keys = job.keys()
        flow_id = job["flow_id"] if "flow_id" in keys else None
        if flow_id is not None:
            flow = c.execute("SELECT igsid FROM flows WHERE id=?", (flow_id,)).fetchone()
            igsid = flow["igsid"] if flow else ""
        elif "contact_id" in keys and job["contact_id"]:
            # an erased person must not come back through the log of a send that was in flight
            known = c.execute("SELECT 1 FROM contacts WHERE igsid=?", (job["contact_id"],)).fetchone()
            igsid = job["contact_id"] if known else ""
        if log_send and r.outcome != "retry":
            c.execute("INSERT INTO sends (job_id, at, kind, ok, http_status, error_code, error_subcode, igsid)"
                      " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (job["id"], now, job["kind"], int(r.ok), r.status, r.code, r.subcode, igsid))
        if r.pause_s:
            pause(c, "pause_all_until", now + r.pause_s)
        if r.outcome == "rate_limit" or r.code in RATE_CODES or r.subcode == 2534040:
            pause(c, "pause_all_until",
                  now + self.lim.rate_limit_pause_s + self.rng.uniform(0, self.lim.rate_limit_jitter_s))
            alerts.emit(c, "rate_limit", now=now)
            log.warning("rate limited (code %s/%s): account paused", r.code, r.subcode)
        if r.outcome == "token" or r.code == 190:
            self._token_rejected(c, now)
        if job["kind"] in PRIVATE_KINDS:
            self._refusals(c, now, r, igsid)

    def _token_rejected(self, c, now: float) -> None:
        Store.set_state(c, "token_blocked", True)
        Store.set_state(c, "token_fp", getattr(self.graph, "token_fp", ""))
        alerts.emit(c, "meta_token_rejected", now=now)
        log.error("access token rejected (190): all sends stopped until the token is replaced")

    def _refusals(self, c, now: float, r: Result, igsid: str) -> None:
        """3 refusals 2534001 from different people within 10 min, no delivery between = account block."""
        if r.ok:
            Store.set_state(c, "refusals", [])
            return
        if r.outcome != "thread_refused":
            return
        row = c.execute("SELECT value FROM account_state WHERE key='refusals'").fetchone()
        hist = [x for x in (json.loads(row["value"]) if row else []) if now - x[0] < self.lim.block_window_s]
        hist.append([now, igsid])
        if len({x[1] for x in hist}) >= self.lim.block_burst:
            pause(c, "pause_private_until", now + self.lim.block_pause_s)
            alerts.emit(c, "private_replies_blocked", now=now)
            hist = []
            log.warning("Instagram refuses new conversations: private replies paused %d s", self.lim.block_pause_s)
        Store.set_state(c, "refusals", hist)

    # ------------------------------------------------------------------ helpers
    def expire_job(self, c, job: sqlite3.Row, now: float) -> None:
        """Book deadline expiry for a job held by a contact pause (no Meta call)."""
        c.execute("UPDATE jobs SET status='expired', result='deadline', updated_at=? WHERE id=?",
                  (now, job["id"]))
        sync_linked_message(c, job["id"], "expired")
        if job["flow_id"] is not None and job["kind"].startswith("greet"):
            self._set(c, job["flow_id"], "expired")

    def _preflight(self, job: sqlite3.Row):
        """Latest flow/contact state and consent check before run_job reaches the network.

        Returns ``(status, note, flow)``; ``status`` is None when the send may proceed.
        Legacy jobs carry ``flow_id``; product jobs carry ``contact_id`` only.
        """
        with self.db.tx() as c:
            cur_job = c.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
            probe = cur_job if cur_job is not None else job
            keys = probe.keys()
            flow_id = probe["flow_id"] if "flow_id" in keys else None
            flow = None
            if flow_id is not None:
                flow = c.execute("SELECT * FROM flows WHERE id=?", (flow_id,)).fetchone()
                if flow is None:
                    return "cancelled", "no flow", None
            if cur_job is not None and cur_job["status"] == "cancelled":
                return "cancelled", "job cancelled", flow
            reason = job_suppressed(c, probe)
            if reason:
                return "cancelled", reason, flow
            if (probe["run_id"] is not None or _is_sequence_send(probe) or _is_contact_send(probe)) and is_paused(c, probe["contact_id"], now=self.clock()):
                return "pending", "automation paused", flow
            if broadcast_delivery.is_broadcast_send(probe):
                status, note = broadcast_delivery.preflight(c, probe, now=self.clock())
                return status, note, flow
            return None, None, flow

    def _new_flow(self, c, word_id, igsid, username, source, comment_id, media_id, commented_at) -> int:
        now = self.clock()
        idx = self.rng.randrange(len(self.word(word_id).spec.greetings))
        cur = c.execute(
            "INSERT INTO flows (word_id, igsid, username, source, comment_id, media_id, commented_at, greeting_idx,"
            " nonce, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)",
            (word_id, igsid, username, source, comment_id, media_id, commented_at, idx,
             pysecrets.token_hex(8), now, now))
        return int(cur.lastrowid)

    def _job(self, c, flow_id: int, kind: str, due: float, *, deadline: float | None = None,
             params: dict | None = None, seq: str = "") -> None:
        now = self.clock()
        c.execute("INSERT OR IGNORE INTO jobs (flow_id, kind, due_at, deadline_at, dedupe_key, priority, params,"
                  " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (flow_id, kind, due, deadline, f"{kind}:{flow_id}:{seq}", PRIO.get(kind, 5),
                   json.dumps(params or {}), now, now))

    def _set(self, c, flow_id: int, state: str, **cols) -> bool:
        sets = ["state=?", "updated_at=?"] + [f"{k}=?" for k in cols]
        c.execute(f"UPDATE flows SET {', '.join(sets)} WHERE id=?",
                  (state, self.clock(), *cols.values(), flow_id))
        return True

    def _username(self, c, igsid: str) -> str | None:
        row = c.execute("SELECT username FROM contacts WHERE igsid=?", (igsid,)).fetchone()
        return row["username"] if row else None

    def _first_seen(self, c, key: str) -> bool:
        return c.execute("INSERT OR IGNORE INTO seen_events (key, at) VALUES (?, ?)", (key, self.clock())).rowcount == 1

    def _window_open(self, igsid: str) -> bool:
        row = self.db.q1("SELECT last_user_action_at FROM contacts WHERE igsid=?", (igsid,))
        return bool(row and row["last_user_action_at"] and self.clock() - row["last_user_action_at"] < DM_WINDOW)


def _upsert_contact(c, igsid: str, *, username: str | None = None,
                    action_at: float | None = None, now: float | None = None) -> None:
    """Use contacts.ensure_contact for Meta ids; keep raw fixtures with non-numeric ids working."""
    if _valid_id(igsid):
        ensure_contact(c, igsid, username=username, action_at=action_at, now=now)
        return
    c.execute(
        "INSERT INTO contacts (igsid, username, last_user_action_at) VALUES (?, ?, ?) "
        "ON CONFLICT(igsid) DO UPDATE SET "
        " username = COALESCE(excluded.username, contacts.username), "
        " last_user_action_at = CASE "
        "  WHEN excluded.last_user_action_at IS NULL THEN contacts.last_user_action_at "
        "  WHEN contacts.last_user_action_at IS NULL THEN excluded.last_user_action_at "
        "  WHEN excluded.last_user_action_at > contacts.last_user_action_at "
        "   THEN excluded.last_user_action_at "
        "  ELSE contacts.last_user_action_at END "
        "WHERE contacts.deleted_at IS NULL",
        (igsid, username, action_at),
    )


def _transcribe(c, igsid: str, external_id: str, text: str, *, kind: str, now: float,
                media_id: str | None = None) -> None:
    """Show a comment or a press in the conversation; what the transcript refuses never stops the flow."""
    try:
        record_inbound(c, igsid, external_id=external_id, text=text, kind=kind, media_id=media_id, now=now)
    except ContactError:
        log.warning("%s transcript failed validation", kind)


def _taken_by_run(c, igsid: str, event_id: str) -> None:
    run = c.execute("SELECT id FROM flow_runs WHERE contact_id=? AND source_event_id=?", (igsid, event_id)).fetchone()
    mark_taken(c, event_id, run_id=run["id"])


def _contact_opted_out(c, igsid: str) -> bool:
    if _valid_id(igsid):
        return opted_out(c, igsid)
    row = c.execute(
        "SELECT c.deleted_at, o.optin FROM contacts c "
        "LEFT JOIN contact_optins o ON o.contact_id = c.igsid WHERE c.igsid = ?",
        (igsid,),
    ).fetchone()
    if row is None or row["deleted_at"] is not None:
        return True
    return row["optin"] == "out"


_MESSAGE_JOB_STATUS = {
    "pending": "queued",
    "sending": "queued",
    "done": "delivered",
    "failed": "failed",
    "unconfirmed": "unconfirmed",
    "cancelled": "cancelled",
    "expired": "expired",
}


_MESSAGE_EVENTS = {
    "delivered": analytics.MESSAGE_DELIVERED,
    "expired": analytics.MESSAGE_EXPIRED,
    "failed": analytics.MESSAGE_FAILED,
    "unconfirmed": analytics.MESSAGE_UNCONFIRMED,
}


def sync_linked_message(c, job_id: int, job_status: str) -> None:
    """Keep the inbox outbound message linked by ``messages.job_id`` in step with its job.

    Caller owns the transaction. A no-op for jobs without a linked inbox message
    (legacy flows and non-message product jobs).
    """
    from .flow_messages import complete
    from .sequence_delivery import settle_job

    complete(c, job_id, job_status)
    settle_job(c, job_id)
    status = _MESSAGE_JOB_STATUS.get(job_status)
    if status is None:
        return
    changed = c.execute(
        "UPDATE messages SET status=? WHERE job_id=? AND status<>?",
        (status, job_id, status),
    )
    event_type = _MESSAGE_EVENTS.get(status)
    if event_type is not None:
        job = c.execute(
            "SELECT j.contact_id, j.updated_at, r.flow_id, "
            "j.kind='send_comment' AND json_valid(j.params) "
            "AND json_extract(j.params, '$.fallback') IS NOT NULL AS public_reply, "
            "CASE WHEN json_valid(j.params) THEN json_extract(j.params, '$.image') END AS image, "
            "CASE WHEN r.id IS NOT NULL AND json_valid(j.params) "
            "THEN json_extract(j.params, '$.node_id') END AS node_id "
            "FROM jobs j LEFT JOIN flow_runs r ON r.id=j.run_id WHERE j.id=?", (job_id,),
        ).fetchone()
        if not changed.rowcount and not job["public_reply"]:
            return                 # the reply under a comment is not in the conversation, but it is still counted
        if job["image"] and status == "delivered":
            return                 # part of one message: its text counts the delivery, only a lost image counts here
        analytics.record(c, event_type, at=job["updated_at"], contact_id=job["contact_id"],
                         flow_id=job["flow_id"], node_id=job["node_id"],
                         event_key=f"job:{job_id}:{status}")


def _is_sequence_send(job) -> bool:
    return (job["flow_id"] is None and job["run_id"] is None
            and job["kind"] == "send_dm" and job["dedupe_key"].startswith("sequence:"))


def _is_contact_send(job) -> bool:
    return job["kind"] == "send_dm" and (job["dedupe_key"] or "").startswith("contact_send:")


def job_suppressed(c, job) -> str | None:
    """Why a queued job must not run: cancelled legacy flow or suppressed contact, else None.

    Legacy jobs carry `flow_id` (contact via flows.igsid); product jobs carry `contact_id`.
    """
    keys = job.keys()
    flow_id = job["flow_id"] if "flow_id" in keys else None
    if (
        "status" in keys
        and job["status"] == "sending"
        and "result" in keys
        and job["result"] == "contact opted out"
    ):
        return "contact opted out"
    contact_ids: list[str] = []
    contact_id = job["contact_id"] if "contact_id" in keys else None
    if contact_id:
        contact_ids.append(contact_id)
    if flow_id is not None:
        frow = c.execute("SELECT igsid, state FROM flows WHERE id=?", (flow_id,)).fetchone()
        if frow is None or frow["state"] == "cancelled":
            return "flow cancelled"
        if frow["igsid"] not in contact_ids:
            contact_ids.append(frow["igsid"])
    for cid in contact_ids:
        if _contact_opted_out(c, cid):
            return "contact opted out"
    if {"kind", "dedupe_key", "params"}.issubset(keys) and broadcast_delivery.is_broadcast_send(job):
        if broadcast_delivery.is_cancelled(c, job):
            return "broadcast cancelled"
    if {"flow_id", "run_id", "kind", "dedupe_key"}.issubset(keys) and _is_sequence_send(job):
        from .sequence_delivery import SequenceError, check_send

        try:
            params = json.loads(job["params"])
            if not isinstance(params, dict):
                return "invalid sequence params"
            check_send(c, job, params)
        except (SequenceError, TypeError, ValueError):
            return "sequence send no longer eligible"
    return None


def pause(c, key: str, until: float) -> None:
    row = c.execute("SELECT value FROM account_state WHERE key=?", (key,)).fetchone()
    if until > (float(row["value"]) if row else 0.0):
        Store.set_state(c, key, until)


def _next_after(data: object) -> str | None:
    """The `after` cursor of a Graph paging block, or None when pagination is absent or malformed."""
    if not isinstance(data, dict):
        return None
    paging = data.get("paging")
    if not isinstance(paging, dict):
        return None
    nxt = paging.get("next")
    if not isinstance(nxt, str) or not nxt.strip():
        return None
    cursors = paging.get("cursors")
    if not isinstance(cursors, dict):
        return None
    after = cursors.get("after")
    if not isinstance(after, str) or not _CURSOR.fullmatch(after):
        return None
    return after


def _ts(value: object, default: float) -> float:
    """Graph timestamps look like 2026-12-17T21:10:00+0000."""
    if not isinstance(value, str):
        return default
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return default
