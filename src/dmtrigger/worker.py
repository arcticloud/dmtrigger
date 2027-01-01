"""Single dispatcher thread: inbox -> engine, then due jobs one by one with pacing and account pauses.

Mark-before-send: a job is 'sending' before the Graph call. A crash in between leaves it 'sending'; the next start
turns a send into 'unconfirmed' (never resent: a missed message beats a duplicate) and puts a read (follow check)
back in the queue.
"""
from __future__ import annotations

import json
import logging
import queue
import sqlite3
import threading
import time
from typing import Any, Callable

from . import ai_answers, alerts, analytics
from . import booking, broadcast_delivery, mailings, messaging_profile, moderation, ramp
from .ai_client import Reply
from .broadcasts import BroadcastError
from .contacts import ContactError, _valid_id
from .delivery import CAMPAIGN_PRIORITY, FOLLOW_UP_PRIORITY
from .meta import USAGE_KEY
from .flow import (DM_KINDS, MESSAGE_KINDS, PRIO, PRIVATE_KINDS, Engine, _is_contact_send, _is_sequence_send,
                   job_suppressed, sync_linked_message)
from .flow_runs import UnsupportedNodeError, advance
from .inbox import is_paused, resume_elapsed
from .outbound_http import HTTPSClient, OutboundError
from .runtime import RuntimeValidationError
from .sequence_delivery import SequenceError, close_stuck, process_step, settle_job

log = logging.getLogger("dmtrigger.worker")
READS = ("check", "read_follower")
# Hiding a hidden comment changes nothing, so after a crash or a lost answer it is simply done again.
REPEATABLE = (*READS, moderation.KIND)
# what a crash during the send means for a code word: the same as an unconfirmed answer of Meta
LOST_STATES = {"material": "unconfirmed", "not_subscribed": "stale", "greet_comment": "greet_unconfirmed",
               "greet_catchup": "greet_unconfirmed", "greet_dm": "greet_unconfirmed"}
LOCAL_JOBS = frozenset({"run_step", "sequence_step", "broadcast_fanout"})
# With messages_per_hour the newest of these goes first: its author is still there to press the button.
NEWEST_FIRST = ("greet_comment", "send_private")
CAMPAIGN_SQL = "(j.dedupe_key GLOB 'broadcast:*' OR j.dedupe_key GLOB 'sequence:*')"
SUPPORTED_KINDS = PRIO.keys() | LOCAL_JOBS | {"action_http", "read_follower", ai_answers.KIND, moderation.KIND}
# Percent of Meta's own quota, see Worker._usage. A message costs two or three, and Meta refuses at about a hundred.
USAGE_RESERVE = 70                    # from here on only people who have pressed a button or written get messages
USAGE_STOP = 85                       # from here on nobody does
USAGE_FRESH_S = 300
HOUSEKEEPING_EVERY = 6 * 3600
CATCHUP_EVERY = 60
CONNECTION_EVERY = 60
RESUME_BATCH = 100


def _contact_paused(c, igsid: str, now: float) -> bool:
    if _valid_id(igsid):
        return is_paused(c, igsid, now=now)
    row = c.execute(
        "SELECT automation_paused_until, automation_paused_forever FROM threads WHERE contact_id=?",
        (igsid,),
    ).fetchone()
    if row is None:
        return False
    if bool(row["automation_paused_forever"]):
        return True
    until = row["automation_paused_until"]
    return until is not None and now < float(until)


def _job_paused(c, job, now: float) -> bool:
    flow_id = job["flow_id"]
    if flow_id is None:
        if (job["run_id"] is not None or job["kind"] in LOCAL_JOBS or _is_sequence_send(job) or _is_contact_send(job)
                or booking.is_reminder(job) or broadcast_delivery.is_broadcast_send(job)):
            return bool(job["contact_id"]) and _contact_paused(c, job["contact_id"], now)
        return False
    row = c.execute("SELECT igsid FROM flows WHERE id=?", (flow_id,)).fetchone()
    return row is not None and _contact_paused(c, row["igsid"], now)


def _deadline_expired(job, now: float) -> bool:
    deadline = job["deadline_at"]
    if not deadline:
        return False
    # Product manual replies close exactly at the persisted deadline; legacy stays strict.
    if job["flow_id"] is None:
        return now >= deadline
    return now > deadline


