"""The flow step `ai_answer`: a question goes to the owner's model, the checked answer leaves as an ordinary message.

A visit parks the run (`data["_action_job"]`, like an HTTP action) and queues an `ai_answer` job. `Answers` runs one
such job at a time in a thread of its own: no transaction is open during the call, and the worker goes on with other
people. The answer comes back through `complete`, which drops it when nobody waits for it any more. The message is
queued by the next visit through `flow_messages.queue_message`, so every rule of an ordinary message applies to it.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable

from . import alerts, inbox, knowledge
from .actions import _resume, _suspend
from .ai_client import STOPPED, Model, Reply
from .config import AI
from .contacts import opted_out
from .delivery import enqueue
from .flow_spec import TEXT_PLAIN_BYTES
from .store import Store
from .window import dm_window

log = logging.getLogger("dmtrigger.ai")

KIND = "ai_answer"
READY_KEY = "ai_ready"              # account_state, written by the engine at start: a model is set up
PERSON_KEY = "ai_per_person"        # account_state, written there too: ai.per_person_limit
NOTICE_KEY = "ai_notice"            # {"on": bool, "text": str | null}
USAGE_KEY = "ai_usage"              # {"day": "2026-12-22", "count": 5}, days in UTC
NOTICE_CHARS = 200
NOTICES = {"en": "A bot is answering you.", "ru": "Вам отвечает бот."}
MAX_ATTEMPTS = 2                    # a restart during the call repeats it once: nothing was sent to the person
DROPPED = "ai_answer_dropped"
SUPERSEDED = "ai_answer_superseded"
WINDOW_CLOSED = "window_closed"
PERSON_LIMIT = "person_limit"
_CYRILLIC = re.compile("[\u0400-\u04ff]")


class NoticeError(ValueError):
    """A line that cannot be put before an answer."""

    def __init__(self, message: str, path: str):
        super().__init__(message)
        self.details = [{"path": path, "message": message}]


def _state(c: Any, key: str, default: Any) -> Any:
    row = c.execute("SELECT value FROM account_state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


# ---------- "a bot answers" ----------

def notice(c: Any) -> dict[str, Any]:
    return _state(c, NOTICE_KEY, {"on": False, "text": None})


def save_notice(db: Store, payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.keys() - {"on", "text"} or type(payload.get("on")) is not bool:
        raise NoticeError("on must be true or false, and text a string or null", "")
    text = payload.get("text")
    if text is not None:
        if not isinstance(text, str):
            raise NoticeError("text must be a string or null", "/text")
        text = text.strip() or None
    if text and (len(text) > NOTICE_CHARS or any(
            unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") or ch in inbox._BIDI_CONTROLS for ch in text)):
        raise NoticeError(f"text must be one line of at most {NOTICE_CHARS} characters", "/text")
    saved = {"on": payload["on"], "text": text}
    with db.tx() as c:
        db.set_state(c, NOTICE_KEY, saved)
    return saved


def _with_notice(c: Any, contact_id: str, text: str) -> tuple[str, bool]:
    """The answer with the line that a bot writes, in the first AI answer to this person."""
    said = notice(c)
    if not said["on"] or c.execute(
            "SELECT 1 FROM jobs WHERE contact_id=? AND kind='send_dm' "
            "AND status NOT IN ('failed','cancelled','expired') AND json_extract(params, '$.ai_note')=1",
            (contact_id,)).fetchone():
        return text, False
    return f"{said['text'] or NOTICES['ru' if _CYRILLIC.search(text) else 'en']}\n\n{text}", True


def _notice_bytes(c: Any) -> int:
    said = notice(c)
    lines = [said["text"]] if said["text"] else NOTICES.values()
    return max(len(line.encode("utf-8")) for line in lines) + 2 if said["on"] else 0


# ---------- the daily limit ----------

def _day(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def used_today(c: Any, now: float) -> int:
    usage = _state(c, USAGE_KEY, {})
    return usage["count"] if usage.get("day") == _day(now) else 0


def _spend(c: Any, limit: int, now: float) -> bool:
    """Count one call to the model; False when today's are used up, with one alert a day."""
    count = used_today(c, now)
    if count >= limit:
        alerts.emit(c, "ai_daily_limit", now=now, cooldown=now % 86400)
        return False
    Store.set_state(c, USAGE_KEY, {"day": _day(now), "count": count + 1})
    return True


def _person_limit_reached(c: Any, contact_id: str, now: float) -> bool:
    """A job that was cancelled after the worker had taken it may have cost a call as well, so it counts."""
    asked = c.execute("SELECT COUNT(*) FROM jobs WHERE contact_id=? AND kind=? AND created_at>? "
                      "AND (status IN ('pending','sending','done') OR attempts>0)",
                      (contact_id, KIND, now - 86400)).fetchone()[0]
    return asked >= _state(c, PERSON_KEY, AI.per_person_limit)


