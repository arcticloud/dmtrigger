"""The code-word state machine.

comment/DM keyword -> greet (one message, button, no link, no delay)
  -> [comment source] public reply under the comment, after the greet attempt (it carries the DM fallback)
  -> button press (postback) -> pause 5/10/15 s -> follow check (re-checks)
       -> follower: material with link buttons
       -> not yet / unknown: "not seeing a follow" with a reusable "check again" button
     without the gate (limits.follow_gate off) the material goes to everyone who pressed; with limits.soft_ask a person
     who does not follow yet first gets `not_subscribed` once, and the material after a press on any of its buttons

Flow states: new, greeted, greet_unconfirmed, refused, failed, expired, pressed, checking, not_subscribed,
delivered, unconfirmed, stale (a press-chain ran out of the 24 h window or its message was refused; a new press
restarts it).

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
import unicodedata
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Callable

from . import events as ev
from . import (ai_answers, alerts, analytics, booking, broadcast_delivery, event_hooks, links, mailings,
               messaging_profile, moderation, next_media, payments, ramp)
from .channels.refs import PAYLOAD_KEEP
from .config import Account
from .contacts import (ContactError, _cancel_contact_work, _valid_id, ensure_contact, erased_since, is_start, is_stop, opted_out,
                       remember_stop, restart_bot, set_consent, stop_bot)
from .delivery import CAMPAIGN_KEYS, CAMPAIGN_PRIORITY
from .entrypoints import ITEM_PREFIX, REF_MAX, REF_MAX_KEY
from .erasure import forget_message, forget_older, forget_strangers
from .flow_messages import SIGNATURE_KEY
from .flow_spec import TEXT_BUTTONS_CHARS
from .inbox import _check_reply_text, clean_inbound, is_paused, mark_taken, record_inbound
from .matching import find, find_home, normalize
from .meta import POLICY_BLOCK, RATE_CODES, USAGE_KEY, Graph, Result, usage_percent
from .store import Store
from .texts import WordSpec, press_delay_s, render_greeting, spec_from_json
from .window import DM_WINDOW, STATE_KEY as WINDOW_KEY

log = logging.getLogger("dmtrigger.flow")

DAY = 86400.0
PRIVATE_REPLY_WINDOW = 7 * DAY - 3600       # Meta: 7 days after the comment; keep an hour of margin
LIVE_REPLY_WINDOW = 600                     # Meta: only while the broadcast runs, and nothing tells us it ended
RECHECK_AFTER_GREETING = [20]               # after the first check, if not following yet
RECHECK_AFTER_RECHECK = [20, 20]            # "check again": +20 s, +40 s (Meta updates the follow late)
MAX_RETRIES = 5
INBOX_KEEP = 7 * DAY
SEEN_KEEP = 9 * DAY
ABANDONED_AFTER = 30 * DAY         # a run that waits for a button nobody pressed
HOME_RECHECK_S = 6 * 3600                   # a caption without a code word is re-read at most every 6 h
CAPTION_BACKOFF_S = 60                      # after a failed caption read, so comments do not wait on Meta one by one
NEXT_MEDIA_LIMIT = 100                      # posts read at once to find the next one: Meta's largest page
NEXT_MEDIA_PAGES = 10
POSTS_EVERY_S = 60
LONG_LIST_EVERY_S = 15 * 60                 # ten pages at once are too much for every minute
POST_RECHECK_S = 120                        # a post whose age Meta did not tell, or a new one missing in the list
HOLD_EVERY_S = 60
HOLD_MAX_S = 30 * 60                        # then other flows may answer the comment
HOLD_MAX_ROWS = 2000
HOLD_TRIES = 5                              # when answering fails on our side: again after 1, 2, 4 and 8 minutes
POLICY_PAUSE_S = 3600                       # after Meta has blocked the account or taken a permission away
CLOCK_SKEW_S = 5                            # less between our clock and Meta's is not worth correcting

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
DM_KINDS = ("send_dm", "material", "not_subscribed", "greet_dm")       # messages into an open conversation
MESSAGE_KINDS = PRIVATE_KINDS + DM_KINDS                               # every job that sends a private message
PRESSABLE = ("new", "greeted", "greet_unconfirmed", "stale")
# a DM keyword is not a new start while one of these is in progress or just happened
DM_BUSY = ("new", "greeted", "pressed", "checking", "not_subscribed", "delivered")


@dataclass
class Word:
    id: int
    spec: WordSpec


def _is_recheck(kind: str, newest: int) -> bool:
    return kind[:1] == "r" and kind[1:].isdecimal() and kind[1:].isascii() and int(kind[1:]) <= newest


# Which code word answers. `query(sql, args)` returns the rows: the review of a draft asks the same questions.
def live_aliases(query: Callable[..., list]) -> dict[str, int]:
    rows = query("SELECT a.alias, a.word_id FROM aliases a JOIN words w ON w.id=a.word_id WHERE w.active=1")
    return {r["alias"]: r["word_id"] for r in rows}


def media_ok(query: Callable[..., list], word_id: int, media_id: str | None) -> bool:
    """Whether the word answers under this post."""
    rows = query("SELECT media_id FROM word_media WHERE word_id=?", (word_id,))
    return not rows or any(r["media_id"] == media_id for r in rows)


def known_home(query: Callable[..., list], media_id: str | None) -> tuple[bool, int | None, float | None]:
    """The home word of a post as far as the database alone knows it: (settled, word, when the caption was read
    and named none). Not settled: only the caption can tell."""
    bound = query("SELECT wm.word_id FROM word_media wm JOIN words w ON w.id=wm.word_id "
                  "WHERE wm.media_id=? AND w.active=1", (media_id,))
    if len(bound) == 1:
        return True, bound[0]["word_id"], None
    rows = query("SELECT word_id, checked_at FROM media_home WHERE media_id=?", (media_id,))
    if rows and rows[0]["word_id"] is not None:
        active = query("SELECT 1 FROM words WHERE id=? AND active=1", (rows[0]["word_id"],))
        return True, rows[0]["word_id"] if active else None, None
    return False, None, rows[0]["checked_at"] if rows else None


def home_hit(text: str, aliases: dict[str, int], home: int) -> tuple[int, str] | None:
    """The generous matching under the post of `home`."""
    return find_home(text, {a: w for a, w in aliases.items() if w == home})


class Engine:
    def __init__(self, account: Account, store: Store, graph: Graph, *, rng: random.Random | None = None,
                 clock=time.time):
        self.acc = account
        self.lim = account.limits
        self.db = store
        self.graph = graph
        self.rng = rng or random.SystemRandom()
        self.clock = clock
        self._new_press = False                         # the webhook in hand brought a press nobody has handled yet
        self._skew: float | None = None                 # seconds our clock is ahead of Meta's; None: not known yet
        self._forget_posts()
        self.dm_window = getattr(graph, "dm_window", DM_WINDOW)
        if hasattr(graph, "bind"):
            graph.bind(store)
            graph.note = self.note_limits
        if store.get_state(WINDOW_KEY, DM_WINDOW) != self.dm_window:
            with store.tx() as c:
                store.set_state(c, WINDOW_KEY, self.dm_window)
        if bool(store.get_state(SIGNATURE_KEY)) != account.signature:
            with store.tx() as c:
                store.set_state(c, SIGNATURE_KEY, account.signature)
        mailings_off = not getattr(graph, "allows_mailings", True)
        if bool(store.get_state(mailings.STATE_KEY)) != mailings_off:
            with store.tx() as c:
                store.set_state(c, mailings.STATE_KEY, mailings_off)
        if bool(store.get_state(ai_answers.READY_KEY)) != (account.ai is not None):
            with store.tx() as c:
                store.set_state(c, ai_answers.READY_KEY, account.ai is not None)
        if account.ai and store.get_state(ai_answers.PERSON_KEY) != account.ai.per_person_limit:
            with store.tx() as c:
                store.set_state(c, ai_answers.PERSON_KEY, account.ai.per_person_limit)
        need_consent = bool(getattr(graph, "mailings_need_consent", False))
        if bool(store.get_state(mailings.CONSENT_KEY)) != need_consent:
            with store.tx() as c:
                store.set_state(c, mailings.CONSENT_KEY, need_consent)
        ref_max = getattr(graph, "ref_max", REF_MAX)
        if store.get_state(REF_MAX_KEY, REF_MAX) != ref_max:
            with store.tx() as c:
                store.set_state(c, REF_MAX_KEY, ref_max)
        choices = getattr(graph, "choices_max", booking.CHOICES)
        if store.get_state(booking.CHOICES_KEY, booking.CHOICES) != choices:
            with store.tx() as c:
                store.set_state(c, booking.CHOICES_KEY, choices)
        tracking = links.setting(account.public_url, getattr(graph, "link_room", None)) if account.track_links else None
        if store.get_state(links.STATE_KEY) != tracking:
            with store.tx() as c:
                store.set_state(c, links.STATE_KEY, tracking)
        if bool(store.get_state(payments.DRY_KEY)) != account.dry_run:
            with store.tx() as c:
                store.set_state(c, payments.DRY_KEY, account.dry_run)
        card_links = getattr(graph, "card_links", None)
        if store.get_state(links.CARD_LINKS_KEY) != (card_links and list(card_links)):
            with store.tx() as c:
                store.set_state(c, links.CARD_LINKS_KEY, card_links)

    def use_account(self, ig_user_id: str, username: str) -> None:
        """The connected account changed while running (see connection.py)."""
        if ig_user_id != self.acc.ig_user_id:
            self._forget_posts()
        self.acc = replace(self.acc, ig_user_id=ig_user_id, username=username)

    def _forget_posts(self) -> None:
        """What is known about the posts of the connected account."""
        self._caption_retry_at = 0.0
        self._posts_next_at = 0.0
        self._newest_posts: tuple = (None, None)        # the account and the first page of the last read
        self._posts_known = False                       # the last read of the posts was answered
        self._post_ask_at: dict[str, float] = {}        # a single post is not asked about before
        self._old_posts: set[str] = set()               # none of them is a next post any more

    # ------------------------------------------------------------------ inbox
    def ingest(self, raw: bytes) -> bool:
        """Persist a verified webhook body. Returns False for an exact duplicate delivery."""
        with self.db.tx() as c:
            return self.keep(c, raw)

    def keep(self, c, raw: bytes) -> bool:
        """The same inside the caller's transaction."""
        Store.set_state(c, "webhook_last_event_at", self.clock())
        if not getattr(self.graph, "token_fp", "-"):
            return False                        # no account connected: nothing to answer, keep no personal data
        cur = c.execute("INSERT OR IGNORE INTO inbox (received_at, digest, body) VALUES (?, ?, ?)",
                        (self.clock(), hashlib.sha256(raw).hexdigest(), raw))
        return cur.rowcount == 1

    def process_inbox(self, limit: int = 100) -> int:
        own_id = self.acc.ig_user_id
        if not own_id:
            return 0                            # the account id is still being looked up: keep the events queued
        account = next_media.connection(self.db, self.graph)
        rows = self.db.q("SELECT id, digest, body, received_at FROM inbox WHERE processed_at IS NULL "
                         "ORDER BY id LIMIT ?", (limit,))
        for row in rows:
            if self._moved(account):
                break                           # these may be events of the new account: the next pass reads them anew
            # An erasure of the account empties the table, and new events get the old numbers.
            same = "SELECT 1 FROM inbox WHERE id=? AND digest=?", (row["id"], row["digest"])
            if not self.db.q1(*same):
                break
            errors = []
            try:
                envelope = json.loads(bytes(row["body"]).decode("utf-8"))
                events = self.graph.parse(envelope, own_id)
                stories = {
                    (event["contact_id"], event["id"].partition(":")[2]): event
                    for event in self.graph.parse_product(envelope, own_id)
                    if event["type"] in ("story_reply", "story_mention")
                }
            except Exception as exc:          # malformed but signed: quarantine, never block the queue
                envelope, events, stories, errors = None, [], {}, [type(exc).__name__]
            if getattr(self.graph, "name", "instagram") != "instagram":
                # a channel that does not say when: not "now", or a person erased meanwhile would come back
                events = [e if e.at else replace(e, at=row["received_at"]) for e in events]
            self._new_press = False
            for e in events:                    # one bad event must not drop its neighbours
                try:
                    story = stories.pop((e.igsid, e.mid), None) if isinstance(e, ev.DirectText) else None
                    if story is None:
                        self.handle(e, account)
                    else:
                        self.on_direct(e, story=story, account=account)
                except Exception as exc:
                    errors.append(type(exc).__name__)
                    log.error("inbox %s: %s while handling %s", row["id"], type(exc).__name__, type(e).__name__)
            for (contact_id, mid), story in stories.items():
                try:
                    self.on_direct(ev.DirectText(mid, contact_id, story["text"], story["at"]), story=story,
                                   account=account)
                except Exception as exc:
                    errors.append(type(exc).__name__)
                    log.error("inbox %s: %s while handling a story", row["id"], type(exc).__name__)
            if self._moved(account):
                break
            # one envelope may bring messages too: they are acknowledged also next to a repeated press
            repeated = bool(events) and all(isinstance(e, ev.Postback) for e in events) and not self._new_press
            try:
                if not repeated and not self._quiet():      # nobody waits for a late acknowledgement: it is left out
                    self.graph.received(envelope)
            except Exception as exc:
                log.error("inbox %s: %s while acknowledging", row["id"], type(exc).__name__)
            with self.db.tx() as c:
                if self._moved(account) or not c.execute(*same).fetchone():
                    break
                forget_strangers(c, row["id"], [(e.igsid, e.at) for e in events])
                if not events and not stories and not errors or any(getattr(e, "media", ()) for e in events):
                    # delivery reports, stickers, the events of another account of the same Meta app and the like:
                    # nothing to answer, so nothing to keep about a person. A body with a file in it carries the
                    # address of the file, which is never kept.
                    c.execute("UPDATE inbox SET body=? WHERE id=?", (b"{}", row["id"]))
                c.execute("UPDATE inbox SET processed_at=?, error=? WHERE id=?",
                          (self.clock(), ",".join(errors) or None, row["id"]))
        return len(rows)

    def housekeeping(self) -> None:
        now = self.clock()
        with self.db.tx() as c:
            c.execute("DELETE FROM inbox WHERE processed_at IS NOT NULL AND received_at<?", (now - INBOX_KEEP,))
            c.execute("DELETE FROM seen_events WHERE at<?", (now - SEEN_KEEP,))
            # Nobody pressed the button and no timeout is ahead: the run ends, so that the retention cleans its texts.
            # updated_at stays the last thing that happened, because the retention counts from there.
            abandoned = c.execute(
                "SELECT id FROM flow_runs r WHERE state='waiting' AND updated_at<? AND NOT EXISTS "
                "(SELECT 1 FROM jobs WHERE run_id=r.id AND status IN ('pending','sending'))",
                (now - ABANDONED_AFTER,)).fetchall()
            c.executemany("DELETE FROM run_buttons WHERE run_id=?", [(row["id"],) for row in abandoned])
            c.executemany("UPDATE flow_runs SET state='cancelled', error='abandoned', next_due_at=NULL WHERE id=?",
                          [(row["id"],) for row in abandoned])
            c.execute("DELETE FROM channel_payloads WHERE at<? AND NOT EXISTS (SELECT 1 FROM flow_runs r "
                      "WHERE r.state IN ('waiting','paused') AND payload GLOB 'dmtrigger2:' || r.id || ':*')",
                      (now - PAYLOAD_KEEP,))
            c.execute("DELETE FROM tracked_links WHERE created_at<?", (now - links.KEEP,))
            c.execute("DELETE FROM payments WHERE status='waiting' AND created_at<?", (now - payments.KEEP,))
            # by now nothing from before the erasure can arrive again; only a STOP is kept for good
            c.execute("DELETE FROM erased_contacts WHERE opted_out=0 AND erased_at<?", (now - SEEN_KEEP,))
            event_hooks.clean(c, now=now)
            c.execute("DELETE FROM hidden_comments WHERE text='' AND created_at<?", (now - SEEN_KEEP,))
            # polling cannot find these comments any more
            c.execute("DELETE FROM held_comments WHERE state IS NOT NULL AND created_at<?",
                      (now - self.lim.reconcile_lookback_s - DAY,))
            c.execute("DELETE FROM web_sessions WHERE last_at IS NULL AND created_at<?", (now - DAY,))
            booking.settle(c, now=now)
        if self.acc.retention_days:
            forget_older(self.db, now - self.acc.retention_days * 86400)

    def handle(self, e: ev.Event, account: tuple | None = None) -> None:
        if isinstance(e, (ev.Comment, ev.DirectText)):
            e = replace(e, text=clean_inbound(e.text))
        if isinstance(e, ev.Comment):
            self.on_comment(e, account=account)
        elif isinstance(e, ev.DirectText):
            self.on_direct(e, account=account)
        elif isinstance(e, ev.Postback):
            self.on_postback(e, account=account)
        elif isinstance(e, ev.ReferralOpen):
            self.on_referral(e, account=account)
        elif isinstance(e, ev.Permission):
            self.on_permission(e, account=account)
        elif isinstance(e, ev.Unsent):
            with self.db.tx() as c:
                if not self._moved(account):
                    self._first_seen(c, "mid:" + e.mid)        # the message itself may still be on its way
                    forget_message(c, e.igsid, e.mid)
            self.db.q("PRAGMA wal_checkpoint(TRUNCATE)")       # the log still has the old rows with the text
        elif isinstance(e, ev.BotStopped):
            now = self.clock()
            with self.db.tx() as c:
                if not self._moved(account):
                    stop_bot(c, e.igsid, at=min(e.at or now, now), now=now)

    # ------------------------------------------------------------------ words
    def aliases(self) -> dict[str, int]:
        return live_aliases(self.db.q)

    def word(self, word_id: int) -> Word:
        row = self.db.q1("SELECT id, spec FROM words WHERE id=?", (word_id,))
        if row is None:
            raise LookupError(word_id)
        return Word(row["id"], spec_from_json(json.loads(row["spec"])))

    def _media_ok(self, word_id: int, media_id: str) -> bool:
        return media_ok(self.db.q, word_id, media_id)

    def _home_word(self, media_id: str, account: tuple | None = None) -> int | None:
        """The word this reel advertises in its caption; the generous matching applies only under it.
        A media-bound word answers without an API call, the caption lookup is cached per media."""
        settled, known, checked_at = known_home(self.db.q, media_id)
        if settled:
            return known
        now = self.clock()
        if checked_at is not None and now - checked_at < HOME_RECHECK_S:
            return None
        if now < self._caption_retry_at or self._quiet():
            return None                    # reconcile brings the comment back once Meta answers again
        res = self.graph.caption(media_id)
        usable = self.note_limits(res)
        if self._moved(account):
            return None
        if not usable:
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
            if self._moved(account):
                return None
            c.execute("INSERT INTO media_home (media_id, word_id, checked_at) VALUES (?, ?, ?) "
                      "ON CONFLICT(media_id) DO UPDATE SET word_id=excluded.word_id, checked_at=excluded.checked_at",
                      (media_id, word_id, now))
        return word_id

    def _quiet(self) -> bool:
        """Meta asked for a pause or refused the token."""
        return (bool(self.db.get_state("token_blocked"))
                or float(self.db.get_state("pause_all_until", 0) or 0) > self.clock())

    def _look_for_next_post(self, media_id: str) -> None:
        """A comment under a post we do not know may be under the one a trigger waits for. One read a minute serves
        all such posts, because each of them asks for the same list."""
        if media_id not in self._old_posts and self.clock() >= self._posts_next_at and not self._quiet():
            self._bind_next_posts()

    def _bind_next_posts(self, first: Result | None = None, account: tuple | None = None) -> None:
        """Bind the triggers that wait for the next post.

        ``first``: the newest posts when they have just been read, with the ``account`` they were asked for."""
        started = self.clock()
        rows = next_media.waiting(self.db)
        if not rows:
            return
        self._posts_next_at = started + POSTS_EVERY_S
        self._posts_known = False
        account = account or next_media.connection(self.db, self.graph)
        since = min(row["since"] for row in rows)
        posts, after, seen, complete = [], None, set(), True
        for _ in range(NEXT_MEDIA_PAGES):          # back to the publication, or the earliest post would be missed
            more = (after,) if after else ()
            listed, first = first or self._ask(self.graph.recent_media, NEXT_MEDIA_LIMIT, *more), None
            if listed is None or self._moved(account):
                return
            if not posts:
                self._newest_posts = account, listed
            posts += self._posts(listed)
            if _last_page(listed.data) or (posts and not next_media.is_later(posts[-1][1], since)):
                break
            after = _next_after(listed.data)
            if after is None or after in seen:
                log.warning("next post: the list of posts breaks off, still waiting")
                return
            seen.add(after)
        else:
            log.warning("next post: more than %d posts since the publication, still waiting", len(posts))
            self._posts_next_at = started + LONG_LIST_EVERY_S
            complete = False
            rows = [row for row in rows if posts and not next_media.is_later(posts[-1][1], row["since"])]
        if not next_media.bind(self.db, rows, posts, now=self.clock(), skew=self._skew,
                               valid=lambda: account == next_media.connection(self.db, self.graph)):
            return
        self._posts_known = True
        if len(self._old_posts) > 5000:
            self._old_posts.clear()
        if complete:                       # a flow published during the read may wait for a post of that time
            self._old_posts.update(media_id for media_id, at in posts if not next_media.is_later(at, started))

    def _must_wait(self, e: ev.Comment, at: float) -> bool:
        """Whether a waiting trigger wants this comment and nobody can say yet if its post is the next one."""
        if e.media_id in self._old_posts or not next_media.wanted(self.db, _comment_event(e, at), skew=self._skew):
            return False
        now = self.clock()
        if self._posts_known and now >= self._post_ask_at.get(e.media_id, 0) and not self._quiet():
            # not in the list: older than it, an advertisement, or too new for it
            if len(self._post_ask_at) > 5000:
                self._post_ask_at.clear()
            self._post_ask_at[e.media_id] = now + POST_RECHECK_S
            r = self._ask(self.graph.post_time, e.media_id)
            published = _ts(r.data.get("timestamp"), 0) if r else 0
            rows = next_media.waiting(self.db)
            if published and not any(next_media.is_later(published + self._skew, row["since"]) for row in rows):
                self._old_posts.add(e.media_id)
                return False
        return True

    def _hold(self, e: ev.Comment, at: float, account: tuple) -> bool:
        """Put the comment aside. False: it is answered already, may not be answered, has waited before, or there are
        too many."""
        now = self.clock()
        with self.db.tx() as c:
            if (self._moved(account) or erased_since(c, e.igsid, at)
                    or c.execute("SELECT 1 FROM flow_runs WHERE contact_id=? AND source_event_id=? UNION ALL "
                                 "SELECT 1 FROM comment_claims WHERE comment_id=? UNION ALL "
                                 "SELECT 1 FROM held_comments WHERE comment_id=? AND state IS NOT NULL",
                                 (e.igsid, "comment:" + e.comment_id, e.comment_id, e.comment_id)).fetchone()):
                return False
            if c.execute("SELECT COUNT(*) FROM held_comments WHERE state IS NULL AND comment_id<>?",
                         (e.comment_id,)).fetchone()[0] >= HOLD_MAX_ROWS:
                return False
            c.execute("INSERT OR IGNORE INTO held_comments (comment_id, contact_id, event, next_at, created_at) "
                      "VALUES (?, ?, ?, ?, ?)",
                      (e.comment_id, e.igsid, json.dumps(asdict(replace(e, at=at))), now + HOLD_EVERY_S, now))
        return True

    def release_held(self, limit: int = 50) -> int:
        """Answer the comments that were put aside, once their post is settled or they have waited long enough."""
        if not self.acc.ig_user_id:
            return 0
        released = 0
        account = next_media.connection(self.db, self.graph)
        for row in self.db.q("SELECT * FROM held_comments WHERE state IS NULL AND next_at<=? "
                             "ORDER BY created_at LIMIT ?", (self.clock(), limit)):
            comment_id, end, state = row["comment_id"], row["created_at"] + HOLD_MAX_S, "ended"
            try:
                e = ev.Comment(**json.loads(row["event"]))
                self._look_for_next_post(e.media_id)
                if self.clock() < end and self._must_wait(e, e.at):
                    with self.db.tx() as c:
                        c.execute("UPDATE held_comments SET next_at=? WHERE comment_id=?",
                                  (min(self.clock() + HOLD_EVERY_S, end), comment_id))
                    continue
                if not self.db.q1("SELECT 1 FROM held_comments WHERE comment_id=?", (comment_id,)):
                    continue               # erased while Meta was asked
                self.on_comment(e, hold=False, account=account)
            except Exception as exc:
                tries, state = (row["attempts"] or 0) + 1, "failed"
                log.error("held comment: %s, attempt %d of %d", type(exc).__name__, tries, HOLD_TRIES)
                if tries < HOLD_TRIES:
                    with self.db.tx() as c:
                        c.execute("UPDATE held_comments SET attempts=?, next_at=? WHERE comment_id=?",
                                  (tries, self.clock() + HOLD_EVERY_S * 2 ** (tries - 1), comment_id))
                    continue
            with self.db.tx() as c:        # after the answer: a crash in between repeats it, and a repeat is recognised
                # the mark stays without the text, or the comment would wait anew each time polling finds it
                c.execute("UPDATE held_comments SET state=?, event='{}' WHERE comment_id=?", (state, comment_id))
            released += 1
        return released

    def _ask(self, read: Callable[..., Result], *args) -> Result | None:
        """A read whose times are compared with ours: notes how far our clock is ahead of Meta's."""
        before = self.clock()
        r = read(*args)
        after = self.clock()
        self.note_limits(r)
        if r.date:
            skew, unsure = (before + after) / 2 - r.date, (after - before) / 2
            self._skew = skew if abs(skew) > unsure + CLOCK_SKEW_S else 0
        elif r.ok and self._skew is None:
            self._skew = 0                 # Meta answers without its time: there is nothing to wait for
        return r if r.ok and isinstance(r.data, dict) and not r.pause_s else None

    def _posts(self, listed: Result) -> list[tuple[str, float]]:
        """Id and time of each post, with the time moved to our clock, which also dates the publication of a flow."""
        rows = [m for m in listed.data.get("data") or [] if isinstance(m, dict) and isinstance(m.get("id"), str)]
        return [(m["id"], at + self._skew) for m in rows if (at := _ts(m.get("timestamp"), 0))]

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
        # dispatch needs the contact, but somebody whose comment starts nothing is not stored
        c.execute("SAVEPOINT commenter")
        _upsert_contact(c, e.igsid, username=e.username, now=now)
        if e.first_name:
            _learn_names(c, e)
        event = _comment_event(e, commented_at)
        claimed = c.execute("SELECT 1 FROM flow_runs WHERE contact_id=? AND source_event_id=? LIMIT 1",
                            (e.igsid, event["id"])).fetchone()
        started = not claimed and dispatch(c, event, now=now)
        if not claimed and not started:
            c.execute("ROLLBACK TO commenter")
        c.execute("RELEASE commenter")
        if not started:
            return bool(claimed)
        _transcribe(c, e.igsid, event["id"], e.text, kind="comment", media_id=e.media_id, now=now)
        return True

    def _moved(self, account: tuple | None) -> bool:
        """Another account took over since the event was read, so it is not ours. Look inside the transaction."""
        return account is not None and account != next_media.connection(self.db, self.graph)

    def on_comment(self, e: ev.Comment, *, hold: bool = True, account: tuple | None = None) -> None:
        """``account``: whose comment it is (next_media.connection), read before anything was asked of Meta."""
        now = self.clock()
        account = account or next_media.connection(self.db, self.graph)
        if e.live:
            # Only graphs listen to broadcasts, and an answer makes sense only while one is running.
            commented_at = min(e.at or now, now)
            if _valid_id(e.igsid) and now - commented_at < LIVE_REPLY_WINDOW:
                with self.db.tx() as c:
                    if not self._moved(account):
                        self._start_comment_graph(c, e, commented_at, now=now)
            return
        commented_at = min(e.at or now, now)
        self._look_for_next_post(e.media_id)     # whoever answers: the next comment may be for the trigger that waits
        hit = find(e.text, self.aliases())
        if not hit:
            with self.db.tx() as c:
                if self._moved(account):
                    return
                existing = c.execute("SELECT 1 FROM contacts WHERE igsid=?", (e.igsid,)).fetchone()
                if existing is not None and _contact_opted_out(c, e.igsid):
                    self._moderate(c, e, commented_at, now=now)
                    return
            # Under the reel advertising the word, a viewer's typos still match.
            home = self._home_word(e.media_id, account)
            if home:
                hit = home_hit(e.text, self.aliases(), home)
                if hit:
                    log.info("home match media %s word %s", e.media_id, hit[0])
        has_word = bool(hit)                     # also the word of another post: never spam
        if hit and not self._media_ok(hit[0], e.media_id):
            hit = None
        if now - commented_at > PRIVATE_REPLY_WINDOW:
            return
        if not hit:
            if hold and _valid_id(e.igsid) and self._must_wait(e, commented_at) \
                    and self._hold(e, commented_at, account):
                return
            with self.db.tx() as c:
                if self._moved(account):
                    return
                if _valid_id(e.igsid) and self._start_comment_graph(c, e, commented_at, now=now):
                    return
                if not has_word:
                    self._moderate(c, e, commented_at, now=now)
            return
        word_id, _ = hit
        with self.db.tx() as c:
            if self._moved(account) or erased_since(c, e.igsid, commented_at):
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
            if e.first_name:
                _learn_names(c, e)
            fid = self._new_flow(c, word_id, e.igsid, e.username, "comment", e.comment_id, e.media_id, commented_at)
            c.execute("UPDATE comment_claims SET flow_id=? WHERE comment_id=?", (fid, e.comment_id))
            self._job(c, fid, "greet_comment", now, deadline=commented_at + PRIVATE_REPLY_WINDOW)
            _transcribe(c, e.igsid, "comment:" + e.comment_id, e.text, kind="comment", media_id=e.media_id, now=now)
        log.info("comment -> flow %s (word %s)", fid, word_id)

    def _moderate(self, c, e: ev.Comment, commented_at: float, *, now: float) -> None:
        """A comment that got no answer may be spam. In the caller's transaction, together with the queued call."""
        if (not getattr(self.graph, "can_hide_comments", False) or now - commented_at > PRIVATE_REPLY_WINDOW
                or erased_since(c, e.igsid, commented_at)):
            return
        reason = moderation.consider(c, e, at=commented_at, now=now, own=self.acc.username)
        if reason is None or self._undecided(e, commented_at):
            return                         # undecided: polling brings the comment back, or it stays visible
        if c.execute("SELECT 1 FROM contacts WHERE igsid=?", (e.igsid,)).fetchone() is None:
            _upsert_contact(c, e.igsid, username=e.username, now=now)
            _learn_names(c, e)
        moderation.record(c, e, reason, at=commented_at, now=now, own=self.acc.username)
        log.info("comment matches the stop words")

    def _undecided(self, e: ev.Comment, at: float) -> bool:
        """Whether the comment may still get an answer: its post may be the next one of a trigger, or it may be a
        typo of the word in a caption that was not read. Runs in a transaction, so Meta is not asked here."""
        if (e.media_id not in self._old_posts
                and next_media.wanted(self.db, _comment_event(e, at), skew=self._skew)):
            return True
        if not find_home(e.text, self.aliases()):
            return False                   # no caption could make this a code word
        return not self.db.q1(
            "SELECT 1 FROM media_home WHERE media_id=:id AND (word_id IS NOT NULL OR checked_at>:fresh) UNION ALL "
            "SELECT 1 WHERE (SELECT COUNT(*) FROM word_media m JOIN words w ON w.id=m.word_id "
            "WHERE m.media_id=:id AND w.active=1)=1",
            {"id": e.media_id, "fresh": self.clock() - HOME_RECHECK_S})

    def on_direct(self, e: ev.DirectText, *, story: dict | None = None, tap=None,
                  account: tuple | None = None) -> None:
        """The person wrote to us, so the 24 h window is open. A keyword here is the advertised fallback.

        ``tap`` is the open transaction of a tapped starter or menu item that started nothing: its title counts as
        a typed message, except that it does not answer an open question. Neither does an opened bot (``e.opened``):
        the Start button only counts as the word "start", and a link is not even a code word.
        """
        now = self.clock()
        stopped = is_stop(e.text)
        hit = None if stopped or e.opened == "link" else find(e.text, self.aliases())
        action_at = min(e.at or now, now)
        with self.db.tx() if tap is None else nullcontext(tap) as c:
            if self._moved(account):
                return
            if erased_since(c, e.igsid, action_at):
                if stopped:
                    remember_stop(c, e.igsid)
                return
            if not self._first_seen(c, "mid:" + e.mid):
                return
            if tap is None:                    # only a started bot can be written to, also when that event was lost
                restart_bot(c, e.igsid, at=action_at)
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
            back = tap is None and not e.opened and not tombstoned and is_start(e.text)
            if row is not None and not back and _contact_opted_out(c, e.igsid):
                return
            _upsert_contact(c, e.igsid, action_at=action_at, now=now)
            if _contact_opted_out(c, e.igsid):
                if not back:
                    return
                set_consent(c, e.igsid, "in", now=now)     # what STOP cancelled stays cancelled
            _learn_names(c, e)
            if tap is None:
                e = self.graph.accept(c, e)
            event_id = story["id"] if story is not None else "dm:" + e.mid
            if e.text.strip() or e.media:
                try:
                    record_inbound(c, e.igsid, external_id=event_id, text=e.text, media=e.media, now=now)
                except ContactError:
                    # A transcript validation failure must not change legacy keyword matching.
                    log.warning("DM transcript failed validation")
            origin = e.referral.fields() if e.referral else {}
            if e.referral and _valid_id(e.igsid) and action_at + self.dm_window > now:
                from .flow_dispatch import dispatch_referral

                if dispatch_referral(c, {"id": event_id, "contact_id": e.igsid, "at": action_at, "text": e.text},
                                     e.referral, now=now):
                    if e.text.strip() or not e.media:    # a file still waits for a person to look at it
                        _taken_by_run(c, e.igsid, event_id)
                    return
            if not e.text.strip() and story is None:
                return
            if story is None and tap is None and not e.opened and _valid_id(e.igsid):
                from .questions import answer

                if answer(c, e.igsid, e.text, external_id=event_id, at=action_at, now=now):
                    return                     # the DM is the answer to a question and starts nothing else
            if not hit and _valid_id(e.igsid) and action_at + self.dm_window > now:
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
            self._job(c, fid, "greet_dm", now, deadline=action_at + self.dm_window)
        log.info("dm keyword -> flow %s (word %s)", fid, word_id)

    def on_permission(self, e: ev.Permission, *, account: tuple | None = None) -> None:
        """What was planned for a person who forbids messages ends here; the channel refuses whatever comes later.

        Allowing them opens the conversation like a message does, but starts nothing and undoes no STOP.
        """
        now = self.clock()
        at = min(e.at or now, now)
        with self.db.tx() as c:
            if (self._moved(account) or erased_since(c, e.igsid, at)
                    or e.event_id and not self._first_seen(c, "permission:" + e.event_id)
                    or not c.execute("SELECT 1 FROM contacts WHERE igsid=? AND deleted_at IS NULL",
                                     (e.igsid,)).fetchone()):
                return                       # nothing is planned for a stranger, and none becomes a contact here
            self.graph.accept(c, e)
            if e.allowed:
                _upsert_contact(c, e.igsid, action_at=at, now=now)
            else:
                _cancel_contact_work(c, e.igsid, now)

    def on_postback(self, e: ev.Postback, *, account: tuple | None = None) -> None:
        now = self.clock()
        key = "pb:" + (e.mid or f"{e.igsid}:{e.payload}:{e.at}")
        parts = e.payload.split(":")
        press_id = "postback:" + (e.mid or hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest())
        with self.db.tx() as c:
            if self._moved(account) or erased_since(c, e.igsid, min(e.at or now, now)):
                return
            if not e.private and not _sent_to(c, e):
                return
            if not self._first_seen(c, key):
                return
            self._new_press = True
            if e.at and now - e.at > self.dm_window:
                return                       # a press delivered too late: the window it opened is gone
            if e.payload.startswith("dmtrigger2:"):
                if _valid_id(e.igsid):
                    from .flow_runs import postback

                    # a button that leads nowhere any more was pressed all the same: the person is here
                    if postback(c, contact_id=e.igsid, payload=e.payload, now=now) or not _contact_opted_out(c, e.igsid):
                        _upsert_contact(c, e.igsid, action_at=min(e.at or now, now), now=now)
                        _learn_names(c, e)
                        self.graph.accept(c, e)
                    if not _contact_opted_out(c, e.igsid):
                        _transcribe(c, e.igsid, press_id, e.title, kind="press", now=now)
                return
            row = c.execute("SELECT deleted_at FROM contacts WHERE igsid=?", (e.igsid,)).fetchone()
            if row is not None and _contact_opted_out(c, e.igsid):
                return
            _upsert_contact(c, e.igsid, action_at=min(e.at or now, now), now=now)
            if _contact_opted_out(c, e.igsid):
                return
            _learn_names(c, e)
            e = self.graph.accept(c, e)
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
                if self.lim.follow_step != "gate":
                    if self.lim.follow_step == "soft_ask":
                        self._job(c, flow["id"], "check", now, params={"soft": True}, seq=f"s{int(now * 1000)}")
                        return
                    # no follow check: the material goes right away to everyone who pressed
                    self._job(c, flow["id"], "material", now, seq=f"p{int(now * 1000)}")
                    return
                delay = press_delay_s(flow["greeting_idx"])
                self._job(c, flow["id"], "check", now + delay, params={"left": RECHECK_AFTER_GREETING},
                          seq=f"g{flow['checks']}-{int(now * 1000)}")
            elif (flow["state"] == "not_subscribed" and kind == f"r{flow['prompt_gen']}"
                    or flow["state"] == "stale" and _is_recheck(kind, flow["prompt_gen"])):
                # an ended chain left the person with an earlier button, after several refusals with a much earlier one
                # "check again": reusable, but each prompt generation starts at most one chain
                c.execute("UPDATE flows SET prompt_gen=prompt_gen+1 WHERE id=?", (flow["id"],))
                self._set(c, flow["id"], "checking")
                if self.lim.follow_step != "gate":
                    # the soft ask was the only one: whoever pressed any of its buttons gets the material
                    self._job(c, flow["id"], "material", now, seq=f"r{flow['prompt_gen']}")
                    return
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

    def on_referral(self, e: ev.ReferralOpen, *, account: tuple | None = None) -> None:
        """The person opened the existing chat through a link or an ad and has written nothing yet.

        Meta says that an ig.me link opens the 24 h window. For an ad the window opens with the first message after
        the click, so an ad alone can only be answered while an earlier window is still open.
        """
        now = self.clock()
        at = min(e.at or now, now)
        if not _valid_id(e.igsid) or at + self.dm_window <= now:
            return
        from .flow_dispatch import dispatch_referral

        # Meta sends no id with this event
        key = json.dumps([e.igsid, e.at, e.referral.kind, e.referral.ref, e.referral.ad_id])
        event_id = "referral:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        with self.db.tx() as c:
            if self._moved(account) or erased_since(c, e.igsid, at) or not self._first_seen(c, event_id):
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
        if not getattr(self.graph, "has_comments", True):
            return 0
        now = self.clock()
        account = next_media.connection(self.db, self.graph)
        if now >= self._posts_next_at:           # one read a minute, together with _look_for_next_post
            self._posts_next_at = now + POSTS_EVERY_S
            r = self._ask(self.graph.recent_media, self.lim.reconcile_media)
            if r is None or self._moved(account):
                return 0
            self._newest_posts = account, r
            self._bind_next_posts(r, account)
        else:
            read_for, r = self._newest_posts
            if r is None or read_for != account:
                return 0                       # the next pass looks as far back
        found = 0
        for m in (r.data.get("data") or [])[:self.lim.reconcile_media]:
            if not isinstance(m, dict) or not isinstance(m.get("id"), str):
                continue
            if now - _ts(m.get("timestamp"), now) > self.lim.reconcile_post_days * DAY:
                continue
            after = None
            seen: set[str] = set()
            for _ in range(self.lim.reconcile_comment_pages):
                if self._quiet() or self._moved(account):
                    return found               # the previous comments led to a pause
                cr = self.graph.media_comments(m["id"], after, limit=self.lim.reconcile_comment_page_size)
                if not self.note_limits(cr):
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
                    try:
                        self.on_comment(e, account=account)
                    except Exception as exc:   # the next pass tries it again
                        log.error("reconcile: %s while handling a comment", type(exc).__name__)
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
                pause(c, "pause_all_until", self.clock() + max(r.pause_s, (r.retry_after or self.lim.rate_limit_pause_s)
                                                               if r.outcome == "rate_limit" else 0))
        return r.ok and isinstance(r.data, dict) and not r.pause_s

    def note_limits(self, r: Result) -> bool:
        """What an answer outside the job queue says about the whole account: quota pauses and a dead token.
        True when the answer can be used."""
        if r.outcome == "token":
            with self.db.tx() as c:
                self._token_rejected(c, self.clock(), r)
        if r.code == POLICY_BLOCK and self.graph.meta_codes:       # a permission missing here says nothing about messages
            with self.db.tx() as c:
                self._account_blocked(c, self.clock(), r)
        return self._read_ok(r)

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
        return ev.Comment(cid, sender, uname, media_id, text, at, first_name=frm.get("first_name"))

    # ------------------------------------------------------------------ jobs
    def run_job(self, job: sqlite3.Row) -> Result | None:
        """Execute one job already marked 'sending'. Returns the Graph result (None if nothing was sent)."""
        self.graph.send_key = f"{job['id']}:{job['created_at']}"
        self.graph.still_wanted = lambda: self._still_wanted(job["id"])
        self.graph.called = False
        try:
            return self._run_job(job)
        finally:
            self.graph.send_key = ""
            self.graph.still_wanted = lambda: True

    def _still_wanted(self, job_id: int) -> bool:
        """Whether nobody has stopped, erased or cancelled the message while a call for it was on its way."""
        with self.db.tx() as c:
            job = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return job is not None and job["status"] == "sending" and job_suppressed(c, job) is None

    def _run_job(self, job: sqlite3.Row) -> Result | None:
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
                else:                    # a refused answer must not leave a dead button: the next press tries again
                    self._set(c, flow["id"], "unconfirmed" if r.outcome == "unconfirmed" else "stale")
            return self._commit(job, r, after=after)
        if kind == "not_subscribed":
            payload = f"dmtrigger:{flow['id']}:r{flow['prompt_gen']}:{flow['nonce']}"
            titles = self.lim.soft_ask if self.lim.follow_step == "soft_ask" else (word.spec.recheck_button,)
            r = self.graph.dm_buttons(flow["igsid"], word.spec.not_subscribed,
                                      [{"type": "postback", "title": t, "payload": payload} for t in titles])
            # Refused or lost, the person still holds only the previous button: stale accepts both of them.
            return self._commit(job, r, after=lambda c: self._set(c, flow["id"], "not_subscribed" if r.ok else "stale"))
        return self._commit(job, None, "failed", "unknown kind")

    def _run_product_job(self, job: sqlite3.Row) -> Result | None:
        kind = job["kind"]
        if kind == "read_follower":
            return self._read_follower(job)
        if kind == moderation.KIND:
            return self._hide_comment(job)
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
        automated = (job["run_id"] is not None or sequence_send or _is_contact_send(job) or booking.is_reminder(job)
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
        if booking.is_reminder(job):               # into the conversation now, and not days before it is sent
            from .sequence_delivery import _linked_message

            with self.db.tx() as c:
                reason = job_suppressed(c, job)
                if reason is None:
                    _linked_message(c, contact_id=igsid, job_id=job["id"], text=text, now=now)
            if reason is not None:                # cancelled, stopped or erased since the check above
                return self._commit(job, None, "cancelled", reason)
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

    def _hide_comment(self, job: sqlite3.Row) -> Result | None:
        status, note, _ = self._preflight(job)
        if status is not None:
            return self._commit(job, None, status, note)
        params = json.loads(job["params"])
        return self._commit(job, self.graph.hide_comment(params["comment_id"], params.get("hidden", True)))

    def _read_follower(self, job: sqlite3.Row) -> Result | None:
        """The live read behind `contact.is_follower`; any failure is an unknown status, not a failed run."""
        from .actions import complete_follower

        status, note, _ = self._preflight(job)
        if status is not None:
            return self._commit(job, None, status, note)
        following, _, r = self.graph.follows_us(job["contact_id"])
        if r.outcome in ("rate_limit", "blocked") or (r.outcome == "retry" and job["attempts"] < MAX_RETRIES):
            return self._commit(job, r, log_send=False)
        return self._commit(job, r, "done", json.dumps({"following": following}), log_send=False,
                            after=lambda c: complete_follower(c, job, following, now=self.clock()))

    def _product_window_open(self, igsid: str, now: float) -> bool:
        """Current normal messaging window for a product send: closed exactly at its end."""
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
        return math.isfinite(last_action) and last_action != 0.0 and now - last_action < self.dm_window

    def _greet(self, job: sqlite3.Row, flow: sqlite3.Row, word: Word) -> Result:
        greeting = word.spec.greetings[flow["greeting_idx"] % len(word.spec.greetings)]
        contact = self.db.q1("SELECT first_name FROM contacts WHERE igsid=?", (flow["igsid"],))
        text = render_greeting(greeting, flow["username"], contact["first_name"] if contact else None)
        payload = f"dmtrigger:{flow['id']}:g:{flow['nonce']}"
        if job["kind"] in PRIVATE_KINDS:
            r = self.graph.private_reply_button(flow["comment_id"], text, word.spec.greeting_button, payload)
        else:
            r = self.graph.dm_buttons(flow["igsid"], text,
                                      [{"type": "postback", "title": word.spec.greeting_button, "payload": payload}])
        now = self.clock()

        def after(c):
            state = {"ok": "greeted", "unconfirmed": "greet_unconfirmed", "thread_refused": "refused",
                     "not_allowed": "failed", "permanent": "failed", "blocked": "failed", "token": "failed"}.get(r.outcome)
            if state:
                self._set(c, flow["id"], state)
            if job["kind"] == "greet_comment" and r.outcome in ("ok", "unconfirmed", "thread_refused", "not_allowed"):
                self.reply_under_comment(c, flow["id"], now)
        return self._commit(job, r, after=after)

    def reply_under_comment(self, c, flow_id: int, now: float) -> None:
        """It carries the fallback "write the word in DM": what a person needs when the greeting did not arrive."""
        flow = c.execute("SELECT word_id FROM flows WHERE id=? AND state<>'cancelled' AND comment_id IS NOT NULL",
                         (flow_id,)).fetchone()
        if flow is not None and self.word(flow["word_id"]).spec.comment_replies:
            self._job(c, flow_id, "comment_reply", now + self.rng.uniform(2, 8))

    def _check(self, job: sqlite3.Row, flow: sqlite3.Row) -> Result:
        following, username, r = self.graph.follows_us(flow["igsid"])
        params = json.loads(job["params"] or "{}")
        left = list(params.get("left") or [])
        now = self.clock()
        if params.get("soft"):
            # The status only decides whether to ask once before the material; an unknown one means asking.
            def release(c):
                if username:
                    _upsert_contact(c, flow["igsid"], username=username)
                c.execute("UPDATE flows SET checks=checks+1, updated_at=? WHERE id=?", (now, flow["id"]))
                self._job(c, flow["id"], "material" if following is True else "not_subscribed", now,
                          seq=job["dedupe_key"])
            return self._commit(job, r, "done", json.dumps({"following": following}), release, log_send=False)
        if r.outcome in ("rate_limit", "blocked", "token") or (r.outcome == "retry" and job["attempts"] < MAX_RETRIES):
            # re-queued, or ended by a rejected token: then a press after the repair starts the check again
            return self._commit(job, r, after=lambda c: self._set(c, flow["id"], "stale"))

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
            if r.outcome == "blocked" and self._only_this_job(job, r):
                r = replace(r, outcome="permanent")
            if r.outcome == "rate_limit":
                requeue_at = now + self._rate_limit_wait(r)
            elif r.outcome == "blocked":                 # not delivered: kept as long as it may still be sent
                requeue_at = now + POLICY_PAUSE_S
                if job["deadline_at"] and requeue_at >= job["deadline_at"]:
                    requeue_at, status, note = None, "expired", "deadline"
            elif r.outcome == "token" and job["kind"] == moderation.KIND:
                requeue_at = now                         # held by token_blocked until there is a new token
            elif r.outcome == "retry" or (r.outcome == "unconfirmed" and job["kind"] == moderation.KIND):
                if job["attempts"] < MAX_RETRIES:        # hiding twice is the same as hiding once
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
                if r is not None and r.outcome == "blocked":     # behind the others: see _only_this_job
                    c.execute("UPDATE jobs SET priority=MAX(priority, ?) WHERE id=?", (CAMPAIGN_PRIORITY, job["id"]))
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

    def _only_this_job(self, job: sqlite3.Row, r: Result) -> bool:
        """Refused again with the same code although messages of this kind have arrived since: it is not the account.

        Otherwise one such message would stop the whole account every hour until its deadline. For the same reason a
        kept message waits behind the others: they show whether the account can send again.
        """
        return self.db.q1("SELECT 1 FROM sends WHERE ok=1 AND kind=? AND id>"
                          "(SELECT MAX(id) FROM sends WHERE job_id=? AND error_code=?) LIMIT 1",
                          (job["kind"], job["id"], r.code)) is not None

    def _rate_limit_wait(self, r: Result) -> float:
        return r.retry_after or self.lim.rate_limit_pause_s + self.rng.uniform(0, self.lim.rate_limit_jitter_s)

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
        # With an hourly ceiling a refused message stops the messages only: public replies are not refused with them.
        messages_only = bool(self.lim.messages_per_hour) and job["kind"] in MESSAGE_KINDS
        pause_key = "pause_messages_until" if messages_only else "pause_all_until"
        if self.lim.messages_per_hour:
            usage = getattr(self.graph, "usage", "")
            if usage:
                log.info("usage after %s: %s", job["kind"], usage)
                percent = usage_percent(usage)
                if percent is not None:
                    self.db.set_state(c, USAGE_KEY, [now, percent])
        if r.pause_s:
            pause(c, pause_key, now + r.pause_s)
        meta = self.graph.meta_codes
        if r.outcome == "rate_limit" or meta and (r.code in RATE_CODES or r.subcode == 2534040):
            pause(c, pause_key, now + self._rate_limit_wait(r))
            if not 0 < r.retry_after < 60:       # a short exact wait is everyday flow control, not a problem
                alerts.emit(c, "rate_limit", now=now)
            log.warning("rate limited (code %s/%s): %s paused", r.code, r.subcode,
                        "messages" if messages_only else "account")
            if job["kind"] in PRIVATE_KINDS:
                self._slow_down(c, now)
        if r.outcome == "blocked" or meta and r.code == POLICY_BLOCK:
            self._account_blocked(c, now, r)
        if r.outcome == "token" or meta and r.code == 190:
            self._token_rejected(c, now, r)
        if job["kind"] in PRIVATE_KINDS:
            self._refusals(c, now, r, igsid)
        if r.stopped and igsid:              # the event about it was lost; since when we do not know
            stop_bot(c, igsid, at=job["updated_at"], now=now)

    def _account_blocked(self, c, now: float, r: Result) -> None:
        pause(c, "pause_all_until", now + POLICY_PAUSE_S)
        alerts.emit(c, "account_blocked", now=now)
        self._slow_down(c, now)
        log.error("Meta blocks this account (code %s/%s): all sends paused for %d s", r.code, r.subcode, POLICY_PAUSE_S)

    def _token_rejected(self, c, now: float, r: Result) -> None:
        if r.token_fp and r.token_fp != self.graph.token_fp:
            return                         # the answer is about the token that was in use before
        Store.set_state(c, "token_blocked", True)
        Store.set_state(c, "token_fp", getattr(self.graph, "token_fp", ""))
        alerts.emit(c, "meta_token_rejected", now=now)
        log.error("access token rejected (190): all sends stopped until the token is replaced")

    def _refusals(self, c, now: float, r: Result, igsid: str) -> None:
        """3 refusals 2534001 from different people within 10 min, no delivery between = account block."""
        if r.ok:
            Store.set_state(c, "refusals", [])
            sent = c.execute(f"SELECT COUNT(*) n FROM sends WHERE kind IN ({','.join('?' * len(PRIVATE_KINDS))}) "
                             "AND at>?", (*PRIVATE_KINDS, now - 3600)).fetchone()["n"]
            climbed = ramp.delivered(c, self.lim, now, sent)
            if climbed:
                log.info("an hour near the cap without a refusal: up to %d private replies per hour", climbed)
            return
        if r.outcome != "thread_refused":
            return
        row = c.execute("SELECT value FROM account_state WHERE key='refusals'").fetchone()
        hist = [x for x in (json.loads(row["value"]) if row else []) if now - x[0] < self.lim.block_window_s]
        hist.append([now, igsid])
        if len({x[1] for x in hist}) >= self.lim.block_burst:
            pause(c, "pause_private_until", now + self.lim.block_pause_s)
            alerts.emit(c, "private_replies_blocked", now=now)
            self._slow_down(c, now)
            hist = []
            log.warning("Instagram refuses new conversations: private replies paused %d s", self.lim.block_pause_s)
        Store.set_state(c, "refusals", hist)

    def _slow_down(self, c, now: float) -> None:
        cap = ramp.refused(c, self.lim, now)
        if cap:
            log.warning("back to %d private replies per hour for a day", cap)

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
            if probe["kind"] == moderation.KIND:
                reason = moderation.unwanted(c, probe, self._undecided)
                return ("cancelled", reason, flow) if reason else (None, None, flow)
            if ((probe["run_id"] is not None or _is_sequence_send(probe) or _is_contact_send(probe)
                    or booking.is_reminder(probe)) and is_paused(c, probe["contact_id"], now=self.clock())):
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
        return bool(row and row["last_user_action_at"] and self.clock() - row["last_user_action_at"] < self.dm_window)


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


def _learn_names(c, e: ev.Comment | ev.DirectText | ev.Postback) -> None:
    """Names a channel sends with its messages. The username follows the channel, a first name we have stays."""
    username, first_name = _clean_name(e.username, 100), _clean_name(e.first_name, 120)
    if username or first_name:
        c.execute("UPDATE contacts SET username=COALESCE(?, username), first_name=COALESCE(first_name, ?) "
                  "WHERE igsid=? AND deleted_at IS NULL", (username, first_name, e.igsid))


def _clean_name(value: str | None, cap: int) -> str | None:
    """Strangers choose these: no control or formatting characters, and not longer than the field."""
    if not value:
        return None
    return "".join(ch for ch in value if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Zl", "Zp"))[:cap].strip() or None


def _transcribe(c, igsid: str, external_id: str, text: str, *, kind: str, now: float,
                media_id: str | None = None) -> None:
    """Show a comment or a press in the conversation; what the transcript refuses never stops the flow."""
    try:
        record_inbound(c, igsid, external_id=external_id, text=text, kind=kind, media_id=media_id, now=now)
    except ContactError:
        log.warning("%s transcript failed validation", kind)


def _sent_to(c, e: ev.Postback) -> bool:
    """Whether we sent the pressed button to exactly this person."""
    from .flow_runs import button_owner

    parts = e.payload.split(":")
    if parts[0] == "dmtrigger" and len(parts) == 4 and parts[1].isdecimal() and len(parts[1]) < 19:
        flow = c.execute("SELECT igsid, nonce FROM flows WHERE id=?", (int(parts[1]),)).fetchone()
        return (flow is not None and flow["igsid"] == e.igsid
                and pysecrets.compare_digest(flow["nonce"].encode(), parts[3].encode("utf-8", "replace")))
    return button_owner(c, e.payload) == e.igsid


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
    moderation.settle_job(c, job_id, job_status)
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
    """Why a queued job must not run: cancelled legacy flow, suppressed contact or a forbidden mailing, else None.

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
    if "kind" in keys and job["kind"] == moderation.KIND:
        return None                              # not a message: a STOP does not keep spam under a post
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
    if ("dedupe_key" in keys and (job["dedupe_key"] or "").startswith(CAMPAIGN_KEYS)
            and not mailings.allowed(c)):
        return mailings.CODE
    if {"kind", "dedupe_key", "params"}.issubset(keys) and broadcast_delivery.is_broadcast_send(job):
        if broadcast_delivery.is_cancelled(c, job):
            return "broadcast cancelled"
    if {"kind", "dedupe_key"}.issubset(keys) and booking.is_reminder(job) and booking.reminder_off(c, job):
        return "booking cancelled"
    if "params" in keys and booking.changed(c, job):
        return "booking changed"
    if {"kind", "run_id", "contact_id", "params"}.issubset(keys) and ai_answers.stale(c, job):
        return ai_answers.DROPPED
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


def _last_page(data: dict) -> bool:
    """Whether a list says itself that it ends here. A missing cursor alone may also be a broken answer."""
    paging = data.get("paging")
    return isinstance(data.get("data"), list) and (
        paging is None or isinstance(paging, dict) and "next" not in paging)


def _comment_event(e: ev.Comment, at: float) -> dict:
    return {"id": "comment:" + e.comment_id, "type": "live_comment" if e.live else "comment", "at": at,
            "contact_id": e.igsid, "comment_id": e.comment_id, "media_id": e.media_id, "text": e.text}


def _ts(value: object, default: float) -> float:
    """Graph timestamps look like 2026-12-17T21:10:00+0000."""
    if not isinstance(value, str):
        return default
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return default
