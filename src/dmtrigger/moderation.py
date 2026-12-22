"""Spam under posts: comments with one of the owner's stop words are hidden, never deleted.

Mode ``dry`` only writes down what it would hide, ``on`` hides through the job queue. A comment that asks for something
the bot answers is never touched. Words match as whole words with the normalization of the code words; typos do not
count, because a false hit hides an innocent person.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Callable
from uuid import uuid4

from . import next_media
from .delivery import enqueue
from .events import Comment
from .matching import MAX_TEXT, find, find_home, normalize
from .store import Store
from .triggers import _POSITIVE_GROUPS, matches_trigger

KIND = "hide_comment"
STATE_KEY = "moderation"
MODES = ("off", "dry", "on")
STATES = ("would_hide", "queued", "hidden", "failed", "restored", "ignored")
ACTIONS = ("hide", "restore", "ignore")
MAX_WORDS = 200
WORD_MIN, WORD_MAX = 2, 60
_DEFAULT = {"mode": "off", "words": [], "links": False}

# A link: http(s)://, www., an address with a path (t.me/shop) or a bare address in one of the common zones. Mail
# addresses, dotted usernames after @ and a missing space after a full stop are not links.
_LINK = re.compile(r"https?://\S|(?<![\w.@-])(?:www\.\w|(?:[\w-]+\.)+(?:[a-z]{2,24}/[\w@+?]|"
                   r"(?:com|org|ru|рф|info|biz|xyz)(?![\w-])))", re.I)
# An invitation to another messenger: its name right before a @username ("telegram: @shop"). A username alone is a
# person calling a friend.
_HANDLE = re.compile(r"(?<!\w)(?:telegram|телеграм\w{0,2}|телег[аеу]|tg|тг|whats?app|в[ао]т?сап\w?)"
                     r"\s*[:–—-]?\s*@([\w.]{3,})", re.I)


class ModerationError(ValueError):
    def __init__(self, message: str, *, status: int = 422, code: str = "invalid_moderation", path: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = [] if path is None else [{"path": path, "message": message}]


# ---- settings ----
def _settings(c: sqlite3.Connection) -> dict[str, Any]:
    row = c.execute("SELECT value FROM account_state WHERE key=?", (STATE_KEY,)).fetchone()
    return {**_DEFAULT, **(json.loads(row[0]) if row else {})}


def _check_settings(payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.keys() != _DEFAULT.keys():
        raise ModerationError("expected an object with mode, words and links", path="")
    if payload["mode"] not in MODES:
        raise ModerationError(f"mode must be one of {', '.join(MODES)}", path="/mode")
    if not isinstance(payload["links"], bool):
        raise ModerationError("links must be true or false", path="/links")
    if not isinstance(payload["words"], list):
        raise ModerationError("words must be a list", path="/words")
    words: dict[str, str] = {}
    for i, value in enumerate(payload["words"]):
        path = f"/words/{i}"
        if not isinstance(value, str) or not value.isprintable():
            raise ModerationError("a word must be a string of printable characters", path=path)
        word = " ".join(value.split())
        if not WORD_MIN <= len(word) <= WORD_MAX:
            raise ModerationError(f"a word must be {WORD_MIN} to {WORD_MAX} characters", path=path)
        norm = normalize(word)
        if len(norm.replace(" ", "")) < 2:
            raise ModerationError("a word needs at least two letters or digits", path=path)
        words.setdefault(norm, word)
    if len(words) > MAX_WORDS:
        raise ModerationError(f"at most {MAX_WORDS} words are allowed", path="/words")
    return {"mode": payload["mode"], "words": list(words.values()), "links": payload["links"]}


def view(db: Store) -> dict[str, Any]:
    counts = {row["state"]: row["n"] for row in
              db.q("SELECT state, COUNT(*) n FROM hidden_comments WHERE text<>'' GROUP BY state")}
    return {**_DEFAULT, **db.get_state(STATE_KEY, {}), "counts": {state: counts.get(state, 0) for state in STATES}}


def save(db: Store, payload: object, *, now: float) -> None:
    settings = _check_settings(payload)
    with db.tx() as c:
        Store.set_state(c, STATE_KEY, settings)
        for job in c.execute("SELECT j.* FROM hidden_comments h JOIN jobs j ON j.id=h.job_id "
                             "WHERE h.state='queued' AND j.status='pending'").fetchall():
            reason = unwanted(c, job)
            if reason is not None:
                _cancel(c, job["id"], reason, now)


# ---- finding ----
def match(text: str, settings: dict[str, Any], *, own: str = "") -> str | None:
    """Why the comment counts as spam: ``word:<the stop word>``, ``link``, or None."""
    hay = f" {normalize(text)} "
    for word in settings["words"]:
        if f" {normalize(word)} " in hay:
            return "word:" + word
    if settings["links"]:
        text = text[:MAX_TEXT]
        if _LINK.search(text) or any(m[1].rstrip(".").lower() != own.lower() for m in _HANDLE.finditer(text)):
            return "link"
    return None


def _reason(c: sqlite3.Connection, text: str, own: str) -> str | None:
    """`match` by the present settings, the same for a new comment, a waiting job and a cancelled one."""
    return match(text, _settings(c), own=own)


def consider(c: sqlite3.Connection, e: Comment, *, at: float, now: float, own: str) -> str | None:
    """Why a comment the bot did not answer has to be written down as spam. Nothing is written here."""
    if _settings(c)["mode"] == "off" or (own and e.username == own):
        return None
    reason = _reason(c, e.text, own)
    if (reason is None or c.execute("SELECT 1 FROM hidden_comments WHERE comment_id=?", (e.comment_id,)).fetchone()
            or _answered(c, e, at)):
        return None
    return reason


def _answered(c: sqlite3.Connection, e: Comment, at: float) -> bool:
    """The bot answered the comment, or it names something the bot answers: never spam, whatever else it says."""
    if c.execute("SELECT 1 FROM comment_claims WHERE comment_id=:id UNION ALL SELECT 1 FROM flow_runs "
                 "WHERE source_event_id='comment:' || :id LIMIT 1", {"id": e.comment_id}).fetchone():
        return True
    aliases = dict(c.execute("SELECT a.alias, a.word_id FROM aliases a JOIN words w ON w.id=a.word_id "
                             "WHERE w.active=1").fetchall())
    home = {row[0] for row in c.execute("SELECT word_id FROM word_media WHERE media_id=:id UNION "
                                        "SELECT word_id FROM media_home WHERE media_id=:id", {"id": e.media_id})}
    return bool(find(e.text, aliases) or find_home(e.text, {a: w for a, w in aliases.items() if w in home})
                or _names_a_flow(c, e, at))


def _names_a_flow(c: sqlite3.Connection, e: Comment, at: float) -> bool:
    """The word of a running flow, also when the flow did not start, for example because the person had it already."""
    event = {"type": "comment", "contact_id": e.igsid, "media_id": e.media_id, "text": e.text, "at": at}
    for flow_id, spec in c.execute("SELECT d.id, v.spec FROM flow_defs d JOIN flow_versions v ON v.flow_id=d.id "
                             "AND v.version=d.active_version WHERE d.deleted_at IS NULL"):
        for trigger in json.loads(spec).get("triggers", []):
            wanted = trigger.get("match") or {}
            post = next_media.bound(c, flow_id, trigger["id"], at) if wanted.get("next_media") else None
            if (any(wanted.get(group) for group in _POSITIVE_GROUPS)
                    and matches_trigger(trigger, event, next_media=post)):
                return True
    return False


def record(c: sqlite3.Connection, e: Comment, reason: str, *, at: float, now: float, own: str) -> None:
    """Write the comment down and, in mode ``on``, queue the call. The contact has to exist."""
    text = e.text[:MAX_TEXT].encode("utf-8", "replace").decode()
    row_id = c.execute("INSERT INTO hidden_comments (comment_id, contact_id, media_id, text, reason, state, "
                       "created_at) VALUES (?, ?, ?, ?, ?, 'would_hide', ?)",
                       (e.comment_id, e.igsid, e.media_id, text, reason, now)).lastrowid
    if _settings(c)["mode"] == "on":
        _queue(c, row_id, now=now, at=at, own=own)


# ---- the queue ----
def _queue(c: sqlite3.Connection, row_id: int, *, now: float, **params: Any) -> None:
    row = c.execute("SELECT comment_id, contact_id FROM hidden_comments WHERE id=?", (row_id,)).fetchone()
    job_id = enqueue(c, KIND, contact_id=row["contact_id"], dedupe_key=f"{KIND}:{row['comment_id']}:{uuid4().hex}",
                     due_at=now, now=now, params={"comment_id": row["comment_id"], **params})
    c.execute("UPDATE hidden_comments SET state='queued', job_id=?, decided_at=? WHERE id=?", (job_id, now, row_id))


def _found(row: sqlite3.Row, params: dict[str, Any]) -> tuple[Comment, float]:
    at = params.get("at", row["created_at"])
    return Comment(row["comment_id"], row["contact_id"], None, row["media_id"], row["text"], at), at


def unwanted(c: sqlite3.Connection, job, undecided: Callable[[Comment, float], bool] | None = None) -> str | None:
    """Why a waiting job must not run any more. What the owner asked for by hand stays wanted.

    ``undecided``: whether nobody can say yet if the comment gets an answer; asked right before the call."""
    row = c.execute("SELECT * FROM hidden_comments WHERE job_id=? AND state='queued'", (job["id"],)).fetchone()
    if row is None:
        return "comment is gone"
    params = json.loads(job["params"])
    if params.get("manual"):
        return None
    if _settings(c)["mode"] != "on":
        return "hiding is off"
    if not _reason(c, row["text"], params.get("own", "")):
        return "word removed"
    e, at = _found(row, params)
    if _answered(c, e, at):
        return "answered"
    if undecided and (undecided(e, at) or c.execute(
            "SELECT 1 FROM held_comments WHERE comment_id=? AND state IS NULL", (e.comment_id,)).fetchone()):
        return "not decided yet"
    return None


def _cancel(c: sqlite3.Connection, job_id: int, reason: str, now: float) -> None:
    c.execute("UPDATE jobs SET status='cancelled', result=?, updated_at=? WHERE id=? AND status='pending'",
              (reason, now, job_id))
    settle_job(c, job_id, "cancelled")


def settle_job(c: sqlite3.Connection, job_id: int, status: str) -> None:
    """Keep the comment in step with its job; called for every job that ends."""
    if status in ("pending", "sending"):
        return
    row = c.execute("SELECT h.*, j.params, j.updated_at FROM hidden_comments h JOIN jobs j ON j.id=h.job_id "
                    "WHERE h.job_id=? AND h.state='queued'", (job_id,)).fetchone()
    if row is None:
        return
    params = json.loads(row["params"])
    hide = params.get("hidden", True)
    if status == "done":
        state = "hidden" if hide else "restored"
    elif not hide:
        state = "hidden"
    elif status != "cancelled":
        state = "failed"
    else:                                        # not spam any more, or the owner decides
        spam = _reason(c, row["text"], params.get("own", "")) and not _answered(c, *_found(row, params))
        state = "would_hide" if spam else "ignored"
    c.execute("UPDATE hidden_comments SET state=?, decided_at=? WHERE id=?", (state, row["updated_at"], row["id"]))


# ---- what was found ----
_SELECT = ("SELECT h.*, p.username, p.first_name, j.status AS job_status, "
           "CASE WHEN json_valid(j.params) THEN json_extract(j.params, '$.hidden') END AS job_hidden "
           "FROM hidden_comments h LEFT JOIN contacts p ON p.igsid=h.contact_id LEFT JOIN jobs j ON j.id=h.job_id ")


def _shape(row: sqlite3.Row) -> dict[str, Any]:
    kind, _, word = row["reason"].partition(":")
    return {
        "comment_id": row["comment_id"],
        "contact": {"id": row["contact_id"], "username": row["username"], "first_name": row["first_name"]},
        "media_id": row["media_id"], "text": row["text"], "reason": kind, "word": word or None, "state": row["state"],
        "waiting_for": None if row["state"] != "queued" else "restore" if row["job_hidden"] == 0 else "hide",
        "restore_failed": row["state"] == "hidden" and row["job_hidden"] == 0,
        "created_at": row["created_at"], "decided_at": row["decided_at"],
    }


def list_comments(db: Store, *, state: str | None = None, limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    if state is not None and state not in STATES:
        raise ModerationError(f"state must be one of {', '.join(STATES)}", code="invalid_query")
    where, args = "h.text<>''" + (" AND h.state=?" if state else ""), (state,) if state else ()
    total = db.q1(f"SELECT COUNT(*) n FROM hidden_comments h WHERE {where}", args)["n"]
    rows = db.q(f"{_SELECT} WHERE {where} ORDER BY h.id DESC LIMIT ? OFFSET ?", (*args, limit, offset))
    return [_shape(row) for row in rows], total


def decide(db: Store, comment_id: str, action: object, *, now: float) -> dict[str, Any]:
    """The owner decides about one comment. Asking twice for the same thing changes nothing."""
    if action not in ACTIONS:
        raise ModerationError(f"action must be one of {', '.join(ACTIONS)}", path="/action")
    with db.tx() as c:
        row = c.execute(_SELECT + "WHERE h.comment_id=? AND h.text<>''", (comment_id,)).fetchone()
        if row is None:
            raise ModerationError("comment not found", status=404, code="not_found")
        state, waiting = row["state"], _shape(row)["waiting_for"]
        if action == "hide" and state in ("would_hide", "failed", "restored", "ignored"):
            _queue(c, row["id"], now=now, manual=True)
        elif action == "restore" and state == "hidden":
            _queue(c, row["id"], now=now, manual=True, hidden=False)
        elif action == "ignore" and (state in ("would_hide", "failed")
                                     or waiting == "hide" and row["job_status"] == "pending"):
            if waiting:
                _cancel(c, row["job_id"], "not spam", now)
            c.execute("UPDATE hidden_comments SET state='ignored', decided_at=? WHERE id=?", (now, row["id"]))
        elif (action, state) not in (("hide", "hidden"), ("restore", "restored"), ("ignore", "ignored")) \
                and waiting != action:
            raise ModerationError("this is not possible in the present state of the comment", status=409,
                                  code="conflict")
        return _shape(c.execute(_SELECT + "WHERE h.id=?", (row["id"],)).fetchone())
