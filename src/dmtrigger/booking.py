"""Booking a time: the services of the account, their free times and the bookings of people.

A service is the unit that can be taken: two bookings of one service never overlap above its number of seats, two
services know nothing about each other. Free times are the wall clock of the owner's zone, bookings are Unix time.

`step` is one turn of the `booking` node. It is pure and works on a `Desk`, so the simulator and a live run give the
same answer. A live run loads the desk and stores the booking in one `store.tx()`: nobody else can take the place in
between.
"""
from __future__ import annotations

import json
import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from itertools import accumulate
from typing import Any
from zoneinfo import ZoneInfo

from . import alerts, hours
from .analytics import record
from .contacts import ContactError, opted_out
from .delivery import enqueue
from .flow_spec import (_TEMPLATE, BOOKING_TIMEOUT_DEFAULT_S, ID_PATTERN, TEXT_PLAIN_BYTES, ValidationError, _esc,
                        _exact_fields, _is_int, _template_path_ok)
from .render import render_text
from .store import Store
from .window import dm_window

MAX_OPEN = 3                            # bookings of one person that are still ahead
NEW_PER_HOUR = 6                        # bookings people make at one service; at least the seats of one time
MAX_SERVICES = 50
MAX_EXCEPTIONS = 100
MAX_REMINDERS = 3
TITLE_MAX = 60
NOTE_MAX = 500
BLOCK_MAX_S = 31 * 86400
LATEST = 32_503_680_000                 # the year 3000: far enough from the end of what datetime can hold
CHOICES = 13                            # Meta's limit of quick replies
CHOICES_KEY = "channel_choices"         # account_state: the limit of our channel, written by the engine at start
REMINDER_KEY = "booking_reminder:"
SHORT_PATH = "booking.starts_at_text"   # in the texts of a service: the booking the text is about
SUPERSEDED = "booking_superseded"
CHANGED = "booking_changed"             # the run whose answer was about a visit that is cancelled or over by now
TIME_BYTES = 64                         # at most what `time_text` writes
NOT_SENDABLE = "invalid text"           # the result of a job whose text is empty or too long once it is filled in

_NUMBERS = {                            # field: (lowest, highest, default); None: the duration
    "duration": (10, 480, 60), "step": (5, 480, None), "break": (0, 240, 0), "notice": (0, 43_200, 120),
    "days_ahead": (1, 60, 14), "seats": (1, 100, 1)}
_TEXTS = ("confirmed_text", "cancelled_text", "reminder_text")
_FIELDS = (*_NUMBERS, "hours", "exceptions", "confirm", "reminders", *_TEXTS)
_CYRILLIC = re.compile("[\u0400-\u04ff]")
_ACTIVE = re.compile(r"booking\.(" + ID_PATTERN + r")\.active")
_WALL = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")

_DAYS = {"en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), "ru": ("пн", "вт", "ср", "чт", "пт", "сб", "вс")}
_MONTHS = {
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
           "December"),
    "ru": ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября",
           "декабря")}
_CITIES = {                             # the zones a Russian text is likely to name; the others are shown as UTC+3
    "Europe/Kaliningrad": "Калининград", "Europe/Moscow": "Москва", "Europe/Simferopol": "Симферополь",
    "Europe/Volgograd": "Волгоград", "Europe/Saratov": "Саратов", "Europe/Samara": "Самара",
    "Asia/Yekaterinburg": "Екатеринбург", "Asia/Omsk": "Омск", "Asia/Novosibirsk": "Новосибирск", "Asia/Tomsk": "Томск",
    "Asia/Barnaul": "Барнаул", "Asia/Krasnoyarsk": "Красноярск", "Asia/Irkutsk": "Иркутск", "Asia/Yakutsk": "Якутск",
    "Asia/Vladivostok": "Владивосток", "Asia/Magadan": "Магадан", "Asia/Kamchatka": "Камчатка",
    "Europe/Minsk": "Минск", "Europe/Kiev": "Киев", "Europe/Kyiv": "Киев", "Asia/Almaty": "Алматы",
    "Asia/Tashkent": "Ташкент", "Asia/Bishkek": "Бишкек", "Asia/Tbilisi": "Тбилиси", "Asia/Yerevan": "Ереван",
    "Asia/Baku": "Баку", "Europe/Istanbul": "Стамбул", "Asia/Dubai": "Дубай", "Europe/Berlin": "Берлин"}
_WORDS = {
    "en": {"more": "More", "none": "None of these", "back": "Another day", "keep": "Keep", "cancel": "Cancel {}",
           "number": "Cancel {}: {}", "gone": "This time is already taken.",
           "full": "There are already {} open bookings, no more can be added.",
           "zone": "Time zone: {}", "new": "New booking: {}", "wait": "New booking, waiting for your confirmation: {}",
           "left": "A person cancelled a booking: {}", "block": "{}: closed",
           "limit": "Too many new bookings came within an hour. For now people read that nothing is free: {}"},
    "ru": {"more": "Ещё", "none": "Ничего не подходит", "back": "Другой день", "keep": "Оставить",
           "cancel": "Отменить {}", "number": "Отменить {}: {}", "gone": "Это время уже занято.",
           "full": "Открытых записей уже {}, больше добавить нельзя.",
           "zone": "Часовой пояс: {}", "new": "Новая запись: {}", "wait": "Новая запись ждёт подтверждения: {}",
           "left": "Человек отменил запись: {}", "block": "{}: закрыто",
           "limit": "За час пришло слишком много новых записей. Пока люди видят, что свободного времени нет: {}"}}


