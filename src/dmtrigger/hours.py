"""Working hours of the account: a time zone and up to three intervals for every weekday.

The hours are compared with the wall clock of the zone, so a change to summer time needs no code of its own. They hold
no data about people, so erasing a person or changing the account keeps them.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .flow_spec import ValidationError, _exact_fields
from .store import Store

STATE_KEY = "working_hours"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")          # in the order of datetime.weekday()
INTERVALS_MAX = 3
DAY_MIN = 24 * 60
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_ZONE = re.compile(r"[A-Za-z0-9_+-]{1,40}(?:/[A-Za-z0-9_+-]{1,40}){0,3}")


def _zone(name: object) -> ZoneInfo | None:
    """None for a name that is not a time zone, and for one this server has no data about."""
    if not isinstance(name, str) or not _ZONE.fullmatch(name):
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _minutes(time: str) -> int:
    return int(time[:2]) * 60 + int(time[3:])


def _span(interval: list[str]) -> tuple[int, int]:
    """Minutes from the midnight the interval's day begins with; an end past 1440 is in the next day."""
    start, end = map(_minutes, interval)
    return start, end if end > start else end + DAY_MIN


def _check_day(errs: list, path: str, intervals: object) -> list[list[str]]:
    if not isinstance(intervals, list) or len(intervals) > INTERVALS_MAX:
        errs.append((path, f"array of at most {INTERVALS_MAX} intervals required"))
        return []
    good = []
    for index, item in enumerate(intervals):
        where = f"{path}/{index}"
        if not isinstance(item, list) or len(item) != 2 or not all(isinstance(time, str) for time in item):
            errs.append((where, 'an interval is ["10:00", "20:00"]'))
        elif not _TIME.fullmatch(item[0]):
            errs.append((f"{where}/0", "start must be a time from 00:00 to 23:59"))
        elif item[1] != "24:00" and not _TIME.fullmatch(item[1]):
            errs.append((f"{where}/1", "end must be a time from 00:00 to 24:00"))
        elif item[0] == item[1]:
            errs.append((where, "start and end must differ; the whole day is 00:00 to 24:00"))
        else:
            good.append((_span(item), where, list(item)))
    good.sort(key=lambda entry: entry[0])
    for (before, _, _), (after, where, _) in zip(good, good[1:]):
        if after[0] < before[1]:
            errs.append((where, "intervals of one day must not overlap"))
    return [item for _, _, item in good]


def parse(body: object) -> dict[str, Any]:
    """The schedule in its stored form: all seven days, intervals in order. Raises ValidationError."""
    if not isinstance(body, dict):
        raise ValidationError([("", "expected an object")])
    errs: list[tuple[str, str]] = []
    _exact_fields(errs, "", body, ("timezone", "days"))
    if "timezone" in body and _zone(body["timezone"]) is None:
        errs.append(("/timezone", "unknown time zone, or this server has no data about it"))
    given = body.get("days", {})
    days: dict[str, list[list[str]]] = {}
    if isinstance(given, dict):
        _exact_fields(errs, "/days", given, (), DAYS)
        days = {day: _check_day(errs, f"/days/{day}", given.get(day, [])) for day in DAYS}
    else:
        errs.append(("/days", "expected an object"))
    if errs:
        raise ValidationError(errs)
    return {"timezone": body["timezone"], "days": days}


def is_open(schedule: dict[str, Any], epoch: float) -> bool:
    """Whether a parsed schedule is open at that moment."""
    local = datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(ZoneInfo(schedule["timezone"]))
    minute = local.hour * 60 + local.minute
    today, yesterday = DAYS[local.weekday()], DAYS[local.weekday() - 1]
    return any(start <= at < end for day, at in ((today, minute), (yesterday, minute + DAY_MIN))
               for start, end in map(_span, schedule["days"][day]))


def open_at(schedule: dict[str, Any] | None, epoch: float) -> bool | None:
    """Like `is_open`; None without a schedule, and when the server has lost the data about its time zone."""
    if schedule is None or _zone(schedule["timezone"]) is None:
        return None
    try:
        return is_open(schedule, epoch)
    except (OverflowError, OSError, ValueError):                    # outside the years a date can hold
        return None


def account_context(is_open_now: bool | None) -> dict[str, bool]:
    """The `account` part of a condition's context. Unknown leaves the path missing: every predicate is false."""
    return {} if is_open_now is None else {"is_open": is_open_now}


def load(c: Any) -> dict[str, Any] | None:
    row = c.execute("SELECT value FROM account_state WHERE key = ?", (STATE_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def view(db: Store, *, now: float) -> dict[str, Any] | None:
    schedule = db.get_state(STATE_KEY)
    return schedule and {**schedule, "open_now": open_at(schedule, now)}


def save(db: Store, body: object) -> None:
    schedule = parse(body)
    with db.tx() as c:
        Store.set_state(c, STATE_KEY, schedule)


def delete(db: Store) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM account_state WHERE key = ?", (STATE_KEY,)).rowcount > 0
