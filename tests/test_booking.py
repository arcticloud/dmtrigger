"""Booking a time: services, free times, the bookings, their API and the calendar address."""
import contextlib
import http.client
import json
import sqlite3
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from conftest import USER, say
from dmtrigger import booking, booking_feed, cli, hours
from dmtrigger.api import make_server
from dmtrigger.api_bookings import BOOKINGS_PATH, FEED_PATH, SERVICES_PATH, booking_routes
from dmtrigger.api_tokens import create_token
from dmtrigger.erasure import erase_contact, erase_account, forget_older
from dmtrigger.flow_spec import ValidationError
from dmtrigger.store import Store
from dmtrigger.webhook import make_server as public_server

BERLIN = "Europe/Berlin"
PUBLIC = "https://bot.example/hooks/shop"
HOUR = 3600


def at(text, zone=BERLIN, fold=0):
    return int(datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone), fold=fold).timestamp())


def body(zone=BERLIN, days=None, **kw):
    """A service that is open on Mondays from 10 to 13, unless told otherwise."""
    return {"title": "Haircut", "hours": {"timezone": zone, "days": days or {"mon": [["10:00", "13:00"]]}}, "notice": 0,
            **kw}


def service(visits=(), blocks=(), **kw):
    spec = booking.parse(body(**kw))
    return booking.Service("service1", spec, spec["hours"], sorted(visits), sorted(blocks))


def free(subject, now):
    """The free starts as wall clock."""
    return {day: [f"{booking._local(moment, subject.zone):%H:%M}" for moment in starts]
            for day, starts in booking.free(subject, now=now).items()}


MONDAY = "2027-01-18"
SUNDAY = at("2027-01-17T12:00")


def visit(text, minutes=60, zone=BERLIN):
    return at(text, zone), at(text, zone) + minutes * 60


# ------------------------------------------------------------------------------------------------ the service
def test_a_service_is_stored_complete():
    spec = booking.parse({"title": " Haircut ", "duration": 45, "reminders": [60, 1440, 60], "reminder_text": "Soon"})
    assert spec == {"title": "Haircut", "duration": 45, "step": 45, "break": 0, "notice": 120, "days_ahead": 14,
                    "seats": 1, "hours": None, "exceptions": {}, "confirm": False, "reminders": [1440, 60],
                    "confirmed_text": "", "cancelled_text": "", "reminder_text": "Soon"}
    assert booking.parse(spec) == spec


@pytest.mark.parametrize("change,path", [
    ({"title": " "}, "/title"), ({"title": "a\nb"}, "/title"), ({"title": "a\u2028b"}, "/title"),
    ({"title": "a\u202eb"}, "/title"), ({"title": "x" * 61}, "/title"),
    ({"duration": 9}, "/duration"), ({"duration": 481}, "/duration"), ({"duration": True}, "/duration"),
    ({"step": 4}, "/step"), ({"break": -1}, "/break"), ({"days_ahead": 61}, "/days_ahead"), ({"seats": 0}, "/seats"),
    ({"hours": {"timezone": "Mars", "days": {}}}, "/hours/timezone"),
    ({"exceptions": {"2027-02-30": []}}, "/exceptions"), ({"exceptions": {"2027-W01-1": []}}, "/exceptions"),
    ({"exceptions": {"2027-02-01": [["10:00", "10:00"]]}}, "/exceptions/2027-02-01/0"), ({"confirm": 1}, "/confirm"),
    ({"reminders": [4]}, "/reminders"), ({"reminders": [60]}, "/reminder_text"),
    ({"confirmed_text": "{{contact.phone}}"}, "/confirmed_text"), ({"cancelled_text": "x" * 1001}, "/cancelled_text"),
    ({"cancelled_text": "a\x07b"}, "/cancelled_text"), ({"confirmed_text": "a\u202eb"}, "/confirmed_text"),
    ({"confirmed_text": "x" * 950 + "{{booking.starts_at_text}}"}, "/confirmed_text"),
    ({"price": 1}, "/price")])