def _count_interrupted(c, job, now: float) -> None:
    """Meta may have hidden the comment before the interruption, so the attempt counts towards the hourly cap."""
    if job["kind"] == moderation.KIND:
        c.execute("INSERT INTO sends (job_id, at, kind, ok) VALUES (?, ?, ?, 0)", (job["id"], now, job["kind"]))


class Outbound:
    """One request to an outside server at a time, in the background: a slow server must not hold up the messages.

    The thread does not touch the database. The worker writes the outcome down in its next tick.
    """

    def __init__(self, name: str):
        self.name = name
        self.busy = False                                   # only the worker's thread reads and writes it
        self._thread: threading.Thread | None = None
        self._done: queue.SimpleQueue[tuple[Any, str, Any]] = queue.SimpleQueue()

    def start(self, job: Any, call: Callable[[], tuple[str, Any]], wake: Callable[[], None]) -> None:
        """``call`` makes the request and returns the status of the job and the answer."""
        def work() -> None:
            try:
                status, answer = call()
            except Exception as exc:                        # the type only: a text may quote the request
                log.error("%s failed: %s", self.name, type(exc).__name__)
                status, answer = "unconfirmed", None        # the request may have left
            self._done.put((job, status, answer))
            wake()

        self.busy = True
        try:
            thread = threading.Thread(target=work, name=self.name, daemon=True)
            thread.start()
            self._thread = thread
        except RuntimeError as exc:                         # no more threads: nothing was sent
            log.error("%s failed: %s", self.name, type(exc).__name__)
            self._done.put((job, "failed", None))

    def settle(self, write: Callable[[Any, str, Any], None]) -> bool:
        """Hand the outcome that has come back to ``write``. True when there was one."""
        try:
            done = self._done.get_nowait()
        except queue.Empty:
            return False
        self.busy = False
        try:
            write(*done)
        except sqlite3.Error:                               # a full disk or a lock: the next tick tries again
            self._done.put(done)
            raise
        return True

    def join(self) -> None:
        if self._thread is not None:
            self._thread.join()


