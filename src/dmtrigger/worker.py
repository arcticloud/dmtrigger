"""Single dispatcher thread: inbox -> engine, then due jobs one by one with pacing and account pauses.

Mark-before-send: a job is 'sending' before the Graph call. A crash in between leaves it 'sending'; the next start
turns a send into 'unconfirmed' (never resent: a missed message beats a duplicate) and puts a read (follow check)
back in the queue.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time

from . import alerts, analytics
from . import broadcast_delivery, messaging_profile
from .broadcasts import BroadcastError
from .contacts import ContactError, _valid_id
from .flow import PRIO, PRIVATE_KINDS, Engine, _is_contact_send, _is_sequence_send, job_suppressed, sync_linked_message
from .flow_runs import UnsupportedNodeError, advance
from .inbox import is_paused, resume_elapsed
from .outbound_http import HTTPSClient, OutboundError
from .runtime import RuntimeValidationError
from .sequence_delivery import SequenceError, close_stuck, process_step, settle_job

log = logging.getLogger("dmtrigger.worker")
READS = ("check", "read_follower")
LOCAL_JOBS = frozenset({"run_step", "sequence_step", "broadcast_fanout"})
DM_KINDS = ("send_dm", "material", "not_subscribed", "greet_dm")
CAMPAIGN_SQL = "(j.dedupe_key GLOB 'broadcast:*' OR j.dedupe_key GLOB 'sequence:*')"
SUPPORTED_KINDS = PRIO.keys() | LOCAL_JOBS | {"action_http", "read_follower"}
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
                or broadcast_delivery.is_broadcast_send(job)):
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


class Worker:
    def __init__(self, engine: Engine, *, clock=time.time, sleep=None, alert_webhook: str | None = None,
                 connection=None):
        self.e = engine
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
        self._alert_webhook = alert_webhook if not engine.acc.dry_run else None
        self._alert_http = HTTPSClient.for_destination(self._alert_webhook) if self._alert_webhook else None
        self._action_http = HTTPSClient(engine.acc.http_hosts)

    def recover(self) -> int:
        now = self.clock()
        with self.db.tx() as c:
            sending_reads = c.execute(
                f"SELECT * FROM jobs WHERE status='sending' AND kind IN ({','.join('?' * len(READS))})",
                READS).fetchall()
            for j in sending_reads:
                reason = job_suppressed(c, j)
                if reason is not None:
                    c.execute("UPDATE jobs SET status='cancelled', result=?, updated_at=? "
                              "WHERE id=? AND status='sending'", (reason, now, j["id"]))
                else:
                    c.execute("UPDATE jobs SET status='pending', updated_at=? "
                              "WHERE id=? AND status='sending'", (now, j["id"]))
            lost = c.execute("SELECT id, kind FROM jobs WHERE status='sending'").fetchall()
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
    def blocked_kinds(self, now: float) -> set[str]:
        kinds = set(SUPPORTED_KINDS)
        if self.db.get_state("token_blocked") or not getattr(self.e.graph, "ready", True):
            return kinds
        if float(self.db.get_state("pause_all_until", 0) or 0) > now:
            return kinds
        blocked = set()
        if float(self.db.get_state("pause_private_until", 0) or 0) > now:
            blocked.update(PRIVATE_KINDS)
        caps = [(PRIVATE_KINDS, self.lim.private_replies_per_hour, PRIVATE_KINDS),
                 (("comment_reply", "send_comment"), self.lim.comment_replies_per_hour, ("comment_reply", "send_comment")),
                (("greet_catchup",), self.lim.catchup_per_hour, ("greet_catchup",))]
        for counted, cap, blocks in caps:
            # every attempt that reached Meta counts, including ones whose outcome is unknown
            n = self.db.q1(f"SELECT COUNT(*) n FROM sends WHERE kind IN ({','.join('?' * len(counted))}) AND at>?",
                           (*counted, now - 3600))["n"]
            if cap and n >= cap:
                blocked.update(blocks)
        if self.lim.dms_per_hour and self._dms_last_hour(now, campaign=False) >= self.lim.dms_per_hour:
            blocked.update(DM_KINDS)
        return blocked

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
        return self.db.q1(
            f"SELECT j.* FROM jobs j LEFT JOIN flows f ON f.id=j.flow_id "
            f"WHERE j.status='pending' AND j.due_at<=? "
            f"AND j.kind IN ({','.join('?' * len(allowed))}) "
            f"AND NOT (? AND j.kind='send_dm' AND {CAMPAIGN_SQL}) "
             "AND (j.flow_id IS NOT NULL OR j.run_id IS NOT NULL "
            "OR (j.run_id IS NULL AND (j.kind IN ('sequence_step','broadcast_fanout') "
            "OR (j.kind='send_dm' AND (j.dedupe_key GLOB 'sequence:*' OR "
            "j.dedupe_key GLOB 'broadcast:*' OR j.dedupe_key GLOB 'contact_send:*' OR "
            "CASE WHEN json_valid(j.params) THEN json_extract(j.params, '$.author_type')='agent' ELSE 1 END))))) "
            "AND (j.dedupe_key NOT GLOB 'broadcast:*' OR NOT EXISTS "
            "(SELECT 1 FROM broadcasts b WHERE b.status='paused' AND b.id= "
            "CASE WHEN json_valid(j.params) THEN json_extract(j.params, '$.broadcast_id') END)) "
             "AND ((j.flow_id IS NULL AND j.run_id IS NULL AND j.kind='send_dm' AND j.dedupe_key NOT GLOB 'sequence:*' "
            "AND j.dedupe_key NOT GLOB 'broadcast:*' AND j.dedupe_key NOT GLOB 'contact_send:*') "
            "OR NOT EXISTS (SELECT 1 FROM threads t WHERE t.contact_id=COALESCE(f.igsid,j.contact_id) "
            "AND (t.automation_paused_forever<>0 OR "
            "(t.automation_paused_until IS NOT NULL AND t.automation_paused_until>?))) "
            "OR (j.deadline_at IS NOT NULL AND j.deadline_at<>0 AND "
            "(? > j.deadline_at OR (j.flow_id IS NULL AND ? = j.deadline_at)))) "
            "ORDER BY j.priority, j.due_at, j.id LIMIT 1",
            (now, *allowed, campaign_full, now, now, now))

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
        if self._alert_http is None:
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
            if code == alerts.FLOW_NOTIFICATION:
                payload["text"] = params["text"]
            self._alert_http.request(self._alert_webhook, "POST",
                                     payload, read_json=False)
        except OutboundError as exc:
            status, result = "unconfirmed", str(exc)
        except (KeyError, TypeError, ValueError):
            status, result = "failed", "invalid alert"
        else:
            status, result = "done", None
        with self.db.tx() as c:
            c.execute("UPDATE jobs SET status=?, result=?, updated_at=? WHERE id=? AND status='sending'",
                      (status, result, self.clock(), job["id"]))
        return True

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
        did = self._tend_connection()
        did |= self._sync_profile()
        # One bounded batch per tick, before the inbox: a DM or press that came after the pause ran out
        # must find its run waiting again.
        did |= self._resume_elapsed_pauses() > 0
        did |= self.e.process_inbox() > 0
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
            if not self.blocked_kinds(self.clock()) >= set(PRIVATE_KINDS):
                try:
                    did |= self.e.reconcile() > 0
                except Exception as exc:
                    log.error("reconcile failed: %s", type(exc).__name__)
        did |= self._send_owner_alert()
        job = self.next_job()
        if job is None:
            with self.db.tx() as c:
                broadcast_delivery.finish(c, now=self.clock())
            return did
        gap = self.lim.sends_min_gap_s - (self.clock() - self._last_send)
        if job["kind"] not in LOCAL_JOBS and gap > 0:
            self._sleep(gap)
        with self.db.tx() as c:
            cur = c.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
            if cur is None or cur["status"] != "pending" or cur["due_at"] > self.clock():
                return True                          # taken, cancelled or put off since next_job looked
            reason = job_suppressed(c, cur)
            if reason is not None:
                c.execute("UPDATE jobs SET status='cancelled', result=?, updated_at=? "
                          "WHERE id=? AND status='pending'", (reason, self.clock(), job["id"]))
                sync_linked_message(c, job["id"], "cancelled")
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
        if not claimed:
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
                    status = "pending" if job["kind"] in READS and job["attempts"] < 5 else "failed"
                c.execute("UPDATE jobs SET status=?, due_at=?, result='exception', updated_at=? WHERE id=?",
                          (status, self.clock() + 30, self.clock(), job["id"]))
                sync_linked_message(c, job["id"], status)
                if job["kind"] == "read_follower" and status == "failed":
                    from .actions import complete_follower

                    complete_follower(c, job, None, now=self.clock())
            return True
        if r is not None:
            self._last_send = self.clock()
        return True

    def _run_http_action(self, job) -> None:
        from .actions import complete_http, fetch_http

        status, response = "done", None
        with self.db.tx() as c:
            if job_suppressed(c, job):
                return complete_http(c, job, "cancelled", now=self.clock())
            if _job_paused(c, job, self.clock()):
                c.execute("UPDATE jobs SET status='pending' WHERE id=? AND status='sending'", (job["id"],))
                return
        try:
            response = fetch_http(self._action_http, job, dry_run=self.e.acc.dry_run)
        except (OutboundError, KeyError, TypeError, ValueError) as exc:
            status = "unconfirmed" if str(exc) in ("https_timeout", "https_request_failed") else "failed"
        try:
            with self.db.tx() as c:
                complete_http(c, job, status, now=self.clock(), response=response)
        except (ContactError, TypeError, ValueError):
            with self.db.tx() as c:
                complete_http(c, job, "failed", now=self.clock())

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