def test_a_wrong_service_names_the_field(change, path):
    with pytest.raises(ValidationError) as exc:
        booking.parse(body(**change))
    assert path in {error["path"] for error in exc.value.errors}


# ------------------------------------------------------------------------------------------------ free times
def test_starts_follow_the_step_and_end_with_the_window():
    assert free(service(days_ahead=7), SUNDAY) == {MONDAY: ["10:00", "11:00", "12:00"]}
    assert free(service(days_ahead=7, duration=90, step=30), SUNDAY) == {MONDAY: ["10:00", "10:30", "11:00", "11:30"]}
    assert list(free(service(days_ahead=14), SUNDAY)) == [MONDAY, "2027-01-25"]
    assert free(service(duration=240), SUNDAY) == {}


def test_the_notice_counts_from_now():
    now = at("2027-01-18T10:00")
    assert free(service(days_ahead=1, notice=60), now) == {MONDAY: ["11:00", "12:00"]}
    assert free(service(days_ahead=1, notice=60), now + 1) == {MONDAY: ["12:00"]}
    assert free(service(days_ahead=1, notice=1440), now) == {}


def test_a_date_can_be_closed_or_have_other_windows():
    closed = service(days_ahead=7, exceptions={MONDAY: [], "2027-01-19": [["15:00", "17:00"]]})
    assert free(closed, SUNDAY) == {"2027-01-19": ["15:00", "16:00"]}


def test_a_shift_past_midnight_belongs_to_the_day_it_opens_on():
    night = service(days={"sun": [["22:00", "01:00"]]}, days_ahead=1)
    assert free(night, SUNDAY) == {"2027-01-17": ["22:00", "23:00"], MONDAY: ["00:00"]}
    assert free(night, at("2027-01-17T23:30")) == {MONDAY: ["00:00"]}
    assert free(night, at("2027-01-18T00:00")) == {MONDAY: ["00:00"]}           # by now the shift is yesterday's
    assert free(service(days={"sun": [["22:00", "01:00"]]}, days_ahead=1, exceptions={"2027-01-17": []}), SUNDAY) == {}


def test_spring_has_no_hour_after_two():
    subject = service(days={"sun": [["01:00", "05:00"]]}, days_ahead=1)
    now = at("2027-03-27T12:00")
    assert free(subject, now) == {"2027-03-28": ["01:00", "03:00", "04:00"]}
    first, second, _ = booking.free(subject, now=now)["2027-03-28"]
    assert second - first == HOUR


def test_autumn_offers_the_repeated_hour_once():
    subject = service(days={"sun": [["01:00", "05:00"]]}, days_ahead=1)
    now = at("2027-10-30T12:00")
    assert free(subject, now) == {"2027-10-31": ["01:00", "02:00", "03:00", "04:00"]}
    starts = booking.free(subject, now=now)["2027-10-31"]
    assert starts[1] == at("2027-10-31T02:00") and starts[2] - starts[1] == 2 * HOUR


def test_a_window_that_closes_inside_the_skipped_hour_closes_with_the_jump():
    half = {"step": 30, "days_ahead": 1}
    now = at("2027-03-27T12:00")
    assert free(service(days={"sun": [["00:00", "02:30"]]}, **half), now) == {"2027-03-28": ["00:00", "00:30", "01:00"]}
    evening = service(days={"sat": [["23:00", "02:30"]]}, **half)
    assert free(evening, now) == {"2027-03-27": ["23:00", "23:30"], "2027-03-28": ["00:00", "00:30", "01:00"]}
    # in Havana midnight itself is skipped: 23:59 is followed by 01:00. A past year, because Cuba changes its plans
    havana, before = "America/Havana", at("2025-03-08T12:00", "America/Havana")
    shift = service(zone=havana, days={"sat": [["22:00", "00:30"]]}, **half)
    assert free(shift, before) == {"2025-03-08": ["22:00", "22:30", "23:00"]}
    through = service(zone=havana, days={"sat": [["23:00", "02:00"]]}, **half)
    assert free(through, before) == {"2025-03-08": ["23:00", "23:30"], "2025-03-09": ["01:00"]}