# ---------- the step in a run ----------

def _question(c: Any, contact_id: str, event: dict) -> tuple[int | None, str]:
    """The person's last message or comment, with its id. A pressed button or a file is not something they wrote."""
    row = c.execute(
        "SELECT m.id, m.text FROM messages m JOIN threads t ON t.id=m.thread_id "
        "WHERE t.contact_id=? AND m.direction='in' "
        "AND COALESCE(json_extract(m.payload, '$.type'), '')<>'press' AND (m.text<>'' OR m.media IS NULL) "
        "ORDER BY m.id DESC LIMIT 1",
        (contact_id,)).fetchone()
    return (row["id"], row["text"].strip()) if row else (None, (event.get("text") or "").strip())


def _taken(c: Any, contact_id: str, run_id: int, message_id: int | None) -> bool:
    """Another run has asked about this very message, or asks now. One that was cancelled during the call has not."""
    return c.execute("SELECT 1 FROM jobs j JOIN flow_runs r ON r.id=j.run_id WHERE j.contact_id=? AND j.kind=? "
                     "AND j.run_id<>? AND json_extract(j.params, '$.message_id')=? AND (j.status='done' "
                     "OR (j.status IN ('pending','sending') AND r.state<>'cancelled'))",
                     (contact_id, KIND, run_id, message_id)).fetchone() is not None


def _window_closed(c: Any, contact_id: str, now: float) -> bool:
    row = c.execute("SELECT last_user_action_at FROM contacts WHERE igsid=?", (contact_id,)).fetchone()
    return row is None or now >= (row[0] or 0) + dm_window(c)


def _supersede(c: Any, contact_id: str, run_id: int, *, now: float) -> None:
    """The person wrote again and a newer run asks about that message: the older one would answer it a second time."""
    for row in c.execute("SELECT r.id, r.data, j.id AS job_id FROM flow_runs r JOIN jobs j ON j.run_id=r.id "
                         "WHERE r.contact_id=? AND r.state='waiting' AND r.id<>? AND j.kind=? "
                         "AND j.status IN ('pending','sending')", (contact_id, run_id, KIND)).fetchall():
        data = inbox._load_run_data(row["data"])
        if data.pop("_action_job", None) == row["job_id"]:
            _cancel(c, row["id"], data, SUPERSEDED, now=now)
            c.execute("UPDATE jobs SET status='cancelled', updated_at=? WHERE id=? AND status='pending'",
                      (now, row["job_id"]))
    # the model has answered the older run, and its next step has not used the answer yet
    for row in c.execute("SELECT id, data FROM flow_runs WHERE contact_id=? AND state='running' AND id<>?",
                         (contact_id, run_id)).fetchall():
        data = inbox._load_run_data(row["data"])
        if data.pop("_ai", None):
            _cancel(c, row["id"], data, SUPERSEDED, now=now)


def _cancel(c: Any, run_id: int, data: dict, error: str, *, now: float) -> None:
    data.pop(inbox._TAKEOVER_KEY, None)
    c.execute("UPDATE flow_runs SET state='cancelled', error=?, data=?, next_due_at=NULL, updated_at=? WHERE id=?",
              (error, inbox._dump_run_data(data), now, run_id))


def visit(c: Any, run_id: int, contact_id: str, node: dict, steps: int, data: dict, *,
          now: float) -> dict | None:
    """What came out of this visit: `{exit, text, ai_note, asked_at}`. None: the run waits for the model,
    or was ended here."""
    kept = data.pop("_ai", None)
    text, noted = "", False
    if kept and kept["step"] == steps:
        if _person_wrote(c, contact_id, kept["asked_at"]):
            _cancel(c, run_id, data, DROPPED, now=now)
            return None
        out = kept["exit"]
        if out == "answered" and _window_closed(c, contact_id, now):
            out = "failed"
            c.execute("UPDATE jobs SET result=? WHERE id=?", (WINDOW_CLOSED, kept.get("job")))
        elif out == "answered":
            text, noted = _with_notice(c, contact_id, kept["text"])
            if len(text.encode("utf-8")) > TEXT_PLAIN_BYTES:       # the line became longer during the call
                out = "unsure"
    else:
        message_id, question = _question(c, contact_id, data.get("event") or {})
        if not question:
            out = "unsure"
        elif not _state(c, READY_KEY, False) or _window_closed(c, contact_id, now):
            out = "failed"
        elif _taken(c, contact_id, run_id, message_id):
            _cancel(c, run_id, data, SUPERSEDED, now=now)
            return None
        elif _person_limit_reached(c, contact_id, now):
            out = "failed"
            refused = enqueue(c, KIND, contact_id=contact_id, run_id=run_id, due_at=now, now=now,
                              dedupe_key=f"run:{run_id}:ai:{steps}", params={"message_id": message_id})
            # never asked: the row only says why
            c.execute("UPDATE jobs SET status='cancelled', result=? WHERE id=?", (PERSON_LIMIT, refused))
        else:
            _supersede(c, contact_id, run_id, now=now)
            data["_action_job"] = enqueue(
                c, KIND, contact_id=contact_id, run_id=run_id, due_at=now, now=now,
                dedupe_key=f"run:{run_id}:ai:{steps}",
                params={"question": question, "instructions": node.get("instructions", ""), "message_id": message_id})
            _suspend(c, run_id, data, now=now)
            return None
    if out != "answered" and not node.get(out):
        _call_person(c, contact_id, now=now)
    return {"exit": out, "text": text, "ai_note": noted, "asked_at": kept["asked_at"] if kept else None}