class Worker:
    def __init__(self, engine: Engine, *, clock=time.time, sleep=None, alert_webhook: str | None = None,
                 connection=None, answers: ai_answers.Answers | None = None):
        self.e = engine
        self.answers = answers
        self.connection = connection
        self.db = engine.db
        self.lim = engine.acc.limits
        self.clock = clock
        self.wake = threading.Event()
        self.stop = threading.Event()
        self._sleep = sleep or time.sleep
        self._last_send = 0.0
        self._last_housekeeping = 0.0
        self._last_catchup = 0.0
        self._last_reconcile = 0.0
        self._last_connection = 0.0
        self._channel_started = False
        self._channel_start_at = 0.0
        self._alert_webhook = alert_webhook if not engine.acc.dry_run else None
        self._alert_http = HTTPSClient.for_destination(self._alert_webhook) if self._alert_webhook else None
        self._action_http = HTTPSClient(engine.acc.http_hosts)
        self._alerts = Outbound("owner-alert")
        self._actions = Outbound("http-action")

    def recover(self) -> int:
        now = self.clock()
        with self.db.tx() as c:
            sending_reads = c.execute(
                f"SELECT * FROM jobs WHERE status='sending' AND kind IN ({','.join('?' * len(REPEATABLE))})",
                REPEATABLE).fetchall()
            for j in sending_reads:
                _count_interrupted(c, j, now)
                reason = job_suppressed(c, j)
                if reason is not None:
                    c.execute("UPDATE jobs SET status='cancelled', result=?, updated_at=? "
                              "WHERE id=? AND status='sending'", (reason, now, j["id"]))
                else:
                    c.execute("UPDATE jobs SET status='pending', updated_at=? "
                              "WHERE id=? AND status='sending'", (now, j["id"]))
            ai_answers.recover(c, now=now)
            lost = c.execute("SELECT id, kind, flow_id FROM jobs WHERE status='sending'").fetchall()
            c.executemany("INSERT INTO sends (job_id, at, kind, ok) VALUES (?, ?, ?, 0)",
                          [(j["id"], now, j["kind"]) for j in lost
                           if j["kind"] not in ("owner_alert", "action_http")])
            n = c.execute("UPDATE jobs SET status='unconfirmed', result='crash during send', updated_at=? "
                          "WHERE status='sending'", (now,)).rowcount
            for j in lost:
                if j["kind"] == "action_http":
                    from .actions import complete_http

                    job = c.execute("SELECT * FROM jobs WHERE id=?", (j["id"],)).fetchone()
                    complete_http(c, job, "unconfirmed", now=now)
                state = LOST_STATES.get(j["kind"]) if j["flow_id"] is not None else None
                if state:
                    c.execute("UPDATE flows SET state=?, updated_at=? WHERE id=? "
                              "AND state IN ('new', 'refused', 'pressed', 'checking')", (state, now, j["flow_id"]))
                if j["kind"] == "greet_comment":
                    self.e.reply_under_comment(c, j["flow_id"], now)
                sync_linked_message(c, j["id"], "unconfirmed")
            close_stuck(c, now=now)
            if self.e.graph.token_fp and self.db.get_state("token_blocked") and self.db.get_state("token_fp") != self.e.graph.token_fp:
                self.db.set_state(c, "token_blocked", False)
                log.info("new access token found: sending resumed")
            self.db.set_state(c, "token_fp", self.e.graph.token_fp)
        if n:
            log.warning("%d sends were in flight at shutdown: marked unconfirmed, not resent", n)
        return n

    # ---------------------------------------------------------------- pauses and caps
    def blocked_kinds(self, now: float, *, hourly_count: bool = True) -> set[str]:
        """``hourly_count=False`` leaves out what only the count of messages_per_hour holds back."""
        kinds = set(SUPPORTED_KINDS)
        if self.db.get_state("token_blocked") or not getattr(self.e.graph, "ready", True):
            return kinds
        if float(self.db.get_state("pause_all_until", 0) or 0) > now:
            return kinds
        blocked = {ai_answers.KIND} if self.answers is not None and self.answers.busy else set()
        if self._actions.busy:
            blocked.add("action_http")
        if float(self.db.get_state("pause_private_until", 0) or 0) > now:
            blocked.update(PRIVATE_KINDS)
        caps = [(PRIVATE_KINDS, ramp.cap(self.lim, self.db.get_state(ramp.KEY), now), PRIVATE_KINDS),
                 (("comment_reply", "send_comment"), self.lim.comment_replies_per_hour, ("comment_reply", "send_comment")),
                (("greet_catchup",), self.lim.catchup_per_hour, ("greet_catchup",)),
                ((moderation.KIND,), self.lim.hide_comments_per_hour, (moderation.KIND,))]
        for counted, cap, blocks in caps:
            # every attempt that reached Meta counts, including ones whose outcome is unknown
            n = self.db.q1(f"SELECT COUNT(*) n FROM sends WHERE kind IN ({','.join('?' * len(counted))}) AND at>?",
                           (*counted, now - 3600))["n"]
            if cap and n >= cap:
                blocked.update(blocks)
        if self.lim.dms_per_hour and self._dms_last_hour(now, campaign=False) >= self.lim.dms_per_hour:
            blocked.update(DM_KINDS)
        blocked.update(self._over_ceiling(now, hourly_count))
        return blocked

    def _over_ceiling(self, now: float, hourly_count: bool) -> tuple[str, ...]:
        """The kinds that messages_per_hour holds back. The last part of the hour's room is kept for people who have
        pressed a button or written to us: first messages to commenters stop before it."""
        if float(self.db.get_state("pause_messages_until", 0) or 0) > now:
            return MESSAGE_KINDS                                   # also when the setting was switched off meanwhile
        if not self.lim.messages_per_hour or not hourly_count:
            return ()
        if self._messages_left(now) <= 0 or self._usage(now) >= USAGE_STOP:
            return MESSAGE_KINDS
        return PRIVATE_KINDS if self._only_reserve_left(now) else ()

    def _messages_left(self, now: float) -> int:
        n = self.db.q1(f"SELECT COUNT(*) n FROM sends WHERE kind IN ({','.join('?' * len(MESSAGE_KINDS))}) AND at>?",
                       (*MESSAGE_KINDS, now - 3600))["n"]
        return self.lim.messages_per_hour - n

    def _only_reserve_left(self, now: float) -> bool:
        cap = self.lim.messages_per_hour
        return self._messages_left(now) <= (max(1, cap // 6) if cap > 1 else 0) or self._usage(now) >= USAGE_RESERVE

    def _usage(self, now: float) -> int:
        """How full Meta's quota of the app was after our last call, in percent. An old number counts as 0: only the
        next call can tell, so one message goes out and brings a new one."""
        at, percent = self.db.get_state(USAGE_KEY) or (0, 0)
        return percent if 0 <= now - at < USAGE_FRESH_S else 0

    def _dms_last_hour(self, now: float, *, campaign: bool) -> int:
        return self.db.q1(
            f"SELECT COUNT(*) n FROM sends s LEFT JOIN jobs j ON j.id=s.job_id "
            f"WHERE s.kind IN ({','.join('?' * len(DM_KINDS))}) AND s.at>? AND COALESCE({CAMPAIGN_SQL}, 0)=?",
            (*DM_KINDS, now - 3600, int(campaign)))["n"]

    def next_job(self):
        now = self.clock()
        blocked = self.blocked_kinds(now)
        allowed = sorted(SUPPORTED_KINDS - blocked)
        if not allowed:
            return None
        cap = self.lim.campaign_dms_per_hour
        campaign_full = bool(cap) and self._dms_last_hour(now, campaign=True) >= cap
        order, order_params = "j.priority, j.due_at, j.id", ()
        reserve = bool(self.lim.messages_per_hour) and self._only_reserve_left(now)
        if self.lim.messages_per_hour:
            campaign_full = campaign_full or reserve        # mailings do not use the reserve either
            # Not a message that was put back behind the others after a block (_commit): that one keeps its turn.
            newest = f"j.kind IN ({','.join('?' * len(NEWEST_FIRST))}) AND j.priority<?"
            # An expired one comes before all: it is closed without a message and would wait for ever behind newer ones.
            # Polling finds a comment late, so the time of the comment counts and not that of the job.
            order = (f"j.priority, CASE WHEN {newest} AND j.deadline_at>0 AND j.deadline_at<? THEN 0 ELSE 1 END, "
                     f"CASE WHEN {newest} THEN COALESCE(f.commented_at, j.created_at) END DESC, "
                     f"CASE WHEN {newest} THEN j.id END DESC, j.due_at, j.id")
            own = (*NEWEST_FIRST, CAMPAIGN_PRIORITY)
            order_params = (*own, now, *own, *own)
        return self.db.q1(
            f"SELECT j.* FROM jobs j LEFT JOIN flows f ON f.id=j.flow_id "
            f"WHERE j.status='pending' AND j.due_at<=? "
            f"AND j.kind IN ({','.join('?' * len(allowed))}) "
            f"AND NOT (? AND j.kind='send_dm' AND {CAMPAIGN_SQL}) "
            f"AND NOT (? AND j.kind='send_dm' AND j.priority={FOLLOW_UP_PRIORITY} "       # nor do follow-ups
             "AND j.deadline_at>?) "                                  # an expired one is only closed
             "AND (j.flow_id IS NOT NULL OR j.run_id IS NOT NULL "
            "OR (j.run_id IS NULL AND (j.kind IN ('sequence_step','broadcast_fanout','hide_comment') "
            "OR (j.kind='send_dm' AND (j.dedupe_key GLOB 'sequence:*' OR "
            "j.dedupe_key GLOB 'broadcast:*' OR j.dedupe_key GLOB 'contact_send:*' OR "
            "j.dedupe_key GLOB 'booking_reminder:*' OR "
            "CASE WHEN json_valid(j.params) THEN json_extract(j.params, '$.author_type')='agent' ELSE 1 END))))) "
            "AND (j.dedupe_key NOT GLOB 'broadcast:*' OR NOT EXISTS "
            "(SELECT 1 FROM broadcasts b WHERE b.status='paused' AND b.id= "
            "CASE WHEN json_valid(j.params) THEN json_extract(j.params, '$.broadcast_id') END)) "
             "AND (j.kind='hide_comment' OR "
             "(j.flow_id IS NULL AND j.run_id IS NULL AND j.kind='send_dm' AND j.dedupe_key NOT GLOB 'sequence:*' "
            "AND j.dedupe_key NOT GLOB 'broadcast:*' AND j.dedupe_key NOT GLOB 'contact_send:*' "
            "AND j.dedupe_key NOT GLOB 'booking_reminder:*') "
            "OR NOT EXISTS (SELECT 1 FROM threads t WHERE t.contact_id=COALESCE(f.igsid,j.contact_id) "
            "AND (t.automation_paused_forever<>0 OR "
            "(t.automation_paused_until IS NOT NULL AND t.automation_paused_until>?))) "
            "OR (j.deadline_at IS NOT NULL AND j.deadline_at<>0 AND "
            "(? > j.deadline_at OR (j.flow_id IS NULL AND ? = j.deadline_at)))) "
            f"ORDER BY {order} LIMIT 1",
            (now, *allowed, campaign_full, reserve, now, now, now, now, *order_params))

    def _drop(self, c, job, reason: str, now: float) -> None:
        """Cancel a pending job that must not run, and whatever waits for its result."""
        c.execute("UPDATE jobs SET status='cancelled', result=?, updated_at=? WHERE id=? AND status='pending'",
                  (reason, now, job["id"]))
        sync_linked_message(c, job["id"], "cancelled")
        if reason == mailings.CODE:
            broadcast_delivery.refuse(c, job, now=now)

    def _close_mailings(self, limit: int = 100) -> bool:
        """Where mailings are forbidden, end the due ones also while a pause or a dead token holds the queue.

        They would go out later by themselves. A broadcast that the owner has paused only goes on when he says so.
        """
        if not self.db.get_state(mailings.STATE_KEY):
            return False
        now = self.clock()
        with self.db.tx() as c:
            jobs = c.execute(
                f"SELECT j.* FROM jobs j WHERE j.status='pending' AND j.due_at<=? AND {CAMPAIGN_SQL} "
                "AND NOT EXISTS (SELECT 1 FROM broadcasts b WHERE b.status='paused' AND j.dedupe_key GLOB "
                "'broadcast:' || b.id || ':*') ORDER BY j.due_at, j.id LIMIT ?", (now, limit)).fetchall()
            for job in jobs:
                self._drop(c, job, mailings.CODE, now)
        return bool(jobs)

    def _run_broadcast_fanout(self, c, job, now: float) -> None:
        if c.execute(
            "SELECT 1 FROM broadcasts WHERE status='paused' AND id= "
            "CASE WHEN json_valid(?) THEN json_extract(?, '$.broadcast_id') END",
            (job["params"], job["params"]),
        ).fetchone():
            return
        c.execute("SAVEPOINT fanout")
        try:
            broadcast_delivery.fanout(c, job, now=now)
        except (BroadcastError, ContactError, KeyError, TypeError, ValueError):
            c.execute("ROLLBACK TO fanout")
            status, result = "failed", "broadcast fanout failed"
        else:
            status, result = "done", None
        c.execute("RELEASE fanout")
        c.execute("UPDATE jobs SET status=?, result=?, updated_at=? WHERE id=?",
                  (status, result, now, job["id"]))
        broadcast_delivery.finish(c, now=now)

    def _run_sequence_step(self, c, job, now: float) -> None:
        try:
            params = json.loads(job["params"])
            result = process_step(c, subscription_id=params["subscription_id"],
                                  position=params["position"], now=now)
        except (SequenceError, KeyError, TypeError, ValueError) as exc:
            status = "failed"
            note = exc.code if isinstance(exc, SequenceError) else "invalid params"
        else:
            if result["outcome"] == "deferred":
                return
            status, note = "done", None
        c.execute("UPDATE jobs SET status=?, result=?, updated_at=? WHERE id=?",
                  (status, note, now, job["id"]))
        settle_job(c, job["id"])

    def _run_local_step(self, c, job, now: float) -> None:
        run_id = job["run_id"]
        c.execute("SAVEPOINT graph_step")
        try:
            advance(c, run_id, now=now)
        except UnsupportedNodeError:
            c.execute("ROLLBACK TO graph_step")
            c.execute("RELEASE graph_step")
            # Keep this step available for a worker that supports the node.
            c.execute("UPDATE jobs SET due_at=? WHERE id=?", (now + 60, job["id"]))
            return
        except sqlite3.Error:
            raise                                    # a disk or lock problem: the step is tried again
        except Exception as exc:                     # this run fails, the queue behind it goes on
            c.execute("ROLLBACK TO graph_step")
            if isinstance(exc, (ContactError, RuntimeValidationError, SequenceError)):
                error = exc.code
            else:
                error = "internal_error"
                log.error("run %s failed: %s", run_id, type(exc).__name__)
            row = c.execute(
                "UPDATE flow_runs SET state='failed', error=?, next_due_at=NULL, updated_at=? "
                "WHERE id=? AND state IN ('running', 'delayed') "
                "RETURNING flow_id, contact_id, current_node",
                (error, now, run_id),
            ).fetchone()
            if row is not None:
                analytics.record(c, analytics.RUN_FAILED, at=now, flow_id=row["flow_id"],
                                 contact_id=row["contact_id"], node_id=row["current_node"],
                                 meta={"run_id": run_id, "error": error},
                                 event_key=f"job:{job['id']}:run_failed")
            status = "failed"
        else:
            status, error = "done", None
        c.execute("RELEASE graph_step")
        c.execute("UPDATE jobs SET status=?, result=?, updated_at=? WHERE id=?",
                  (status, error, now, job["id"]))

    def _resume_elapsed_pauses(self) -> int:
        """Resume one bounded batch of elapsed finite takeover pauses per write transaction."""
        now = self.clock()
        with self.db.tx() as c:
            return resume_elapsed(c, now=now, limit=RESUME_BATCH)

    def _send_owner_alert(self) -> bool:
        """Start the next alert. True when one was due."""
        if self._alert_http is None or self._alerts.busy:
            return False
        now = self.clock()
        with self.db.tx() as c:
            alerts.queue_notifications(c, now=now)
            job = c.execute("SELECT id, params FROM jobs WHERE kind='owner_alert' AND status='pending' "
                            "AND due_at<=? ORDER BY due_at, id LIMIT 1", (now,)).fetchone()
            if job is None:
                return False
            c.execute("UPDATE jobs SET status='sending', attempts=attempts+1, updated_at=? WHERE id=?",
                      (now, job["id"]))
        try:
            params = json.loads(job["params"])
            code = params["code"]
            if code not in alerts.SYSTEM_CODES and code != alerts.FLOW_NOTIFICATION:
                raise ValueError("invalid alert")
            payload = {"account": self.e.acc.name, "code": code, "at": params["at"]}
            if code == alerts.FLOW_NOTIFICATION or code in alerts.TEXTS:
                payload["text"] = params["text"]
        except (KeyError, TypeError, ValueError):
            self._alert_done(job, "failed", "invalid alert")
            return True

        def call() -> tuple[str, str | None]:
            try:
                self._alert_http.request(self._alert_webhook, "POST", payload, read_json=False)
            except OutboundError as exc:
                return "unconfirmed", str(exc)
            except (TypeError, ValueError):
                return "failed", "invalid alert"
            return "done", None

        self._alerts.start(job, call, self.wake.set)
        return True

    def _alert_done(self, job, status: str, result: str | None) -> None:
        with self.db.tx() as c:
            c.execute("UPDATE jobs SET status=?, result=?, updated_at=? WHERE id=? AND status='sending'",
                      (status, result, self.clock(), job["id"]))

    def _tend_connection(self) -> bool:
        """Keep the access token alive and carry out Meta's queued requests, also while sending is paused."""
        if self.connection is None:
            return False
        if self.clock() - self._last_connection >= CONNECTION_EVERY:
            self._last_connection = self.clock()
            try:
                self.connection.maintain()
            except Exception as exc:
                log.error("connection upkeep failed: %s", type(exc).__name__)
        return self.connection.run_request()

    def _start_channel(self) -> None:
        """Let the channel register its webhook and so on; repeated every minute until it worked.

        A channel whose messenger forgets webhooks is asked again after ``start_every``.
        """
        now = self.clock()
        if self._channel_started or now < max(self._channel_start_at, self.db.get_state("pause_all_until") or 0):
            return
        self._channel_start_at = self.clock() + CONNECTION_EVERY
        try:
            done = getattr(self.e.graph, "start", lambda: True)()
            again = getattr(self.e.graph, "start_every", 0)
            self._channel_started = done and not again
            if done and again:
                self._channel_start_at = now + again
        except Exception as exc:
            log.error("channel start failed: %s", type(exc).__name__)
        fp = getattr(self.e.graph, "token_fp", "")
        if fp and self.db.get_state("token_blocked") and self.db.get_state("token_fp") not in (None, fp):
            with self.db.tx() as c:             # the channel renewed its token by itself
                self.db.set_state(c, "token_blocked", False)
                self.db.set_state(c, "token_fp", fp)
            log.info("new access token found: sending resumed")

    def _sync_profile(self) -> bool:
        grant = self.connection.grant if self.connection is not None else None
        try:
            return messaging_profile.sync(self.e, connected_at=grant.connected_at if grant else None)
        except Exception as exc:
            log.error("starters and menu failed: %s", type(exc).__name__)
            return False

    # ---------------------------------------------------------------- loop
    def tick(self) -> bool:
        """One step. Returns True if it did something."""
        self._start_channel()
        did = self._tend_connection()
        did |= self._sync_profile()
        # One bounded batch per tick, before the inbox: a DM or press that came after the pause ran out
        # must find its run waiting again.
        did |= self._resume_elapsed_pauses() > 0
        did |= self.e.process_inbox() > 0
        did |= self.e.release_held() > 0
        if self.clock() - self._last_housekeeping > HOUSEKEEPING_EVERY:
            self._last_housekeeping = self.clock()
            self.e.housekeeping()
        if self.clock() - self._last_catchup > CATCHUP_EVERY:
            self._last_catchup = self.clock()
            with self.db.tx() as c:
                alerts.check_queue(c, now=self._last_catchup)
            self.e.schedule_catchups()
        if self.lim.reconcile_every_s and self.clock() - self._last_reconcile > self.lim.reconcile_every_s:
            self._last_reconcile = self.clock()
            # A full hour of messages_per_hour does not stop the polling, or lost webhooks would wait for hours.
            if not self.blocked_kinds(self.clock(), hourly_count=False) >= set(PRIVATE_KINDS):
                try:
                    did |= self.e.reconcile() > 0
                except Exception as exc:
                    log.error("reconcile failed: %s", type(exc).__name__)
        did |= self._settle_outbound()
        did |= self._send_owner_alert()
        did |= self.answers is not None and self.answers.settle()
        did |= self._close_mailings()
        job = self.next_job()
        if job is None:
            with self.db.tx() as c:
                broadcast_delivery.finish(c, now=self.clock())
            return did
        gap = self.lim.sends_min_gap_s - (self.clock() - self._last_send)
        if job["kind"] not in LOCAL_JOBS and job["kind"] != ai_answers.KIND and gap > 0:
            self._sleep(gap)
        with self.db.tx() as c:
            cur = c.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
            if cur is None or cur["status"] != "pending" or cur["due_at"] > self.clock():
                return True                          # taken, cancelled or put off since next_job looked
            reason = job_suppressed(c, cur)
            if reason is not None:
                self._drop(c, cur, reason, self.clock())
                return True
            now = self.clock()
            if _job_paused(c, cur, now):
                if _deadline_expired(cur, now):
                    self.e.expire_job(c, cur, now)
                return True
            if cur["kind"] == "sequence_step":
                self._run_sequence_step(c, cur, now)
                return True
            if cur["kind"] == "broadcast_fanout":
                self._run_broadcast_fanout(c, cur, now)
                return True
            if cur["kind"] == "run_step":
                self._run_local_step(c, cur, now)
                return True
            claimed = c.execute("UPDATE jobs SET status='sending', attempts=attempts+1, updated_at=? "
                                "WHERE id=? AND status='pending'", (now, job["id"])).rowcount
            if claimed and cur["kind"] == ai_answers.KIND:
                # in the transaction of the claim: after a database error the job is still pending
                claimed = self._check_ai_job(c, cur, now)
        if not claimed:
            return True
        if cur["kind"] == ai_answers.KIND:
            self.answers.start(cur, self.wake.set)
            return True
        job = self.db.q1("SELECT * FROM jobs WHERE id=?", (job["id"],))
        if job["kind"] == "action_http":
            self._run_http_action(job)
            return True
        try:
            r = self.e.run_job(job)
        except Exception as exc:
            # type only: exception texts from http.client can echo request headers
            log.error("job %s (%s) crashed: %s", job["id"], job["kind"], type(exc).__name__)
            with self.db.tx() as c:
                cur = c.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
                reason = job_suppressed(c, cur) if cur is not None else "no job"
                if reason is not None or (cur is not None and cur["status"] == "cancelled"):
                    status = "cancelled"
                else:
                    status = ("pending" if job["kind"] in REPEATABLE and job["attempts"] < 5
                              # the request had left already: nobody knows whether the message arrived
                              else "unconfirmed" if self.e.graph.called and job["kind"] not in REPEATABLE else "failed")
                c.execute("UPDATE jobs SET status=?, due_at=?, result='exception', updated_at=? WHERE id=?",
                          (status, self.clock() + 30, self.clock(), job["id"]))
                _count_interrupted(c, job, self.clock())
                sync_linked_message(c, job["id"], status)
                if job["kind"] == "read_follower" and status == "failed":
                    from .actions import complete_follower

                    complete_follower(c, job, None, now=self.clock())
            return True
        if r is not None:
            self._last_send = self.clock()
        return True

    def _check_ai_job(self, c, job, now: float) -> bool:
        """Whether the model has to be asked. Otherwise the job is closed here."""
        try:
            if not ai_answers.begin(c, job["id"], now=now):
                return False
            if self.answers is None:
                ai_answers.complete(c, job["id"], Reply("failed", reason="no_model"), now=now)
                return False
        except sqlite3.Error:
            raise
        except Exception as exc:                     # this run fails, the queue behind it goes on
            log.error("run %s failed: %s", job["run_id"], type(exc).__name__)
            c.execute("UPDATE flow_runs SET state='failed', error='internal_error', next_due_at=NULL, updated_at=? "
                      "WHERE id=? AND state='waiting'", (now, job["run_id"]))
            c.execute("UPDATE jobs SET status='failed', result='internal_error', updated_at=? WHERE id=?",
                      (now, job["id"]))
            return False
        return True

    def _run_http_action(self, job) -> None:
        from .actions import complete_http, fetch_http

        with self.db.tx() as c:
            if job_suppressed(c, job):
                return complete_http(c, job, "cancelled", now=self.clock())
            if _job_paused(c, job, self.clock()):
                c.execute("UPDATE jobs SET status='pending' WHERE id=? AND status='sending'", (job["id"],))
                return

        def call() -> tuple[str, Any]:
            try:
                return "done", fetch_http(self._action_http, job, dry_run=self.e.acc.dry_run)
            except (OutboundError, KeyError, TypeError, ValueError) as exc:
                return "unconfirmed" if str(exc) in ("https_timeout", "https_request_failed") else "failed", None

        self._actions.start(job, call, self.wake.set)

    def _http_action_done(self, job, status: str, response: Any) -> None:
        from .actions import complete_http

        try:
            with self.db.tx() as c:
                complete_http(c, job, status, now=self.clock(), response=response)
        except (ContactError, TypeError, ValueError):
            with self.db.tx() as c:
                complete_http(c, job, "failed", now=self.clock())

    def _settle_outbound(self) -> bool:
        alert = self._alerts.settle(self._alert_done)
        return self._actions.settle(self._http_action_done) or alert

    def run(self) -> None:
        self.recover()
        while not self.stop.is_set():
            try:
                busy = self.tick()
            except Exception as exc:
                log.error("worker tick failed: %s", type(exc).__name__)
                busy = False
            if not busy:
                self.wake.wait(1.0)
                self.wake.clear()
        # A request ends within a few seconds. Without its outcome the next start would count it as unconfirmed.
        for outbound in (self._alerts, self._actions):
            outbound.join()
        try:
            self._settle_outbound()
        except Exception as exc:
            log.error("outcome of the last request not saved: %s", type(exc).__name__)