def test_a_window_with_the_repeated_hour_is_used_to_its_end():
    now = at("2027-10-30T12:00")
    half = service(days={"sun": [["01:00", "03:00"]]}, step=30, days_ahead=1)
    assert free(half, now) == {"2027-10-31": ["01:00", "01:30", "02:00", "02:30"]}
    long = service(days={"sun": [["01:00", "03:00"]]}, duration=150, step=30, days_ahead=1)     # three hours that night
    assert free(long, now) == {"2027-10-31": ["01:00", "01:30"]}
    evening = service(days={"sat": [["23:00", "03:00"]]}, duration=300, step=30, days_ahead=1)
    assert free(evening, now) == {"2027-10-30": ["23:00"]}
    havana, before = "America/Havana", at("2025-11-01T12:00", "America/Havana")
    shift = service(zone=havana, days={"sat": [["23:00", "01:00"]]}, duration=180, step=30, days_ahead=1)
    assert free(shift, before) == {"2025-11-01": ["23:00"]}


def test_a_visit_keeps_its_place_and_the_break_after_it():
    assert free(service([visit("2027-01-18T11:00")], days_ahead=1), SUNDAY) == {MONDAY: ["10:00", "12:00"]}
    pause = {"break": 30, "step": 30, "days_ahead": 1}
    # 10:00 would end at 11:00 and the break would run into the visit; 12:00 would begin inside the break
    assert free(service([visit("2027-01-18T11:00")], **pause), SUNDAY) == {}
    assert free(service([visit("2027-01-18T10:00")], **pause), SUNDAY) == {MONDAY: ["11:30", "12:00"]}


def test_overlapping_starts_share_the_seats():
    near = service([visit("2027-01-18T10:30")], step=30, days_ahead=1)
    assert free(near, SUNDAY) == {MONDAY: ["11:30", "12:00"]}
    two = service([visit("2027-01-18T10:00"), visit("2027-01-18T11:00")], step=30, seats=2, days_ahead=1)
    assert free(two, SUNDAY) == {MONDAY: ["10:00", "10:30", "11:00", "11:30", "12:00"]}     # never three at once
    full = service([visit("2027-01-18T10:00"), visit("2027-01-18T10:30")], step=30, seats=2, days_ahead=1)
    assert free(full, SUNDAY) == {MONDAY: ["11:00", "11:30", "12:00"]}


def test_a_long_visit_before_the_window_still_counts():
    long, short = visit("2027-01-18T07:00", 300), visit("2027-01-18T09:30", 10)
    assert free(service([long, short], days_ahead=1), SUNDAY) == {MONDAY: ["12:00"]}


def test_a_closed_time_takes_every_seat():
    subject = service(blocks=[visit("2027-01-18T11:30", 10)], seats=5, days_ahead=1)
    assert free(subject, SUNDAY) == {MONDAY: ["10:00", "12:00"]}


def test_how_a_time_is_written():
    moment = at("2026-12-25T14:00", "Europe/Moscow")
    assert booking.time_text(moment, ZoneInfo("Europe/Moscow"), "ru") == "пт, 25 декабря, 14:00 (Москва)"
    assert booking.time_text(moment, ZoneInfo("America/New_York"), "en") == "Fri, 25 December, 06:00 (New York)"
    assert booking.time_text(moment, ZoneInfo("Asia/Kolkata"), "ru") == "пт, 25 декабря, 16:30 (UTC+5:30)"
    assert booking.time_text(moment, ZoneInfo("UTC"), "en") == "Fri, 25 December, 11:00 (UTC)"