def _call_person(c: Any, contact_id: str, *, now: float) -> None:
    """The flow has no way on from here: the conversation waits for a person, and the owner hears about it."""
    # an untaken message is what asks for a reply: see inbox._NEEDS_REPLY_SQL
    c.execute("UPDATE messages SET payload='{}' WHERE id=(SELECT m.id FROM messages m "
              "JOIN threads t ON t.id=m.thread_id WHERE t.contact_id=? AND m.direction='in' "
              "AND COALESCE(json_extract(m.payload, '$.type'), '')<>'comment' "
              "ORDER BY m.id DESC LIMIT 1) AND COALESCE(json_extract(payload, '$.type'), '')<>'unsent'", (contact_id,))
    alerts.emit(c, "ai_needs_person", now=now, contact_id=contact_id)


# ---------- the job ----------

def _person_wrote(c: Any, contact_id: str, since: float) -> bool:
    """Somebody of the business answered by hand."""
    return c.execute("SELECT 1 FROM messages m JOIN threads t ON t.id=m.thread_id WHERE t.contact_id=? "
                     "AND m.author_type='agent' AND m.created_at>=?", (contact_id, since)).fetchone() is not None


def stale(c: Any, job: Any) -> bool:
    """Whether this queued message is an answer of the model, and somebody has answered by hand since the question."""
    if job["kind"] != "send_dm" or job["run_id"] is None:
        return False
    try:
        asked_at = json.loads(job["params"]).get("ai_asked_at")
    except (AttributeError, TypeError, ValueError):
        return False                                        # the send itself refuses such params
    return asked_at is not None and _person_wrote(c, job["contact_id"], asked_at)


def _taken_back(c: Any, job: Any) -> bool:
    return c.execute("SELECT 1 FROM messages WHERE id=json_extract(?, '$.message_id') "
                     "AND json_extract(payload, '$.type')='unsent'", (job["params"],)).fetchone() is not None


def _unwanted(c: Any, job: Any, run: Any, *, now: float) -> bool:
    """STOP, a pause, an answer by hand or the question taken back: nothing automatic may follow it."""
    contact_id = run["contact_id"]
    return (_taken_back(c, job) or opted_out(c, contact_id) or run["state"] == "paused" or inbox.is_paused(c, contact_id, now=now)
            or _person_wrote(c, contact_id, job["created_at"]))


def _waiting(c: Any, job: Any, *, now: float) -> tuple[Any, dict] | None:
    """The run that still waits for this job, with its data. One that must not get the answer any more is ended."""
    run = c.execute("SELECT * FROM flow_runs WHERE id=?", (job["run_id"],)).fetchone()
    if run is None or run["state"] not in ("waiting", "paused"):
        return None
    data = inbox._load_run_data(run["data"])
    if data.pop("_action_job", None) != job["id"]:
        return None
    if _unwanted(c, job, run, now=now):
        _cancel(c, run["id"], data, DROPPED, now=now)
        return None
    return run, data


def _close(c: Any, job_id: int, status: str, result: str | None, now: float) -> None:
    c.execute("UPDATE jobs SET status=?, result=?, updated_at=? WHERE id=? AND status='sending'",
              (status, result, now, job_id))


def begin(c: Any, job_id: int, *, now: float) -> bool:
    """Whether the model has to be asked for this job at all."""
    job = c.execute("SELECT * FROM jobs WHERE id=? AND status='sending'", (job_id,)).fetchone()
    if job is not None and _waiting(c, job, now=now) is not None:
        if not _window_closed(c, job["contact_id"], now):
            return True
        complete(c, job_id, Reply("failed", reason=WINDOW_CLOSED), now=now)     # the answer could not be sent
    _close(c, job_id, "cancelled", None, now)
    return False