class BookingError(ValueError):
    def __init__(self, code: str, message: str, *, status: int = 409, path: str | None = None,
                 details: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.code, self.status = code, status
        self.details = details or ([] if path is None else [{"path": path, "message": message}])


def _not_found(what: str) -> BookingError:
    return BookingError("not_found", f"{what} not found", status=404)


# ---------------------------------------------------------------- how a time is written
def language(*texts: object) -> str:
    return "ru" if any(isinstance(text, str) and _CYRILLIC.search(text) for text in texts) else "en"


def _local(at: float, zone: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(at, tz=timezone.utc).astimezone(zone)


def day_text(day: date, lang: str) -> str:
    return f"{_DAYS[lang][day.weekday()]}, {day.day} {_MONTHS[lang][day.month - 1]}"


def place_text(zone: ZoneInfo, at: float, lang: str) -> str:
    """The city of the zone, or its distance from UTC at that moment."""
    name = _CITIES.get(zone.key) if lang == "ru" else None
    if lang == "en" and "/" in zone.key and not zone.key.startswith("Etc/"):
        name = zone.key.rpartition("/")[2].replace("_", " ")
    if name:
        return name
    minutes = int(_local(at, zone).utcoffset().total_seconds()) // 60
    sign, (whole, rest) = "-" if minutes < 0 else "+", divmod(abs(minutes), 60)
    return f"UTC{sign}{whole}" + (f":{rest:02}" if rest else "") if minutes else "UTC"


def time_text(at: float, zone: ZoneInfo, lang: str) -> str:
    local = _local(at, zone)
    return f"{day_text(local.date(), lang)}, {local:%H:%M} ({place_text(zone, at, lang)})"


# ---------------------------------------------------------------- the service
def _line(errs: list, path: str, value: object, most: int) -> str:
    from .inbox import _BIDI_CONTROLS

    # the other format characters stay: emoji of several parts are joined with them
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= most
            or any(unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") or ch in _BIDI_CONTROLS for ch in value)):
        errs.append((path, f"1 to {most} characters in one line required"))
        return ""
    return value.strip()


def _problem(text: object) -> str | None:
    """Why this text cannot be sent. The worker asks the same before every message without a run."""
    from .inbox import _check_reply_text

    try:
        _check_reply_text(text)
    except ContactError as exc:
        return str(exc)
    return None


def _text(errs: list, path: str, value: object) -> str:
    if value == "":
        return ""
    full = value if not isinstance(value, str) else _TEMPLATE.sub(
        lambda match: "0" * TIME_BYTES if match[1] == SHORT_PATH else match[0], value)
    if problem := _problem(full):
        errs.append((path, problem + (" together with the time" if full != value else "")))
        return ""
    for match in _TEMPLATE.finditer(value):
        if match[1] != SHORT_PATH and not _template_path_ok(match[1]):
            errs.append((path, f"unsupported template path {match[1]!r}"))
    return value.strip()


def _date(text: object) -> date | None:
    try:
        day = date.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return day if day is not None and day.isoformat() == text else None     # 2027-W01-1 is a date for Python too


def parse(body: object) -> dict[str, Any]:
    """A service in its stored form, with every field filled in. Raises ValidationError."""
    if not isinstance(body, dict):
        raise ValidationError([("", "expected an object")])
    errs: list[tuple[str, str]] = []
    _exact_fields(errs, "", body, ("title",), _FIELDS)
    out: dict[str, Any] = {"title": _line(errs, "/title", body.get("title"), TITLE_MAX)}
    for key, (low, high, default) in _NUMBERS.items():
        value = body.get(key, out.get("duration") if default is None else default)
        if not _is_int(value) or not low <= value <= high:
            errs.append((f"/{key}", f"a whole number from {low} to {high} required"))
        out[key] = value
    out["hours"] = body.get("hours")                    # None: the working hours of the account
    if out["hours"] is not None:
        try:
            out["hours"] = hours.parse(out["hours"])
        except ValidationError as exc:
            errs += [("/hours" + error["path"], error["message"]) for error in exc.errors]
    given, out["exceptions"] = body.get("exceptions", {}), {}
    if not isinstance(given, dict) or len(given) > MAX_EXCEPTIONS:
        errs.append(("/exceptions", f"an object with at most {MAX_EXCEPTIONS} dates required"))
    else:
        for day, intervals in sorted(given.items(), key=lambda item: str(item[0])):
            if _date(day) is None:
                errs.append(("/exceptions", "a date is written as 2026-12-31"))
            else:
                out["exceptions"][day] = hours._check_day(errs, f"/exceptions/{day}", intervals)
    out["confirm"] = body.get("confirm", False)
    if type(out["confirm"]) is not bool:
        errs.append(("/confirm", "confirm must be true or false"))
    before = body.get("reminders", [])
    if (not isinstance(before, list) or len(before) > MAX_REMINDERS
            or not all(_is_int(minutes) and 5 <= minutes <= 43_200 for minutes in before)):
        errs.append(("/reminders", f"at most {MAX_REMINDERS} whole numbers of minutes from 5 to 43200"))
        before = []
    out["reminders"] = sorted(set(before), reverse=True)
    out |= {key: _text(errs, f"/{key}", body.get(key, "")) for key in _TEXTS}
    if out["reminders"] and not out["reminder_text"]:
        errs.append(("/reminder_text", "a reminder needs its text"))
    if errs:
        raise ValidationError(errs)
    return out


# ---------------------------------------------------------------- free times
@dataclass
class Service:
    id: str
    spec: dict[str, Any]
    schedule: dict[str, Any] | None         # None: the working hours are not set, or the server lost their zone
    visits: list[tuple[int, int]]           # start and end, in order
    blocks: list[tuple[int, int]]

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.schedule["timezone"]) if self.schedule else ZoneInfo("UTC")

    def fits(self, start: int, end: int) -> bool:
        """Whether one more visit finds a seat from its start to the end of the break after it."""
        pause = self.spec["break"] * 60
        end += pause
        if any(a < end and start < b for a, b in self.blocks):
            return False
        first = bisect_left(self.visits, (start - self._longest - pause, 0))
        near = self.visits[first:bisect_left(self.visits, (end, 0))]
        near = [(a, b + pause) for a, b in near if start < b + pause]
        moments = [start, *(a for a, _ in near if a > start)]
        return all(sum(a <= at < b for a, b in near) < self.spec["seats"] for at in moments)

    def __post_init__(self) -> None:
        self._longest = max((b - a for a, b in self.visits), default=0)


def _wall(day: date, minute: int, zone: ZoneInfo) -> datetime:
    return (datetime(day.year, day.month, day.day) + timedelta(minutes=minute)).replace(tzinfo=zone)


def _exists(moment: datetime) -> bool:
    """False for a wall time the clocks jump over in spring. One that comes twice in autumn counts the first time."""
    return moment.astimezone(timezone.utc).astimezone(moment.tzinfo).replace(tzinfo=None) == moment.replace(tzinfo=None)


def _closing(day: date, minute: int, zone: ZoneInfo) -> int:
    """When a window really ends. A wall time that the clocks jump over is the moment of the jump."""
    wall = _wall(day, minute, zone)
    if _exists(wall):
        return int(wall.timestamp())
    low, high = int(wall.replace(fold=1).timestamp()), int(wall.timestamp())
    while low < high:
        middle = (low + high) // 2
        if _local(middle, zone).replace(tzinfo=None) >= wall.replace(tzinfo=None):
            high = middle
        else:
            low = middle + 1
    return low


def free(service: Service, *, now: float) -> dict[str, list[int]]:
    """The free starts by the calendar day they fall on. A window belongs to the day it opens on, also past midnight."""
    if service.schedule is None:
        return {}
    spec, zone, found = service.spec, service.zone, set()
    today, length = _local(now, zone).date(), spec["duration"]
    last, earliest = today + timedelta(days=spec["days_ahead"]), now + spec["notice"] * 60
    for offset in range(-1, spec["days_ahead"] + 1):
        day = today + timedelta(days=offset)
        weekly = service.schedule["days"][hours.DAYS[day.weekday()]]
        for start, end in map(hours._span, spec["exceptions"].get(day.isoformat(), weekly)):
            closes = _closing(day, end, zone)
            for minute in range(start, end, spec["step"]):
                moment = _wall(day, minute, zone)
                at = int(moment.timestamp())
                if (at >= earliest and at + length * 60 <= closes and moment.date() <= last and _exists(moment)
                        and service.fits(at, at + length * 60)):
                    found.add(at)
    out: dict[str, list[int]] = {}
    for at in sorted(found):
        out.setdefault(_local(at, zone).date().isoformat(), []).append(at)
    return out


# ---------------------------------------------------------------- one turn of the node
@dataclass
class Desk:
    """Everything a turn has to know. `mine`: the open bookings of this person, the one this run made first."""
    services: dict[str, Service] = field(default_factory=dict)
    mine: list[dict[str, Any]] = field(default_factory=list)
    choices: int = CHOICES
    ask_owner: bool = False             # nobody knows who this person is: the owner confirms every booking
    crowded: bool = False               # the service of this turn takes no more new bookings for now

    def book(self, service_id: str, start: int, state: str, booking_id: int | None = None) -> None:
        """What a stored booking changes here."""
        if booking_id is None:              # the simulator stores nothing, and its bookings differ all the same
            booking_id = max((row["id"] for row in self.mine), default=0) + 1
        service = self.services[service_id]
        end = start + service.spec["duration"] * 60
        service.visits = sorted([*service.visits, (start, end)])
        service.__post_init__()
        self.mine.insert(0, {"id": booking_id, "service": service_id, "starts_at": start, "ends_at": end,
                             "state": state})

    def drop(self, booking: dict[str, Any]) -> None:
        self.mine.remove(booking)
        service, times = self.services.get(booking["service"]), (booking["starts_at"], booking["ends_at"])
        if service is not None and times in service.visits:
            service.visits.remove(times)

    def ahead(self, now: float) -> list[dict[str, Any]]:
        return [row for row in self.mine if row["ends_at"] > now]


def facts(desk: Desk, now: float, *texts: object) -> dict[str, Any]:
    """`booking.<service>.active` and `booking.<service>.starts_at_text`, which is missing without a booking."""
    # without this a condition on a service that is gone would match neither "is true" nor "is false"
    out: dict[str, Any] = {f"{key}.active": False for text in texts for key in _ACTIVE.findall(str(text))}
    for key, service in desk.services.items():
        row = next((row for row in desk.ahead(now) if row["service"] == key), None)
        out[f"{key}.active"] = row is not None
        if row is not None:
            out[f"{key}.starts_at_text"] = time_text(row["starts_at"], service.zone,
                                                     language(*texts, service.spec["title"]))
    return out


def mentioned(node: object) -> bool:
    return "booking." in str(node)


def _page(rows: list[tuple[str, str]], start: int, extra: tuple[str, str], more: str, kind: str, most: int,
          room: int | None = None) -> list:
    """The choices that fit, then the way out, then `More`, which leads from the last page to the first one.

    `room`: how many rows this page can hold when something else than the number of choices decides."""
    if room is None:
        if len(rows) + 1 <= most:
            return [*rows, extra]
        room = most - 2
    following = rows[start + room] if start + room < len(rows) else rows[0]
    return [*rows[start:start + room], extra, (f"{kind}:{following[0].partition(':')[2]}", more)]


def _message(node_id: str, text: str, choices: list = ()) -> dict[str, Any]:
    from .runtime import RuntimeValidationError

    if len(text.encode("utf-8")) > TEXT_PLAIN_BYTES:
        raise RuntimeValidationError("text_limit_plain", node_id)
    effect = {"type": "message", "delivery": "dm", "text": text, "buttons": []}
    if choices:
        effect["quick_replies"] = [{"id": key, "title": title, "next": node_id} for key, title in choices]
    return effect


def step(node: dict, node_id: str, pick: str, desk: Desk, context: dict, *, now: float) -> dict[str, Any]:
    """What the node does after the press `pick`, which is empty when the run has just arrived.

    `next` and `effects` are those of `runtime.evaluate`. With `book` or `cancel` the caller has to store it in the same
    transaction. A message without choices leads to `next`, one with choices waits for a press at this node.
    """
    from .runtime import RuntimeValidationError, _ctx_for_render

    if context.get("private_reply_pending") is True:
        raise RuntimeValidationError("first_reply", node_id)
    texts = [value for key, value in node.items() if key.endswith("_text")]

    def say(key: str, choices: list = (), *, before: str = "", after: str = "") -> dict[str, Any]:
        about = {**_ctx_for_render(context, now), "booking": facts(desk, now, *texts)}
        text = "\n\n".join(part for part in (before, render_text(node[key], about), after) if part.strip())
        return _message(node_id, text, choices)

    turn = _manage if node.get("manage") else _choose
    return turn(node, node_id, pick, desk, say, _WORDS[language(*texts)], language(*texts), now)


def _choose(node: dict, node_id: str, pick: str, desk: Desk, say: Any, words: dict, lang: str,
            now: float) -> dict[str, Any]:
    kind, _, value = pick.partition(":")
    leave = node.get("none")
    if kind == "none":
        return {"next": leave, "effects": []}
    made = next((row for row in desk.ahead(now) if kind == "made" and row["id"] == int(value)), None)
    if made is not None:                    # the answer about this booking was refused, and the person pressed again
        return {"next": node.get("booked"), "effects": [say(f"{made['state']}_text")],
                "about": (made["id"], made["state"])}
    service = desk.services.get(node["service"])
    if service is None:                     # deleted while the person was choosing
        return {"next": leave, "effects": [say("none_text")]}
    if len(desk.ahead(now)) >= MAX_OPEN:
        return {"next": leave, "effects": [_message(node_id, words["full"].format(MAX_OPEN))]}
    days, zone, gone = free(service, now=now), service.zone, ""
    if kind == "time" and int(value) in days.get(_local(int(value), zone).date().isoformat(), ()):
        if desk.crowded:
            return {"next": leave, "effects": [say("none_text")], "crowded": True}
        state = "pending" if service.spec["confirm"] or desk.ask_owner else "confirmed"
        desk.book(service.id, int(value), state)
        return {"next": node.get("booked"), "effects": [say(f"{state}_text")], "book": (service.id, int(value), state)}
    if kind in ("day", "time", "times"):
        day = value if kind == "day" else _local(int(value), zone).date().isoformat()
        gone = "" if kind != "time" and day in days else words["gone"]
        if day in days:
            times = days[day]
            start = min(bisect_left(times, int(value)), len(times) - 1) if kind == "times" else 0
            rows = _page([(f"time:{at}", f"{_local(at, zone):%H:%M}") for at in times], start,
                         ("days:", words["back"]), words["more"], "times", desk.choices)
            where = day_text(date.fromisoformat(day), lang)
            where = f"{where[0].upper()}{where[1:]}. {words['zone'].format(place_text(zone, times[0], lang))}"
            return {"next": node_id, "effects": [say("time_text", rows, before=gone, after=where)]}
    if not days:
        return {"next": leave, "effects": [say("none_text", before=gone)]}
    names = list(days)
    start = min(bisect_left(names, value), len(names) - 1) if kind == "days" else 0
    titles = [(f"day:{day}", day_text(date.fromisoformat(day), lang)) for day in names]
    rows = _page([(key, title[0].upper() + title[1:]) for key, title in titles], start, ("none", words["none"]),
                 words["more"], "days", desk.choices)
    return {"next": node_id, "effects": [say("day_text", rows, before=gone)]}


def _manage(node: dict, node_id: str, pick: str, desk: Desk, say: Any, words: dict, lang: str,
            now: float) -> dict[str, Any]:
    kind, _, value = pick.partition(":")
    mine = sorted(desk.ahead(now), key=lambda row: (row["starts_at"], row["id"]))
    if kind == "keep":
        return {"next": node.get("booked"), "effects": []}
    if kind == "cancelled":
        return {"next": node.get("none"), "effects": [say("cancelled_text")]}
    if kind == "cancel":
        row = next((row for row in mine if row["id"] == int(value)), None)
        if row is not None:
            desk.drop(row)
            return {"next": node.get("none"), "effects": [say("cancelled_text")], "cancel": row["id"]}
    if not mine:
        return {"next": node.get("none"), "effects": [say("none_text")]}
    lines, rows, several = [], [], len({row["service"] for row in mine}) > 1
    for number, row in enumerate(mine, 1):
        service = desk.services[row["service"]]
        local = _local(row["starts_at"], service.zone)
        short = f"{local:%d.%m}" if lang == "ru" else f"{local.day} {_MONTHS['en'][local.month - 1][:3]}"
        line, title = f"{service.spec['title']}: {time_text(row['starts_at'], service.zone, lang)}", ""
        if several:                         # a title holds 20 characters: too few for the time and the service
            line, title = f"{number}. {line}", words["number"].format(number, short)
        lines.append(line)
        rows.append((f"cancel:{row['id']}", title or words["cancel"].format(f"{short} {local:%H:%M}")))
    left = TEXT_PLAIN_BYTES - len(say("manage_text")["text"].encode("utf-8")) - 2
    sizes = list(accumulate((len(line.encode("utf-8")) + 1 for line in lines), initial=0))

    def fit(first: int) -> int:
        """How many lines from this one on fit below the text."""
        return bisect_right(sizes, sizes[first] + left + 1) - 1 - first

    keep, start, room = ("keep", words["keep"]), 0, None
    if len(rows) > 1 and (len(rows) >= desk.choices or fit(0) < len(rows)):
        start = next((at for at, row in enumerate(mine) if kind == "mine" and row["id"] == int(value)), 0)
        room = max(1, min(desk.choices - 2, fit(start)))
        lines = lines[start:start + room]
    page = _page(rows, start, keep, words["more"], "mine", desk.choices, room)
    return {"next": node_id, "effects": [say("manage_text", page, after="\n".join(lines))]}


# ---------------------------------------------------------------- the database
_OPEN = "state IN ('pending', 'confirmed')"


def _services(c: Any, *, deleted: bool = False) -> dict[str, dict[str, Any]]:
    where = "" if deleted else " WHERE deleted_at IS NULL"
    return {row[0]: json.loads(row[1])
            for row in c.execute(f"SELECT id, spec FROM booking_services{where} ORDER BY created_at, id")}


def _load(c: Any, key: str, spec: dict[str, Any], account: dict[str, Any] | None, *, now: float) -> Service:
    schedule = spec["hours"] or account
    rows = c.execute("SELECT starts_at, ends_at, block FROM bookings WHERE service_id=? AND state<>'cancelled' "
                     "AND ends_at>? ORDER BY starts_at, ends_at", (key, now - 86400)).fetchall()
    return Service(key, spec, schedule if schedule and hours._zone(schedule["timezone"]) else None,
                   [(row[0], row[1]) for row in rows if not row[2]], [(row[0], row[1]) for row in rows if row[2]])


def load_desk(c: Any, contact_id: str | None = None, *, now: float, run_id: int | None = None) -> Desk:
    account = hours.load(c)
    row = c.execute("SELECT value FROM account_state WHERE key=?", (CHOICES_KEY,)).fetchone()
    services = {key: _load(c, key, spec, account, now=now) for key, spec in _services(c).items()}
    mine = [] if contact_id is None else [
        {"id": r[0], "service": r[1], "starts_at": r[2], "ends_at": r[3], "state": r[4]} for r in c.execute(
            f"SELECT id, service_id, starts_at, ends_at, state FROM bookings WHERE contact_id=?1 AND {_OPEN} "
            "ORDER BY ?2 IS NOT NULL AND run_id IS NOT ?2, starts_at, id", (contact_id, run_id)) if r[1] in services]
    return Desk(services, mine, json.loads(row[0]) if row else CHOICES)


def context(c: Any, contact_id: str, *, now: float, text: object = "", run_id: int | None = None) -> dict[str, Any]:
    """The `booking` part of a render or condition context for a live contact."""
    return facts(load_desk(c, contact_id, now=now, run_id=run_id), now, str(text))


def _insert(c: Any, service_id: str, start: int, end: int, state: str, *, now: float, contact_id: str | None = None,
            run_id: int | None = None, block: bool = False, note: str | None = None) -> int:
    return c.execute("INSERT INTO bookings (service_id, contact_id, block, starts_at, ends_at, state, run_id, "
                     "created_at, note) VALUES (?,?,?,?,?,?,?,?,?)",
                     (service_id, contact_id, int(block), start, end, state, run_id, now, note)).lastrowid


def _store(c: Any, contact_id: str, service: Service, start: int, state: str, *, now: float, run_id: int | None) -> int:
    end = start + service.spec["duration"] * 60
    booking_id = _insert(c, service.id, start, end, state, now=now, contact_id=contact_id, run_id=run_id)
    _alert(c, "wait" if state == "pending" else "new", booking_id, contact_id, service, start, now=now)
    if state == "confirmed":
        _remind(c, booking_id, contact_id, service, start, now=now)
    return booking_id


def _alert(c: Any, word: str, booking_id: int, contact_id: str, service: Service, start: int, *, now: float) -> None:
    title = service.spec["title"]
    lang = language(title)
    text = _WORDS[lang][word].format(f"{title}, {time_text(start, service.zone, lang)}")
    record(c, alerts.ALERT_TYPE, at=now, contact_id=contact_id, event_key=f"booking:{booking_id}:{word}",
           meta={"code": alerts.FLOW_NOTIFICATION, "text": text})


def _crowded(c: Any, service: Service, *, now: float) -> bool:
    """Whether people have made too many bookings here within an hour. Those the owner made by hand do not count."""
    made = c.execute("SELECT COUNT(*) FROM bookings WHERE service_id=? AND block=0 AND run_id IS NOT NULL "
                     "AND created_at>?", (service.id, now - 3600)).fetchone()[0]
    return made >= max(NEW_PER_HOUR, service.spec["seats"])


def _render(c: Any, contact_id: str, template: str, service: Service, start: int, *, now: float) -> str:
    from .sequence_delivery import render_text

    when = time_text(start, service.zone, language(template, service.spec["title"]))
    return render_text(c, contact_id, template, now=now, booking={"starts_at_text": when})


def _remind(c: Any, booking_id: int, contact_id: str, service: Service, start: int, *, now: float) -> None:
    """Ordinary messages for later. A job checks the window when it is due, so the window may still open until then."""
    for minutes in service.spec["reminders"]:
        due = start - minutes * 60
        if due > now:
            text = _render(c, contact_id, service.spec["reminder_text"], service, start, now=now)
            job_id = enqueue(c, "send_dm", contact_id=contact_id, due_at=due, deadline_at=start, now=now,
                             dedupe_key=f"{REMINDER_KEY}{booking_id}:{minutes}",
                             params={"text": text, "buttons": [], "author_type": "automation"})
            if _problem(text):              # said now, and not when it would be due
                c.execute("UPDATE jobs SET status='failed', result=? WHERE id=?", (NOT_SENDABLE, job_id))


def is_reminder(job: Any) -> bool:
    return job["kind"] == "send_dm" and (job["dedupe_key"] or "").startswith(REMINDER_KEY)


def reminder_off(c: Any, job: Any) -> bool:
    """Whether the booking of a reminder is no longer confirmed, or the person was erased."""
    booking_id = job["dedupe_key"].split(":")[1]
    return c.execute("SELECT 1 FROM bookings WHERE id=? AND state='confirmed' AND contact_id IS NOT NULL",
                     (booking_id,)).fetchone() is None


def changed(c: Any, job: Any) -> str | None:
    """The state by now of the booking a message speaks of (`params.booking`: its id and state), when it is another one.

    An erased person has no booking any more: "cancelled".
    """
    try:
        booking_id, state = json.loads(job["params"])["booking"]
    except (KeyError, TypeError, ValueError):
        return None
    row = c.execute("SELECT state FROM bookings WHERE id=? AND contact_id IS NOT NULL", (booking_id,)).fetchone()
    found = row[0] if row else "cancelled"
    return found if found != state else None


def _close(c: Any, booking_id: int, *, now: float) -> None:
    c.execute("UPDATE bookings SET state='cancelled', cancelled_at=? WHERE id=?", (now, booking_id))
    pending, key = "SELECT id FROM jobs WHERE status='pending' AND dedupe_key GLOB ?", f"{REMINDER_KEY}{booking_id}:*"
    # a reminder that was refused once is in the conversation already
    c.execute(f"UPDATE messages SET status='cancelled' WHERE status='queued' AND job_id IN ({pending})", (key,))
    c.execute(f"UPDATE jobs SET status='cancelled', updated_at=? WHERE id IN ({pending})", (now, key))


def settle(c: Any, *, now: float) -> None:
    """Visits that are over. One nobody confirmed in time did not take place."""
    c.execute("UPDATE bookings SET state='done' WHERE state='confirmed' AND ends_at<=?", (now,))
    c.execute("UPDATE bookings SET state='cancelled', cancelled_at=ends_at WHERE state='pending' AND ends_at<=?",
              (now,))


# ---------------------------------------------------------------- a live run
def supersede(c: Any, contact_id: str, run_id: int, *, now: float) -> None:
    """A newer run offers times: the buttons of the earlier ones must not book any more, also after a failed message.

    A run that has stored its booking or cancellation offers nothing. It still owes the person the answer and goes on.
    """
    from .questions import _drop_pending

    rows = c.execute("SELECT id, json_extract(data, '$._booking.pick') FROM flow_runs WHERE contact_id=? AND id<>? "
                     "AND state IN ('running','waiting','paused','failed') "
                     "AND json_extract(data, '$._booking') IS NOT NULL", (contact_id, run_id)).fetchall()
    for other, pick in rows:
        if (pick or "").startswith(("made:", "cancelled:")):
            continue
        _drop_pending(c, other, now=now)
        c.execute("UPDATE flow_runs SET state=CASE state WHEN 'failed' THEN state ELSE 'cancelled' END, error=?, "
                  "data=json_remove(data, '$._booking'), updated_at=? WHERE id=?", (SUPERSEDED, now, other))


def live(c: Any, node: dict, node_id: str, data: dict, context: dict, contact_id: str, run_id: int, *,
         now: float) -> dict[str, Any]:
    """`step` for a run, with its booking or cancellation stored. `data["_booking"]` lives until the node is left."""
    # what an earlier visit or a refused message left open; 0, because nobody pressed them (see flow_runs._ask_again)
    c.execute("UPDATE run_buttons SET consumed_at=0 WHERE run_id=? AND node_id=? AND consumed_at IS NULL",
              (run_id, node_id))
    desk = load_desk(c, contact_id, now=now, run_id=run_id)
    kept, service = data.get("_booking", {}), desk.services.get(node.get("service"))
    pick, shown, zone = kept.get("pick", ""), hours._zone(kept.get("zone")), service.zone.key if service else None
    if pick.startswith("time:") and shown and zone and shown.key != zone:
        # the button said another wall clock than this moment has now: once more the times of the chosen day
        pick = f"day:{_local(int(pick[5:]), shown).date().isoformat()}"
    if pick.startswith("time:") and service is not None:
        desk.crowded = _crowded(c, service, now=now)
        # a visitor of the chat on a site: a new one costs a single request
        desk.ask_owner = c.execute("SELECT 1 FROM web_sessions WHERE visitor=?", (contact_id,)).fetchone() is not None
    out = step(node, node_id, pick, desk, context, now=now)
    if "crowded" in out:                    # the owner hears about it once in an hour
        title = service.spec["title"]
        record(c, alerts.ALERT_TYPE, at=now, event_key=f"booking:limit:{service.id}:{int(now // 3600)}",
               meta={"code": alerts.FLOW_NOTIFICATION, "text": _WORDS[language(title)]["limit"].format(title)})
    offers = any("quick_replies" in effect for effect in out["effects"])
    if "_booking" not in data or offers and pick.startswith("made:"):       # its booking is gone, so it offers again
        supersede(c, contact_id, run_id, now=now)
    if "book" in out:
        key, start, state = out["book"]
        booking_id = _store(c, contact_id, desk.services[key], start, state, now=now, run_id=run_id)
        pick, out["about"] = f"made:{booking_id}", (booking_id, state)
    elif "cancel" in out:
        row = c.execute("SELECT service_id, starts_at FROM bookings WHERE id=?", (out["cancel"],)).fetchone()
        _close(c, out["cancel"], now=now)
        _alert(c, "left", out["cancel"], contact_id, desk.services[row[0]], row[1], now=now)
        pick = "cancelled:"
    if "about" in out:
        out["effects"][0]["booking"] = list(out["about"])
    data["_booking"] = {"pick": pick, "zone": zone}
    if not out["effects"]:
        del data["_booking"]
    return out


def time_out(c: Any, run_id: int, *, now: float) -> None:
    """Nobody pressed for too long: the run goes on at `timeout`."""
    from .inbox import _load_run_data, is_paused
    from .questions import _leave

    row = c.execute("SELECT r.*, v.spec FROM flow_runs r JOIN flow_versions v ON v.flow_id=r.flow_id "
                    "AND v.version=r.flow_version WHERE r.id=? AND r.state='waiting'", (run_id,)).fetchone()
    data = _load_run_data(row["data"]) if row else {}
    if ("_booking" not in data or now < data.get("_wait", {}).get("expires_at", float("inf"))
            or opted_out(c, row["contact_id"]) or is_paused(c, row["contact_id"], now=now)):
        return
    data.pop("_booking")
    _leave(c, row, data, json.loads(row["spec"])["nodes"][row["current_node"]].get("timeout"), now=now)


def timeout_s(node: dict) -> int:
    return node.get("timeout_s", BOOKING_TIMEOUT_DEFAULT_S)


# ---------------------------------------------------------------- the owner: services
def _service_shape(c: Any, key: str, spec: dict[str, Any], *, now: float) -> dict[str, Any]:
    account = hours.load(c)
    schedule = spec["hours"] or account
    known = schedule is not None and hours._zone(schedule["timezone"]) is not None
    ahead = c.execute(f"SELECT COUNT(*) FROM bookings WHERE service_id=? AND {_OPEN} AND ends_at>?",
                      (key, now)).fetchone()
    return {"id": key, **spec, "timezone": schedule["timezone"] if known else None, "upcoming": ahead[0]}


def list_services(db: Store, *, now: float) -> list[dict[str, Any]]:
    with db.tx() as c:
        return [_service_shape(c, key, spec, now=now) for key, spec in _services(c).items()]


def create_service(db: Store, body: object, *, now: float) -> dict[str, Any]:
    spec = parse(body)
    with db.tx() as c:
        taken = {row[0] for row in c.execute("SELECT id FROM booking_services")}
        if len(_services(c)) >= MAX_SERVICES:
            raise BookingError("too_many", f"at most {MAX_SERVICES} services are allowed", status=422)
        key = f"service{next(n for n in range(1, len(taken) + 2) if f'service{n}' not in taken)}"
        c.execute("INSERT INTO booking_services (id, spec, created_at) VALUES (?,?,?)", (key, json.dumps(spec), now))
        return _service_shape(c, key, spec, now=now)


def update_service(db: Store, key: str, body: object, *, now: float) -> dict[str, Any]:
    """Bookings that exist keep their time and their reminders."""
    spec = parse(body)
    with db.tx() as c:
        if not c.execute("UPDATE booking_services SET spec=? WHERE id=? AND deleted_at IS NULL",
                         (json.dumps(spec), key)).rowcount:
            raise _not_found("service")
        return _service_shape(c, key, spec, now=now)


def _uses(spec: str, key: str) -> bool:
    return f"booking.{key}." in spec or any(node["type"] == "booking" and node.get("service") == key
                                            for node in json.loads(spec)["nodes"].values())


def delete_service(db: Store, key: str, *, now: float) -> None:
    """The id stays taken, because old bookings and flows name it."""
    with db.tx() as c:
        if key not in _services(c):
            raise _not_found("service")
        if c.execute(f"SELECT 1 FROM bookings WHERE service_id=? AND {_OPEN} AND ends_at>? LIMIT 1",
                     (key, now)).fetchone():
            raise BookingError("in_use", "this service still has bookings ahead")
        flows = [(row[0], row[1]) for row in c.execute(
            "SELECT d.id, d.name, v.spec FROM flow_defs d JOIN flow_versions v ON v.flow_id=d.id "
            "AND v.version=d.active_version WHERE d.deleted_at IS NULL ORDER BY d.name, d.id") if _uses(row[2], key)]
        if flows:
            raise BookingError("used_by_flow", "published flows use this service: "
                               + ", ".join(f'"{name}"' for _, name in flows),
                               details=[{"path": f"/flows/{_esc(flow_id)}", "message": name} for flow_id, name in flows])
        c.execute("UPDATE booking_services SET deleted_at=? WHERE id=?", (now, key))


# ---------------------------------------------------------------- the owner: bookings
_COLUMNS = ("b.id, b.service_id, b.block, b.starts_at, b.ends_at, b.state, b.created_at, b.note, b.run_id, c.igsid, "
            "c.username, c.first_name, c.last_user_action_at, s.spec")
_FROM = ("FROM bookings b JOIN booking_services s ON s.id=b.service_id "
         "LEFT JOIN contacts c ON c.igsid=b.contact_id AND c.deleted_at IS NULL")
_OVER = {"confirmed": "done", "pending": "cancelled"}      # what `settle` makes of a visit that is over
_STATE = ("CASE WHEN b.ends_at>:now THEN b.state WHEN b.state='confirmed' THEN 'done' "
          "WHEN b.state='pending' THEN 'cancelled' ELSE b.state END")
STATES = ("pending", "confirmed", "cancelled", "done")
_JOB_STATES = {"pending": "planned", "sending": "planned", "done": "sent", "unconfirmed": "unconfirmed"}


def _reminders(c: Any, row: Any) -> list[dict[str, Any]]:
    """What happened to each reminder. One the window would close on is not sent unless the person writes before it."""
    closes = (row["last_user_action_at"] or 0) + dm_window(c)
    out = []
    for key, due, status, result in c.execute(
            "SELECT dedupe_key, due_at, status, result FROM jobs WHERE dedupe_key GLOB ? ORDER BY due_at",
            (f"{REMINDER_KEY}{row['id']}:*",)):
        state = _JOB_STATES.get(status, "not_sent")
        if state == "planned" and due >= closes or status == "expired" and "window" in (result or ""):
            state = "window_closed"
        if status == "failed" and result == NOT_SENDABLE:
            state = "not_sendable"
        out.append({"minutes": int(key.rpartition(":")[2]), "at": due, "state": state})
    return out


def _shape(c: Any, row: Any, account: dict[str, Any] | None, now: float) -> dict[str, Any]:
    spec = json.loads(row["spec"])
    schedule = spec["hours"] or account
    contact = None
    if row["igsid"]:
        contact = {"id": row["igsid"], "username": row["username"], "first_name": row["first_name"]}
    state = _OVER.get(row["state"], row["state"]) if row["ends_at"] <= now else row["state"]
    return {"id": row["id"], "service": row["service_id"], "title": spec["title"],
            "timezone": schedule["timezone"] if schedule else "UTC", "kind": "block" if row["block"] else "visit",
            "contact": contact, "starts_at": row["starts_at"], "ends_at": row["ends_at"], "state": state,
            "created_at": row["created_at"], "note": row["note"], "run_id": row["run_id"],
            "reminders": _reminders(c, row) if state != "cancelled" else []}


def _get(c: Any, booking_id: int, now: float) -> dict[str, Any]:
    row = c.execute(f"SELECT {_COLUMNS} {_FROM} WHERE b.id=?", (booking_id,)).fetchone()
    if row is None:
        raise _not_found("booking")
    return _shape(c, row, hours.load(c), now)


def list_bookings(db: Store, *, now: float, since: float, until: float, state: str | None, limit: int,
                  offset: int, service: str | None = None, newest: bool = False) -> tuple[list[dict[str, Any]], int]:
    """Bookings that touch the period, in the order of their time. ``state``: one or several with commas."""
    where = (f"WHERE b.ends_at>:since AND b.starts_at<:until AND (:service IS NULL OR b.service_id=:service) "
             f"AND (:state IS NULL OR instr(','||:state||',', ','||{_STATE}||','))")
    args = {"now": now, "since": since, "until": until, "state": state, "service": service, "limit": limit,
            "offset": offset}
    down = " DESC" if newest else ""
    with db.tx() as c:
        account = hours.load(c)
        rows = c.execute(f"SELECT {_COLUMNS} {_FROM} {where} ORDER BY b.starts_at{down}, b.id{down} "
                         "LIMIT :limit OFFSET :offset", args)
        found = [_shape(c, row, account, now) for row in rows.fetchall()]
        return found, c.execute(f"SELECT COUNT(*) FROM bookings b {where}", args).fetchone()[0]


def _moment(value: object, zone: ZoneInfo, path: str) -> int:
    """Unix time, or the wall clock of the service as 2026-12-31T14:00."""
    try:
        if isinstance(value, str) and _WALL.fullmatch(value):
            moment = datetime.fromisoformat(value).replace(tzinfo=zone)
            value = moment.timestamp() if _exists(moment) else None
    except (ValueError, OverflowError, OSError):
        value = None
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value < LATEST:
        raise BookingError("invalid_booking", "a time like 2026-12-31T14:00 that exists on this day required",
                           status=422, path=path)
    return int(value)


def create_booking(db: Store, body: object, *, now: float) -> dict[str, Any]:
    """By hand: for a contact, or a closed time without one. The owner is not bound to the windows and the notice."""
    if not isinstance(body, dict) or not {"service", "starts_at"} <= body.keys() <= {"service", "starts_at", "ends_at",
                                                                                     "contact_id", "note"}:
        raise BookingError("invalid_booking", "expected service, starts_at and optionally ends_at, contact_id, note",
                           status=422)
    contact_id, note = body.get("contact_id"), body.get("note")
    if note is not None:
        errs: list = []
        note = _line(errs, "/note", note, NOTE_MAX) if note != "" else None
        if errs:
            raise BookingError("invalid_booking", errs[0][1], status=422, path="/note")
    with db.tx() as c:
        service = load_desk(c, now=now).services.get(body["service"]) if isinstance(body["service"], str) else None
        if service is None:
            raise _not_found("service")
        start = _moment(body["starts_at"], service.zone, "/starts_at")
        end = start + service.spec["duration"] * 60
        if body.get("ends_at") is not None:
            end = _moment(body["ends_at"], service.zone, "/ends_at")
        if not 0 < end - start <= BLOCK_MAX_S or end <= now:
            raise BookingError("invalid_booking", "the end must be after the start, at most 31 days later and not over",
                               status=422, path="/ends_at")
        if contact_id is None:
            booking_id = _insert(c, service.id, start, end, "confirmed", now=now, block=True, note=note)
            return _get(c, booking_id, now)
        if not isinstance(contact_id, str) or c.execute("SELECT 1 FROM contacts WHERE igsid=? AND deleted_at IS NULL",
                                                        (contact_id,)).fetchone() is None:
            raise _not_found("contact")
        if start < now:                         # the desk of today no longer holds what was taken back then
            service = load_desk(c, now=start).services[service.id]
        if not service.fits(start, end):
            raise BookingError("taken", "this time is already taken")
        booking_id = _insert(c, service.id, start, end, "confirmed", now=now, contact_id=contact_id, note=note)
        if not opted_out(c, contact_id):
            _remind(c, booking_id, contact_id, service, start, now=now)
        return _get(c, booking_id, now)


def decide(db: Store, booking_id: int, state: str, *, now: float) -> dict[str, Any]:
    """The owner confirms or cancels. `notice` tells whether the person hears about it, and why not."""
    with db.tx() as c:
        row = c.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
        if row is None:
            raise _not_found("booking")
        before = ("pending",) if state == "confirmed" else ("pending", "confirmed")
        if row["ends_at"] <= now or row["state"] not in before:
            raise BookingError("conflict", "this booking is over or already decided")
        service = load_desk(c, now=now).services[row["service_id"]]
        if state == "cancelled":
            _close(c, booking_id, now=now)
        else:
            c.execute("UPDATE bookings SET state='confirmed' WHERE id=?", (booking_id,))
            if row["contact_id"] and not opted_out(c, row["contact_id"]):
                _remind(c, booking_id, row["contact_id"], service, row["starts_at"], now=now)
        return {**_get(c, booking_id, now), "notice": _tell(c, row, service, state, now=now)}


def _tell(c: Any, row: Any, service: Service, state: str, *, now: float) -> str:
    """The owner pressed, so it goes out like a reply of the owner: also while automation is paused in this chat."""
    from .sequence_delivery import _linked_message

    contact_id, template = row["contact_id"], service.spec[f"{state}_text"]
    person = c.execute("SELECT last_user_action_at FROM contacts WHERE igsid=? AND deleted_at IS NULL",
                       (contact_id,)).fetchone()
    if person is None:
        return "nobody"
    if not template:
        return "no_text"
    if opted_out(c, contact_id):
        return "stopped"
    deadline = (person[0] or 0) + dm_window(c)
    if not person[0] or now >= deadline:
        return "window_closed"
    text = _render(c, contact_id, template, service, row["starts_at"], now=now)
    if _problem(text):
        return "not_sendable"
    job_id = enqueue(c, "send_dm", contact_id=contact_id, due_at=now, deadline_at=deadline, now=now,
                     dedupe_key=f"booking_notice:{row['id']}:{state}",
                     params={"text": text, "buttons": [], "author_type": "agent", "booking": [row["id"], state]})
    _linked_message(c, contact_id=contact_id, job_id=job_id, text=text, now=now)
    return "queued"