# ------------------------------------------------------------------------------------------------ the API
@contextlib.contextmanager
def running(env, scope="write", public_url=PUBLIC):
    woken = []
    srv = make_server("127.0.0.1", 0, store=env.store, wake=lambda: woken.append(1), origins=(), clock=env.clock,
                      routes=booking_routes(public_url))
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    token = create_token(env.store, "test-" + scope, [scope], now=10.0)["token"]

    def call(method, target, payload=None):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        try:
            conn.request(method, target, body=None if payload is None else json.dumps(payload).encode(),
                         headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    call.woken = woken
    try:
        yield call
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def test_services_over_the_api(env):
    env.clock.t = SUNDAY
    with running(env) as call:
        status, answer = call("POST", SERVICES_PATH, body())
        assert status == 201 and answer["data"]["id"] == "service1" and answer["data"]["timezone"] == BERLIN
        assert call("POST", SERVICES_PATH, body(hours=None))[1]["data"]["timezone"] is None       # no working hours yet
        hours.save(env.store, {"timezone": "Asia/Dubai", "days": {"mon": [["10:00", "20:00"]]}})
        assert [row["timezone"] for row in call("GET", SERVICES_PATH)[1]["data"]] == [BERLIN, "Asia/Dubai"]
        assert call("PUT", SERVICES_PATH + "/service1", body(title="Shave"))[1]["data"]["title"] == "Shave"
        status, answer = call("PUT", SERVICES_PATH + "/service1", body(seats=0))
        assert (status, answer["error"]["code"]) == (422, "invalid_service")
        assert answer["error"]["details"][0]["path"] == "/seats"
        assert call("PUT", SERVICES_PATH + "/nope", body())[0] == 404
        assert call("DELETE", SERVICES_PATH + "/service1")[0] == 200
        assert call("DELETE", SERVICES_PATH + "/service1")[0] == 404
        assert call("POST", SERVICES_PATH, body())[1]["data"]["id"] == "service3"       # an old id is never given again


def made(env, **kw):
    """A service, and a person who has written just now."""
    env.clock.t = SUNDAY
    say(env, "hello", "m1")
    return booking.create_service(env.store, body(**kw), now=env.clock())["id"]


def hand(env, text, contact_id=USER, **kw):
    return booking.create_booking(env.store, {"service": "service1", "starts_at": text, "contact_id": contact_id, **kw},
                                  now=env.clock())


def test_bookings_over_the_api(env):
    made(env)
    with running(env) as call:
        status, answer = call("POST", BOOKINGS_PATH, {"service": "service1", "starts_at": "2027-01-18T10:00",
                                                      "contact_id": USER, "note": "first visit"})
        row = answer["data"]
        start = at("2027-01-18T10:00")
        assert (status, row["starts_at"], row["ends_at"], row["note"]) == (201, start, start + HOUR, "first visit")
        assert (row["kind"], row["state"], row["contact"]["id"]) == ("visit", "confirmed", USER)
        block = {"service": "service1", "starts_at": "2027-01-18T10:30", "ends_at": "2027-01-18T12:00"}
        assert call("POST", BOOKINGS_PATH, {**block, "contact_id": USER})[1]["error"]["code"] == "taken"
        assert call("POST", BOOKINGS_PATH, block)[1]["data"]["kind"] == "block"
        window = f"?from={at('2027-01-18T00:00')}&to={at('2027-01-19T00:00')}"
        assert [item["kind"] for item in call("GET", BOOKINGS_PATH + window)[1]["data"]] == ["visit", "block"]
        assert call("GET", f"{BOOKINGS_PATH}?from={at('2027-01-19T00:00')}")[1] == {
            "ok": True, "data": [], "meta": {"total": 0}}
        status, answer = call("POST", f"{BOOKINGS_PATH}/{row['id']}/cancel")
        assert status == 200 and answer["data"]["state"] == "cancelled" and answer["data"]["notice"] == "no_text"
        assert call.woken
        assert call("POST", f"{BOOKINGS_PATH}/{row['id']}/cancel")[1]["error"]["code"] == "conflict"
        assert call("GET", BOOKINGS_PATH + "?state=cancelled")[1]["meta"]["total"] == 1
        assert call("DELETE", SERVICES_PATH + "/service1")[1]["error"]["code"] == "in_use"
        for target in ("?state=x", "?from=-1", "?limit=201", "?day=1"):
            assert call("GET", BOOKINGS_PATH + target)[0] == 422
        assert call("POST", BOOKINGS_PATH + "/99/confirm")[0] == 404


def test_bookings_by_service_state_and_page(env):
    made(env)
    booking.create_service(env.store, body(title="Shave"), now=env.clock())
    ids = [hand(env, f"2027-01-{day}T10:00", service=f"service{number}")["id"]
           for day, number in ((18, 1), (18, 2), (19, 1), (20, 1), (21, 2))]
    far = hand(env, "2029-05-01T10:00")["id"]
    booking.decide(env.store, ids[2], "cancelled", now=env.clock())
    with running(env) as call:
        def found(query):
            answer = call("GET", f"{BOOKINGS_PATH}?from=0&to={booking.LATEST}&{query}")[1]
            return [row["id"] for row in answer["data"]], answer["meta"]["total"]

        assert found("service=service2") == ([ids[1], ids[4]], 2)
        assert found("service=service1&state=pending,confirmed") == ([ids[0], ids[3], far], 3)
        assert found("service=service1&state=cancelled") == ([ids[2]], 1)
        assert found("service=nope") == ([], 0)
        assert found("order=desc&limit=2") == ([far, ids[4]], 6) and found("order=asc&limit=1&offset=5") == ([far], 6)
        assert found("order=desc&limit=3&offset=3") == ([ids[2], ids[1], ids[0]], 6)
        for query in ("state=", "state=confirmed,", "state=pending,x", "order=x"):
            assert call("GET", f"{BOOKINGS_PATH}?{query}")[0] == 422, query


def test_old_bookings_are_announced_without_any_service(env):
    made(env)
    with running(env) as call:
        assert call("GET", SERVICES_PATH)[1]["meta"] == {"has_bookings": False}
        row = hand(env, "2027-01-18T10:00")
        env.clock.t = row["ends_at"] + 1
        assert call("DELETE", SERVICES_PATH + "/service1")[0] == 200
        assert call("GET", SERVICES_PATH)[1] == {"ok": True, "data": [], "meta": {"has_bookings": True}}
        assert [item["title"] for item in call("GET", BOOKINGS_PATH + "?state=done")[1]["data"]] == [row["title"]]


@pytest.mark.parametrize("change,status", [
    ({"starts_at": "2027-03-28T02:30"}, 422), ({"starts_at": "tomorrow"}, 422), ({"starts_at": None}, 422),
    ({"ends_at": "2027-01-18T10:00"}, 422), ({"ends_at": "2027-03-18T10:00"}, 422),
    ({"starts_at": "2027-01-17T09:00"}, 422), ({"service": "nope"}, 404), ({"service": 5}, 404),
    ({"contact_id": "404"}, 404), ({"contact_id": 5}, 404),
    ({"note": "a\nb"}, 422), ({"state": "done"}, 422)])
def test_a_wrong_booking_is_refused(env, change, status):
    made(env)
    wrong = {"service": "service1", "starts_at": "2027-01-18T10:00", **change}
    with pytest.raises(booking.BookingError) as exc:
        booking.create_booking(env.store, wrong, now=SUNDAY)
    assert exc.value.status == status
    assert env.store.q1("SELECT COUNT(*) n FROM bookings")["n"] == 0


@pytest.mark.parametrize("zone,moment", [
    (BERLIN, "0001-01-01T00:00"), ("America/New_York", "9999-12-31T23:59"), (BERLIN, "3500-01-01T10:00")])
def test_a_time_outside_of_the_calendar(env, zone, moment):
    made(env, zone=zone)
    with running(env) as call:
        for change in ({"starts_at": moment}, {"starts_at": "2027-01-18T10:00", "ends_at": moment}):
            answer = call("POST", BOOKINGS_PATH, {"service": "service1", "contact_id": USER, **change})
            assert (answer[0], answer[1]["error"]["code"]) == (422, "invalid_booking")


def test_a_visit_that_began_long_ago_meets_the_ones_of_then(env):
    made(env)
    start = hand(env, "2027-01-18T10:00")["starts_at"]
    env.clock.t = start + 3 * 86_400
    with pytest.raises(booking.BookingError, match="already taken"):
        hand(env, "2027-01-18T09:00", ends_at="2027-01-22T10:00")
    assert hand(env, "2027-01-18T11:00", ends_at="2027-01-22T10:00")["state"] == "confirmed"


def test_a_visit_that_is_over_is_done(env):
    made(env)
    row = hand(env, "2027-01-18T10:00")
    env.clock.t = row["ends_at"]
    listed, _ = booking.list_bookings(env.store, now=env.clock(), since=0, until=2e9, state="done", limit=9, offset=0)
    assert [item["id"] for item in listed] == [row["id"]]
    env.engine.housekeeping()
    assert env.store.q1("SELECT state FROM bookings")["state"] == "done"


def test_a_visit_nobody_confirmed_in_time_is_cancelled(env):
    made(env)
    over, ahead = hand(env, "2027-01-18T10:00"), hand(env, "2027-01-18T12:00")
    env.store.q("UPDATE bookings SET state='pending'")
    env.clock.t = over["ends_at"]

    def listed(state):
        rows, _ = booking.list_bookings(env.store, now=env.clock(), since=0, until=2e9, state=state, limit=9, offset=0)
        return [(item["id"], item["state"]) for item in rows]

    for _ in range(2):                              # at once, and the same after the housekeeping has stored it
        assert listed("cancelled") == [(over["id"], "cancelled")] and listed("pending") == [(ahead["id"], "pending")]
        env.engine.housekeeping()
    assert [row["state"] for row in env.store.q("SELECT state FROM bookings ORDER BY id")] == ["cancelled", "pending"]
    assert not env.store.q("SELECT 1 FROM jobs")    # and nobody hears about it


def test_scopes_and_the_real_server(env):
    with running(env, "read") as call:
        assert call("GET", SERVICES_PATH)[0] == call("GET", BOOKINGS_PATH)[0] == 200
        assert call("POST", BOOKINGS_PATH + "/1/cancel")[0] == call("POST", BOOKINGS_PATH, {})[0] == 403
    with running(env, "operator") as call:              # keeps the bookings, but not the hours and not the address
        assert call("POST", BOOKINGS_PATH + "/1/cancel")[0] == 404 and call("POST", BOOKINGS_PATH, {})[0] == 422
        assert call("POST", SERVICES_PATH, body())[0] == call("GET", FEED_PATH)[0] == call("POST", FEED_PATH)[0] == 403
    served = {(route.method, route.path) for route in cli._control_routes()}
    assert {(route.method, route.path) for route in booking_routes()} <= served


# ------------------------------------------------------------------------------------------------ the calendar address
@contextlib.contextmanager
def outside(env, public_url=PUBLIC):
    srv = public_server("127.0.0.1", 0, app_secret="s3cret", verify_token="vt", ingest=lambda raw: True,
                        wake=lambda: None, feed=booking_feed.Feed(env.store, public_url))
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()

    def get(url, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        try:
            conn.request(method, url.removeprefix("https://bot.example"))
            answer = conn.getresponse()
            return answer.status, answer.getheader("Content-Type"), answer.read()
        finally:
            conn.close()

    try:
        yield get
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def test_the_calendar_has_times_and_titles_only(env):
    made(env, title="Стрижка; борода, усы и ещё очень длинное название услуги")
    env.store.clock = env.clock
    row = hand(env, "2027-01-18T10:00", note="secret note")
    hand(env, "2027-01-18T12:00", None)
    booking.decide(env.store, hand(env, "2027-01-18T11:00")["id"], "cancelled", now=SUNDAY)
    booking_feed.replace(env.store)
    with outside(env) as get:
        status, kind, raw = get(booking_feed.view(env.store, PUBLIC)["url"])
        assert (status, kind) == (200, "text/calendar; charset=utf-8")
        lines = raw.split(b"\r\n")
        assert lines[-1] == b"" and b"\n" not in raw.replace(b"\r\n", b"") and max(map(len, lines)) <= 75
        text = raw.decode("utf-8").replace("\r\n ", "")
        assert text.count("BEGIN:VEVENT") == 2
        assert "DTSTART:20270118T090000Z" in text and "DTEND:20270118T100000Z" in text     # Berlin is an hour ahead
        assert "SUMMARY:Стрижка\\; борода\\, усы и ещё очень длинное название услуги\r\n" in text
        assert "secret" not in text and USER not in text and "verapain" not in text
        uid = f"UID:booking-{row['id']}-{int(SUNDAY)}@dmtrigger"
        booking.update_service(env.store, "service1", body(title="Shave"), now=SUNDAY)
        assert uid in text and uid in get(booking_feed.view(env.store, PUBLIC)["url"])[2].decode()


def test_a_replaced_address_stops_working(env):
    made(env)
    with running(env) as call, outside(env) as get:
        assert call("GET", FEED_PATH)[1]["data"] == {"available": True, "url": None}
        assert get("/hooks/shop/bookings/feed/.ics")[0] == get("/bookings/feed/None.ics")[0] == 404
        first = call("POST", FEED_PATH)[1]["data"]["url"]
        assert first.startswith(PUBLIC + "/bookings/feed/") and call("GET", FEED_PATH)[1]["data"]["url"] == first
        assert get(first)[0] == get(first.replace("/hooks/shop", ""))[0] == 200       # the proxy may strip the prefix
        second = call("POST", FEED_PATH)[1]["data"]["url"]
        assert second != first and get(first)[0] == 404 and get(second)[0] == 200
        assert get(second[:-5] + ".ics")[0] == 404
        assert call("DELETE", FEED_PATH)[1]["data"]["url"] is None and get(second)[0] == 404
    with running(env, public_url="") as call:
        assert call("GET", FEED_PATH)[1]["data"] == {"available": False, "url": None}


@pytest.mark.parametrize("prefix", ["", "/bookings", "/bookings/feed"])
def test_the_address_works_under_any_path(env, prefix):
    made(env)
    booking_feed.replace(env.store)
    public = "https://bot.example" + prefix
    url = booking_feed.view(env.store, public)["url"]
    with outside(env, public) as get:
        assert get(url)[0] == get(url.replace(prefix, "", 1) if prefix else url)[0] == 200
        status, kind, raw = get(url, "HEAD")
        assert (status, kind, raw) == (200, "text/calendar; charset=utf-8", b"")
        assert get(url.replace("/feed/", "/feed/x"), "HEAD")[0] == 404
        assert get(url.removesuffix(".ics"))[0] == 403


def test_calendar_apps_do_not_take_the_place_of_a_webhook(env, monkeypatch):
    made(env)
    booking_feed.replace(env.store)
    url = booking_feed.view(env.store, PUBLIC)["url"]
    busy, entered, leave = [], threading.Semaphore(0), threading.Event()

    def slow(feed, path):
        busy.append(path)
        entered.release()
        leave.wait(5)
        return b"calendar"

    monkeypatch.setattr(booking_feed.Feed, "answer", slow)
    with outside(env) as get:
        readers = [threading.Thread(target=get, args=(url,)) for _ in range(4)]
        for reader in readers:
            reader.start()
        assert all(entered.acquire(timeout=5) for _ in readers)
        assert get(url)[0] == 503 and len(busy) == 4
        leave.set()
        for reader in readers:
            reader.join(5)
        assert get(url)[0] == 200


def test_a_database_that_does_not_answer(env, monkeypatch):
    made(env)
    booking_feed.replace(env.store)
    url = booking_feed.view(env.store, PUBLIC)["url"]

    def broken(*_, **_more):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(booking_feed, "calendar", broken)
    with outside(env) as get:
        assert get(url)[0] == 503


def test_a_title_keeps_its_emoji():
    assert booking.parse(body(title="Haircut \U0001f487\u200d\u2640\ufe0f"))["title"].endswith("\u200d\u2640\ufe0f")


def test_the_calendar_says_when_it_was_written(env):
    made(env)
    row = hand(env, "2027-01-18T10:00")
    text = booking_feed.calendar(env.store, now=SUNDAY + 90)
    assert "DTSTAMP:20270117T110130Z" in text and f"UID:booking-{row['id']}-{int(SUNDAY)}" in text


# ------------------------------------------------------------------------------------------------ erasure
def test_an_erased_person_leaves_the_time_taken(env):
    made(env)
    hand(env, "2027-01-18T10:00", note="allergy")
    erase_contact(env.store, USER, now=env.clock())
    row = dict(env.store.q1("SELECT * FROM bookings"))
    assert (row["contact_id"], row["note"], row["run_id"], row["state"]) == (None, None, None, "confirmed")
    with env.store.tx() as c:
        subject = booking.load_desk(c, now=SUNDAY).services["service1"]
    assert free(subject, SUNDAY)[MONDAY] == ["11:00", "12:00"]


def test_age_and_another_account(env):
    made(env)
    booking_feed.replace(env.store)
    row = hand(env, "2027-01-18T10:00", note="allergy")
    forget_older(env.store, row["ends_at"])
    assert env.store.q1("SELECT contact_id FROM bookings")["contact_id"] == USER
    forget_older(env.store, row["ends_at"] + 1)
    assert tuple(env.store.q1("SELECT contact_id, note FROM bookings")) == (None, None)
    erase_account(env.store, now=env.clock())
    assert env.store.q1("SELECT COUNT(*) n FROM bookings")["n"] == 0
    assert booking_feed.view(env.store, PUBLIC)["url"] is None
    assert len(booking.list_services(env.store, now=env.clock())) == 1


def test_the_age_of_a_cancelled_visit_counts_from_its_cancellation(env):
    made(env)
    hand(env, "2027-01-18T10:00", note="allergy")
    kept = hand(env, "2027-01-18T12:00", note="allergy")
    booking.decide(env.store, 1, "cancelled", now=env.clock())
    left = "SELECT id FROM bookings WHERE contact_id IS NOT NULL AND note IS NOT NULL"
    forget_older(env.store, env.clock())
    assert len(env.store.q(left)) == 2
    forget_older(env.store, env.clock() + 1)
    assert [row["id"] for row in env.store.q(left)] == [kept["id"]]


def test_a_visit_cancelled_by_an_older_version_ages_from_its_end(tmp_path):
    store = Store(tmp_path / "old.db")
    with store.tx() as c:
        if "cancelled_at" in {row[1] for row in c.execute("PRAGMA table_info(bookings)")}:
            c.execute("ALTER TABLE bookings DROP COLUMN cancelled_at")
        c.execute("INSERT INTO booking_services (id, spec, created_at) VALUES ('service1', '{}', 1)")
        c.execute("INSERT INTO bookings (service_id, contact_id, starts_at, ends_at, state, created_at) "
                  "VALUES ('service1', '5', 100, 200, 'cancelled', 1)")
    store.close()
    store = Store(tmp_path / "old.db")
    try:
        assert store.q1("SELECT cancelled_at FROM bookings")["cancelled_at"] is None
        forget_older(store, 200)
        assert store.q1("SELECT contact_id FROM bookings")["contact_id"] == "5"
        forget_older(store, 201)
        assert store.q1("SELECT contact_id FROM bookings")["contact_id"] is None
    finally:
        store.close()


def test_a_database_of_the_previous_version_gets_the_tables(tmp_path):
    store = Store(tmp_path / "old.db")
    with store.tx() as c:
        c.execute("DROP TABLE bookings")
        c.execute("DROP TABLE booking_services")
        c.execute("UPDATE meta SET value='4' WHERE key='schema'")
    store.close()
    store = Store(tmp_path / "old.db")
    try:
        assert booking.create_service(store, body(), now=1.0)["id"] == "service1"
    finally:
        store.close()