def complete(c: Any, job_id: int, reply: Reply, *, now: float) -> None:
    """Hand the outcome to the waiting run. The row is read again: during the call the person may have been erased."""
    job = c.execute("SELECT * FROM jobs WHERE id=? AND status='sending'", (job_id,)).fetchone()
    if job is None:
        return
    waiting = _waiting(c, job, now=now)
    if waiting is None:
        return _close(c, job_id, "cancelled", None, now)
    run, data = waiting
    data["_ai"] = {"step": run["steps"], "exit": reply.exit, "text": reply.text, "asked_at": job["created_at"],
                   "job": job_id}
    state = _resume(c, job, run, data, now=now)
    c.execute("UPDATE flow_runs SET state=?, data=?, updated_at=? WHERE id=?",
              (state, inbox._dump_run_data(data), now, run["id"]))
    _close(c, job_id, "done", reply.reason or None, now)


def recover(c: Any, *, now: float) -> None:
    """After a restart during a call: ask once more, then give up and leave through `failed`."""
    for job in c.execute("SELECT id, attempts FROM jobs WHERE status='sending' AND kind=?", (KIND,)).fetchall():
        if job["attempts"] >= MAX_ATTEMPTS:
            complete(c, job["id"], Reply("failed", reason="restart"), now=now)
        elif begin(c, job["id"], now=now):
            c.execute("UPDATE jobs SET status='pending', updated_at=? WHERE id=?", (now, job["id"]))


class _Unwanted(Exception):
    """The job was ended while its texts were looked up: the question must not leave."""


class Answers:
    """The model with the owner's texts, for the worker and for the box in the panel where the owner tries it."""

    def __init__(self, db: Store, model: Model, *, clock: Callable[[], float] = time.time):
        self.db = db
        self.model = model
        self.clock = clock
        self.busy = False                                   # only the worker's thread reads and writes it
        self._thread: threading.Thread | None = None
        self._done: queue.SimpleQueue[tuple[int, Reply]] = queue.SimpleQueue()

    def ask(self, question: str, instructions: str = "", *, job_id: int | None = None) -> Reply:
        def spend() -> bool:
            """The last moment before the call: the person may have been erased or have written STOP by now."""
            now = self.clock()
            with self.db.tx() as c:
                wanted = job_id is None or begin(c, job_id, now=now)
                allowed = wanted and _spend(c, self.model.settings.daily_limit, now)
            if not wanted:
                raise _Unwanted
            return allowed

        with self.db.tx() as c:
            reserve = _notice_bytes(c)
        pieces = knowledge.search(knowledge.list_texts(self.db), question)
        return self.model.ask(question, pieces, instructions=instructions, reserve=reserve, spend=spend)

    def start(self, job: Any, wake: Callable[[], None]) -> None:
        """Ask in the background. The jobs table is the queue: the worker takes no other AI job while this one runs."""
        def work() -> None:
            try:
                params = json.loads(job["params"])
                reply = self.ask(params["question"], params["instructions"], job_id=job["id"])
            except _Unwanted:
                reply = Reply("failed")                     # the job is closed: `settle` only frees the queue
            except Exception as exc:                        # the type only: a text may quote the question
                log.error("AI answer failed: %s", type(exc).__name__)
                reply = Reply("failed", reason="internal_error")
            if reply.reason == STOPPED:                     # the job stays in flight: the next start asks again
                return
            self._done.put((job["id"], reply))
            wake()

        self.busy = True
        try:
            thread = threading.Thread(target=work, name="ai-answer", daemon=True)
            thread.start()
            self._thread = thread
        except RuntimeError as exc:                         # no more threads: `settle` closes the job as usual
            log.error("AI answer failed: %s", type(exc).__name__)
            self._done.put((job["id"], Reply("failed", reason="internal_error")))

    def stop(self) -> None:
        """End the calls in progress, the one from the panel too. Safe from any thread."""
        self.model.stop()

    def join(self) -> None:
        """Wait until the background call no longer touches the database. After `stop` and the worker's thread."""
        if self._thread is not None:
            self._thread.join()

    def settle(self) -> bool:
        """Write down the answer that has come back. True when there was one."""
        try:
            job_id, reply = self._done.get_nowait()
        except queue.Empty:
            return False
        self.busy = False
        try:
            with self.db.tx() as c:
                complete(c, job_id, reply, now=self.clock())
        except sqlite3.Error:                               # a full disk or a lock: the next tick tries again
            self._done.put((job_id, reply))
            raise
        return True
