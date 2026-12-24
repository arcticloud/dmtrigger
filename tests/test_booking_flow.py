"""The booking node: the conversation, places that go meanwhile, old buttons, reminders, the owner and the simulator."""
import json
import threading

import pytest

from channel_env import channel_env
from conftest import USER, feed, graph_spec, publish, quick_reply_env, run_row, say, sent
from dmtrigger import booking, flow_defs, hours, inbox, mcp
from dmtrigger.erasure import erase_contact
from dmtrigger.flow_check import check
from dmtrigger.flow_defs import FlowError
from dmtrigger.flow_runs import postback
from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.runtime import simulate
from dmtrigger.store import Store
from test_booking import HOUR, SUNDAY, at, body, hand
from test_hours import running

OTHER = "555"
NODE = {"type": "booking", "service": "service1", "day_text": "Which day?", "time_text": "What time?",
        "confirmed_text": "See you {{booking.service1.starts_at_text}}", "pending_text": "I will confirm it soon",
        "none_text": "Nothing is free", "booked": "yes", "none": "no", "timeout": "late"}
MANAGE = {"type": "booking", "manage": True, "manage_text": "Your bookings:", "cancelled_text": "It is cancelled",
          "none_text": "You have no bookings", "booked": "yes", "none": "no", "timeout": "late"}
REFUSED = (400, {"error": {"code": 100, "message": "no"}})
LOST = (500, {"error": {"code": 2, "message": "?"}})
MONDAY_10 = at("2027-01-18T10:00")
SLOTS = ["10:00", "11:00", "12:00"]
DAY_ROW = ["Mon, 18 January", "None of these"]


def text_node(text, **kw):
    return {"type": "message", "blocks": [{"type": "text", "text": text}], **kw}


def flow(node=NODE, flow_id="flow", word="go", **change):
    first = {key: value for key, value in {**node, **change}.items() if value is not None}
    return graph_spec({"first": first, "yes": text_node("booked exit"), "no": text_node("none exit"),
                       "late": text_node("timeout exit")}, flow_id=flow_id, word=word)


def ready(env, *, node=None, **service):
    """Sunday noon, one free Monday, and a person who has asked for a time."""
    env.clock.t = SUNDAY
    booking.create_service(env.store, body(**{"days_ahead": 2, **service}), now=env.clock())
    publish(env, flow(**(node or {})))
    say(env, "go", "start")


def titles(message):
    return [reply["title"] for reply in message.get("quick_replies", ())]


def press(env, title, message=None, *, user=USER, drain=True):
    """A press on one of the choices of the last message, or of the given one."""
    message = message or [m for m in sent(env) if m.get("quick_replies")][-1]
    payload = next(reply["payload"] for reply in message["quick_replies"] if reply["title"] == title)
    env.clock.advance(1)
    press.count += 1
    feed(env, quick_reply_env(payload, title, user=user, mid=f"press{press.count}", ts=int(env.clock() * 1000)))
    if drain:
        env.drain()


press.count = 0


def texts(env):
    return [message["text"] for message in sent(env)]


def bookings(env, state=None):
    rows = env.store.q("SELECT * FROM bookings ORDER BY id")
    return [(row["starts_at"], row["contact_id"], row["state"]) for row in rows if state in (None, row["state"])]


def take(env, text="2027-01-18T10:00"):
    """Somebody else gets the place."""
    env.store.q("INSERT INTO contacts (igsid, username) VALUES (?,?)", (OTHER, "kate"))
    return hand(env, text, OTHER)


# ------------------------------------------------------------------------------------------------ the conversation
def test_a_person_books_a_time(env):
    ready(env)
    assert texts(env) == ["Which day?"] and titles(sent(env)[-1]) == DAY_ROW
    assert run_row(env)["state"] == "waiting"
    press(env, "Mon, 18 January")
    assert texts(env)[-1] == "What time?\n\nMon, 18 January. Time zone: Berlin"
    assert titles(sent(env)[-1]) == [*SLOTS, "Another day"] and bookings(env) == []
    press(env, "11:00")
    assert texts(env)[-2:] == ["See you Mon, 18 January, 11:00 (Berlin)", "booked exit"]
    assert bookings(env) == [(at("2027-01-18T11:00"), USER, "confirmed")]
    row = env.store.q1("SELECT * FROM bookings")
    assert row["run_id"] == run_row(env)["id"] and run_row(env)["state"] == "done"
    assert "_booking" not in json.loads(run_row(env)["data"])


def test_the_owner_hears_about_it_without_personal_data(env):
    ready(env)
    press(env, "Mon, 18 January")
    press(env, "10:00")
    (alert,) = [json.loads(row["meta"]) for row in env.store.q("SELECT meta FROM events WHERE type='owner_alert'")]
    assert alert["text"] == "New booking: Haircut, Mon, 18 January, 10:00 (Berlin)"


def test_russian_words(env):
    ready(env, node={"day_text": "Какой день?", "time_text": "Во сколько?",
                     "confirmed_text": "Ждём вас: {{booking.service1.starts_at_text}}"})
    assert titles(sent(env)[-1]) == ["Пн, 18 января", "Ничего не подходит"]
    press(env, "Пн, 18 января")
    assert texts(env)[-1] == "Во сколько?\n\nПн, 18 января. Часовой пояс: Берлин"
    press(env, "10:00")
    assert texts(env)[-2] == "Ждём вас: пн, 18 января, 10:00 (Берлин)"


def test_none_of_these_and_another_day(env):
    ready(env)
    press(env, "Mon, 18 January")
    press(env, "Another day")
    assert texts(env)[-1] == "Which day?"
    press(env, "None of these")
    assert texts(env)[-1] == "none exit" and run_row(env)["state"] == "done" and bookings(env) == []


@pytest.mark.parametrize("change", [{"exceptions": {"2027-01-18": []}}, {"hours": None}])
def test_nothing_is_free(env, change):
    ready(env, **change)
    assert texts(env) == ["Nothing is free", "none exit"] and run_row(env)["state"] == "done"


def test_silence_leads_to_the_timeout(env):
    ready(env, node={"timeout_s": 600})
    env.clock.advance(300)
    press(env, "Mon, 18 January")                  # the time starts again with every message
    env.clock.advance(599)
    env.drain()
    assert run_row(env)["state"] == "waiting"
    env.clock.advance(2)
    env.drain()
    assert texts(env)[-1] == "timeout exit" and run_row(env)["state"] == "done"
    press(env, "10:00")
    assert bookings(env) == [] and texts(env)[-1] == "timeout exit"


def test_a_long_list_comes_in_pages(env):
    ready(env, duration=10, days={"mon": [["10:00", "13:20"]]})                 # 20 times, 13 choices in one message
    press(env, "Mon, 18 January")
    first = titles(sent(env)[-1])
    assert len(first) == 13 and first[0] == "10:00" and first[-3:] == ["11:40", "Another day", "More"]
    press(env, "More")
    second = titles(sent(env)[-1])
    assert second[0] == "11:50" and second[-3:] == ["13:10", "Another day", "More"]
    press(env, "More")
    assert titles(sent(env)[-1]) == first
    press(env, "More")
    press(env, "13:10")
    assert bookings(env) == [(at("2027-01-18T13:10"), USER, "confirmed")]


# ------------------------------------------------------------------------------------------------ places that go
def test_a_time_that_has_gone_is_not_confirmed(env):
    ready(env)
    press(env, "Mon, 18 January")
    take(env)
    press(env, "10:00")
    assert texts(env)[-1] == "This time is already taken.\n\nWhat time?\n\nMon, 18 January. Time zone: Berlin"
    assert titles(sent(env)[-1]) == ["11:00", "12:00", "Another day"]
    assert len(bookings(env)) == 1
    press(env, "12:00")
    assert bookings(env)[-1] == (at("2027-01-18T12:00"), USER, "confirmed")


def test_the_last_time_of_the_day_has_gone(env):
    ready(env, days={"mon": [["10:00", "11:00"]], "tue": [["10:00", "11:00"]]})
    press(env, "Mon, 18 January")
    take(env)
    press(env, "10:00")
    assert texts(env)[-1] == "This time is already taken.\n\nWhich day?"
    assert titles(sent(env)[-1])[0] == "Tue, 19 January"
    hand(env, "2027-01-19T10:00", OTHER)
    press(env, "Tue, 19 January")
    assert texts(env)[-2:] == ["This time is already taken.\n\nNothing is free", "none exit"]


def test_a_time_that_is_too_close_by_now(env):
    ready(env, notice=60, node={"timeout_s": 86_400})
    press(env, "Mon, 18 January")
    env.clock.t = at("2027-01-18T09:30")
    press(env, "10:00")
    assert texts(env)[-1].startswith("This time is already taken.") and titles(sent(env)[-1])[0] == "11:00"


def test_buttons_of_an_earlier_page_do_not_book(env):
    ready(env)
    press(env, "Mon, 18 January")
    old = sent(env)[-1]
    press(env, "Another day")
    count = len(sent(env))
    press(env, "10:00", old)
    assert bookings(env) == [] and len(sent(env)) == count and run_row(env)["state"] == "waiting"
    press(env, "Mon, 18 January")
    press(env, "10:00", old)
    assert bookings(env) == []
    press(env, "10:00")
    press(env, "11:00")                             # the same message once more
    assert len(bookings(env)) == 1


def test_buttons_of_an_earlier_run_do_not_book(env):
    ready(env)
    press(env, "Mon, 18 January")
    old, first = sent(env)[-1], run_row(env)
    env.clock.advance(700)
    say(env, "go", "again")
    assert run_row(env)["id"] != first["id"] and run_row(env)["state"] == "waiting"
    ended = env.store.q1("SELECT state, error FROM flow_runs WHERE id=?", (first["id"],))
    assert tuple(ended) == ("cancelled", booking.SUPERSEDED)
    press(env, "10:00", old)
    assert bookings(env) == []
    env.clock.advance(86_400 * 2)
    env.drain()
    assert texts(env).count("timeout exit") <= 1    # the earlier run is over, only the later one can time out


def test_nobody_else_can_use_the_button(env):
    ready(env)
    press(env, "Mon, 18 January")
    press(env, "10:00", user=OTHER)
    assert bookings(env) == []


def test_two_people_press_in_the_same_moment(env, tmp_path):
    """Two connections to one database, each with a real thread: one of them gets the place."""
    ready(env)
    for turn in range(5):
        env.store.q("DELETE FROM bookings")
        gate, results = threading.Barrier(2), []

        def work(user):
            store = Store(tmp_path / "t.db")
            try:
                gate.wait(5)
                with store.tx() as c:
                    data = {"_booking": {"pick": f"time:{MONDAY_10}"}}
                    out = booking.live(c, NODE, "first", data, {"contact": {}}, user, 1, now=SUNDAY)
                results.append((user, "book" in out, out["effects"][0]["text"]))
            finally:
                store.close()

        threads = [threading.Thread(target=work, args=(user,)) for user in (USER, OTHER)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        assert sorted(done for _, done, _ in results) == [False, True], results
        (loser,) = [text for _, done, text in results if not done]
        assert loser.startswith("This time is already taken.") and len(bookings(env)) == 1


def test_at_most_three_open_bookings(env):
    ready(env, days={"mon": [["10:00", "16:00"]]})
    for hour in (10, 11, 12):
        hand(env, f"2027-01-18T{hour}:00")
    press(env, "Mon, 18 January")
    assert texts(env)[-2:] == ["There are already 3 open bookings, no more can be added.", "none exit"]
    env.clock.t = at("2027-01-18T11:30")            # the first one is over
    say(env, "go", "again")
    assert titles(sent(env)[-1])[0] == "Mon, 18 January"


def many(env, count, **service):
    """How many of this many people get a time of the first Monday within one hour."""
    env.clock.t = SUNDAY
    booking.create_service(env.store, body(days_ahead=2, duration=10, **service), now=env.clock())
    for number in range(count):
        user = str(9000 + number)
        env.store.q("INSERT INTO contacts (igsid, username) VALUES (?,?)", (user, f"person{number}"))
        with env.store.tx() as c:
            start = next(iter(booking.free(booking.load_desk(c, now=SUNDAY).services["service1"], now=SUNDAY).values()))[0]
            out = booking.live(c, NODE, "first", {"_booking": {"pick": f"time:{start}"}}, {"contact": {}}, user, 1,
                               now=SUNDAY)
        assert ("book" in out) == (out["next"] == "yes")
    return len(bookings(env, "confirmed"))


def test_a_service_takes_a_few_new_bookings_an_hour(env):
    assert many(env, booking.NEW_PER_HOUR + 3) == booking.NEW_PER_HOUR


def test_a_group_can_fill_one_time_in_an_hour(env):
    assert many(env, 12, seats=10) == 10


# ------------------------------------------------------------------------------------------------ sending, restarts
def test_a_refused_confirmation_is_repeated_and_books_once(env):
    ready(env)
    press(env, "Mon, 18 January")
    env.meta.next_send = [REFUSED]
    press(env, "10:00")
    assert run_row(env)["state"] == "failed" and len(bookings(env)) == 1
    press(env, "10:00")
    assert texts(env)[-2:] == ["See you Mon, 18 January, 10:00 (Berlin)", "booked exit"] and len(bookings(env)) == 1


def test_an_unclear_confirmation_is_not_repeated(env):
    ready(env)
    press(env, "Mon, 18 January")
    env.meta.next_send = [LOST]
    press(env, "10:00")
    count = len(sent(env))
    press(env, "10:00")
    assert len(sent(env)) == count and len(bookings(env)) == 1


def test_a_restart_in_every_waiting_state(env):
    ready(env, reminders=[60], reminder_text="Soon: {{booking.starts_at_text}}")
    env.worker.recover()
    press(env, "Mon, 18 January", drain=False)
    env.worker.recover()
    env.drain()
    env.worker.recover()
    press(env, "10:00", drain=False)
    env.worker.recover()
    env.drain()
    assert len(bookings(env)) == 1 and texts(env)[-1] == "booked exit"
    env.worker.recover()
    env.clock.t = MONDAY_10 - HOUR
    env.drain()
    env.worker.recover()
    env.drain()
    assert texts(env)[-1] == "Soon: Mon, 18 January, 10:00 (Berlin)" and len(sent(env)) == 5


def test_a_crash_between_the_mark_and_the_answer(env):
    ready(env)
    press(env, "Mon, 18 January", drain=False)
    while not env.store.q("SELECT 1 FROM jobs WHERE status='pending' AND kind='send_dm'"):
        assert env.worker.tick()
    env.store.q("UPDATE jobs SET status='sending', attempts=1 WHERE status='pending' AND kind='send_dm'")
    env.worker.recover()
    env.drain()
    assert len(sent(env)) == 1 and bookings(env) == []
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='unconfirmed'")["n"] == 1


def test_a_takeover_holds_the_list_and_the_reminder(env):
    ready(env, node={"timeout_s": 60}, **REMIND)
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=True, until=None, now=env.clock())
    env.run_for(120)
    assert texts(env) == ["Which day?"]
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=False, until=None, now=env.clock())
    env.drain()
    assert texts(env)[-1] == "timeout exit"
    hand(env, "2027-01-18T10:00")
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=True, until=None, now=env.clock())
    env.clock.t = MONDAY_10 - HOUR
    env.drain()
    assert texts(env)[-1] == "timeout exit"
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=False, until=None, now=env.clock())
    env.drain()
    assert texts(env)[-1].startswith("Soon")


def test_erasure_while_waiting(env):
    ready(env)
    press(env, "Mon, 18 January")
    press(env, "10:00")
    assert erase_contact(env.store, USER, now=env.clock())
    assert bookings(env) == [(MONDAY_10, None, "confirmed")]
    assert not env.store.q("SELECT 1 FROM jobs WHERE status='pending'")
    assert all(USER not in str(tuple(row)) for row in env.store.q("SELECT * FROM events"))


# ------------------------------------------------------------------------------------------------ my bookings
def test_a_person_cancels_a_booking(env):
    ready(env, node=MANAGE, reminders=[60], reminder_text="Soon")
    assert texts(env) == ["You have no bookings", "none exit"]
    hand(env, "2027-01-18T10:00")
    hand(env, "2027-01-18T12:00")
    env.clock.advance(700)
    say(env, "go", "again")
    assert texts(env)[-1] == ("Your bookings:\n\nHaircut: Mon, 18 January, 10:00 (Berlin)\n"
                              "Haircut: Mon, 18 January, 12:00 (Berlin)")
    assert titles(sent(env)[-1]) == ["Cancel 18 Jan 10:00", "Cancel 18 Jan 12:00", "Keep"]
    press(env, "Cancel 18 Jan 10:00")
    assert texts(env)[-2:] == ["It is cancelled", "none exit"]
    assert [state for _, _, state in bookings(env)] == ["cancelled", "confirmed"]
    alert = json.loads(env.store.q("SELECT meta FROM events WHERE type='owner_alert' ORDER BY id")[-1]["meta"])["text"]
    assert alert == "A person cancelled a booking: Haircut, Mon, 18 January, 10:00 (Berlin)"
    env.clock.t = MONDAY_10 + HOUR
    env.drain()
    assert texts(env).count("Soon") == 1            # the reminder of the other booking


def test_a_person_keeps_a_booking_or_it_is_gone_already(env):
    ready(env, node=MANAGE)
    row = hand(env, "2027-01-18T10:00")
    env.clock.advance(700)
    say(env, "go", "again")
    booking.decide(env.store, row["id"], "cancelled", now=env.clock())
    press(env, "Cancel 18 Jan 10:00")
    assert texts(env)[-2:] == ["You have no bookings", "none exit"]
    hand(env, "2027-01-18T11:00")
    env.clock.advance(700)
    say(env, "go", "third")
    press(env, "Keep")
    assert texts(env)[-1] == "booked exit" and len(bookings(env, "confirmed")) == 1


def later(env, kind, seconds=30):
    """The waiting job of this kind was put off, as after a refusal of the network or by the hourly cap."""
    env.store.q("UPDATE jobs SET due_at=due_at+? WHERE status='pending' AND kind=?", (seconds, kind))


def until(env, state, kind):
    while not env.store.q("SELECT 1 FROM jobs WHERE status=? AND kind=?", (state, kind)):
        assert env.worker.tick()


def test_a_new_run_does_not_take_away_the_answer_about_a_stored_booking(env):
    ready(env)
    press(env, "Mon, 18 January")
    press(env, "10:00", drain=False)
    until(env, "pending", "send_dm")
    assert len(bookings(env)) == 1
    later(env, "send_dm")
    say(env, "go", "again")
    assert texts(env)[-1] == "Which day?"
    env.clock.advance(31)
    env.drain()
    assert texts(env)[-2:] == ["See you Mon, 18 January, 10:00 (Berlin)", "booked exit"]
    press(env, "Mon, 18 January", [m for m in sent(env) if m.get("quick_replies")][-1])
    assert titles(sent(env)[-1])[:2] == ["11:00", "12:00"]          # and the later run still works


def test_a_new_run_does_not_take_away_the_answer_about_a_cancellation(env):
    ready(env, node=MANAGE)
    hand(env, "2027-01-18T10:00")
    env.clock.advance(700)
    say(env, "go", "again")
    press(env, "Cancel 18 Jan 10:00", drain=False)
    until(env, "pending", "send_dm")
    later(env, "send_dm")
    hand(env, "2027-01-18T11:00")
    env.clock.advance(10)
    say(env, "go", "third")
    env.clock.advance(31)
    env.drain()
    assert texts(env)[-2:] == ["It is cancelled", "none exit"]


def test_a_press_that_waits_does_not_book_after_a_new_run(env):
    ready(env)
    press(env, "Mon, 18 January")
    with env.store.tx() as c:                       # the press is taken, its step has not run yet
        assert postback(c, contact_id=USER, payload=sent(env)[-1]["quick_replies"][0]["payload"], now=env.clock())
    assert run_row(env)["state"] == "running"
    later(env, "run_step")
    say(env, "go", "again")
    env.clock.advance(31)
    env.drain()
    assert bookings(env) == [] and texts(env)[-1] == "Which day?"


def test_a_refused_answer_is_repeated_after_a_new_run(env):
    ready(env)
    press(env, "Mon, 18 January")
    times = sent(env)[-1]
    env.meta.next_send = [REFUSED]
    press(env, "10:00", times)
    env.clock.advance(700)
    say(env, "go", "again")
    days = sent(env)[-1]
    press(env, "10:00", times)
    assert texts(env)[-2:] == ["See you Mon, 18 January, 10:00 (Berlin)", "booked exit"] and len(bookings(env)) == 1
    press(env, "Mon, 18 January", days)
    assert titles(sent(env)[-1])[:2] == ["11:00", "12:00"]


def test_only_one_list_works_when_the_booking_behind_a_refused_answer_is_gone(env):
    ready(env)
    press(env, "Mon, 18 January")
    times = sent(env)[-1]
    env.meta.next_send = [REFUSED]
    press(env, "10:00", times)
    env.clock.advance(700)
    say(env, "go", "again")
    press(env, "Mon, 18 January")
    newer = sent(env)[-1]
    booking.decide(env.store, 1, "cancelled", now=env.clock())
    press(env, "10:00", times)                      # the earlier run offers the days again
    assert texts(env)[-1].endswith("Which day?") and titles(sent(env)[-1]) == DAY_ROW
    press(env, "11:00", newer)
    assert len(bookings(env)) == 1                  # so the buttons of the later one are old now


def choices(env, most):
    with env.store.tx() as c:
        Store.set_state(c, booking.CHOICES_KEY, most)


@pytest.mark.parametrize("ru", [False, True])
def test_visits_to_two_services_at_one_time_can_be_told_apart(env, ru):
    ready(env, node={**MANAGE, "manage_text": "Ваши записи:"} if ru else MANAGE)
    booking.create_service(env.store, {**body(), "title": "Haircut for children"}, now=env.clock())
    for service in ("service1", "service2"):
        booking.create_booking(env.store, {"service": service, "starts_at": "2027-01-18T10:00", "contact_id": USER},
                               now=env.clock())
    env.clock.advance(700)
    say(env, "go", "again")
    lines, buttons = texts(env)[-1].split("\n")[2:], titles(sent(env)[-1])
    assert [line.partition(",")[0] for line in lines] == (
        ["1. Haircut: пн", "2. Haircut for children: пн"] if ru else ["1. Haircut: Mon", "2. Haircut for children: Mon"])
    assert buttons[:2] == (["Отменить 1: 18.01", "Отменить 2: 18.01"] if ru else ["Cancel 1: 18 Jan", "Cancel 2: 18 Jan"])
    press(env, buttons[1])
    assert [state for _, _, state in bookings(env)] == ["confirmed", "cancelled"]


def test_the_numbers_go_on_over_the_pages(env):
    ready(env, node=MANAGE, days={"mon": [["00:00", "24:00"]]})
    booking.create_service(env.store, body(days={"mon": [["00:00", "24:00"]]}), now=env.clock())
    for hour in range(4, 23):
        booking.create_booking(env.store, {"service": f"service{hour % 2 + 1}", "starts_at": f"2027-01-18T{hour:02}:00",
                                           "contact_id": USER}, now=env.clock())
    env.clock.advance(700)
    say(env, "go", "again")
    press(env, "More")
    first = titles(sent(env)[-1])[0]
    assert texts(env)[-1].split("\n")[2].startswith("12. ") and first == "Cancel 12: 18 Jan"
    assert all(len(title) <= 20 for message in sent(env) for title in titles(message))


@pytest.mark.parametrize("most", [10, 13])
def test_many_bookings_come_in_pages(env, most):
    ready(env, node=MANAGE, days={"mon": [["00:00", "24:00"]]})
    choices(env, most)
    for hour in range(4, 23):
        hand(env, f"2027-01-18T{hour:02}:00")
    env.clock.advance(700)
    say(env, "go", "again")
    seen = []
    for _ in range(4):
        message = sent(env)[-1]
        buttons = titles(message)
        assert len(buttons) <= most and buttons[-2:] == ["Keep", "More"] and len(message["text"].encode()) <= 1000
        shown = [title.removeprefix("Cancel 18 Jan ") for title in buttons[:-2]]
        assert [line.partition("January, ")[2][:5] for line in message["text"].split("\n")[2:]] == shown
        if seen and shown[0] == seen[0]:
            break
        seen += shown
        press(env, "More")
    assert seen == [f"{hour:02}:00" for hour in range(4, 23)]
    press(env, "More")
    press(env, titles(sent(env)[-1])[0])
    assert len(bookings(env, "cancelled")) == 1 and texts(env)[-2:] == ["It is cancelled", "none exit"]


def test_long_titles_come_in_pages_too(env):
    ready(env, node={**MANAGE, "manage_text": "Ваши записи " + "я" * 330}, title="Ж" * 60)
    for time in ("10:00", "11:00", "12:00"):
        hand(env, f"2027-01-18T{time}")
    env.clock.advance(700)
    say(env, "go", "again")
    seen = []
    for _ in range(3):
        message = sent(env)[-1]
        assert len(message["text"].encode()) <= 1000 and titles(message)[-2:] == ["Оставить", "Ещё"]
        seen += titles(message)[:-2]
        press(env, "Ещё")
    assert seen == [f"Отменить 18.01 {time}" for time in ("10:00", "11:00", "12:00")]
    press(env, "Оставить")
    assert texts(env)[-1] == "booked exit" and len(bookings(env, "confirmed")) == 3


# ------------------------------------------------------------------------------------------------ reminders
REMIND = {"reminders": [1440, 60], "reminder_text": "Soon: {{booking.starts_at_text}}"}


def book(env, title="10:00"):
    press(env, "Mon, 18 January")
    press(env, title)


def reminders(env, booking_id=1):
    rows, _ = booking.list_bookings(env.store, now=env.clock(), since=0, until=2e9, state=None, limit=9, offset=0)
    return [(item["minutes"], item["state"]) for row in rows if row["id"] == booking_id for item in row["reminders"]]


def test_a_reminder_is_sent_in_time(env):
    ready(env, **REMIND)
    book(env)
    assert reminders(env) == [(60, "planned")]      # a day before is over already
    env.clock.t = MONDAY_10 - HOUR - 1
    env.drain()
    assert texts(env)[-1] == "booked exit"
    env.clock.advance(1)
    env.drain()
    assert texts(env)[-1] == "Soon: Mon, 18 January, 10:00 (Berlin)" and reminders(env) == [(60, "sent")]
    assert env.store.q("SELECT text FROM messages ORDER BY id")[-1]["text"] == texts(env)[-1]


def test_a_reminder_after_the_window_is_not_sent(env):
    ready(env, days={"tue": [["15:00", "16:00"]]}, days_ahead=3, reminders=[60], reminder_text="Soon")
    press(env, "Tue, 19 January")
    press(env, "15:00")
    assert reminders(env) == [(60, "window_closed")]                # said at once, while it is still planned
    env.clock.t = at("2027-01-19T14:00")
    env.drain()
    assert "Soon" not in texts(env) and reminders(env) == [(60, "window_closed")]


def test_a_new_message_opens_the_window_for_the_reminder(env):
    ready(env, days={"tue": [["15:00", "16:00"]]}, days_ahead=3, reminders=[60], reminder_text="Soon")
    press(env, "Tue, 19 January")
    press(env, "15:00")
    env.clock.t = at("2027-01-19T08:00")
    say(env, "thanks", "m9")
    assert reminders(env) == [(60, "planned")]
    env.clock.t = at("2027-01-19T14:00")
    env.drain()
    assert texts(env)[-1] == "Soon" and reminders(env) == [(60, "sent")]


def test_a_cancelled_booking_and_a_stop_end_the_reminders(env):
    ready(env, **REMIND)
    book(env)
    assert booking.decide(env.store, 1, "cancelled", now=env.clock())["reminders"] == []
    assert env.store.q1("SELECT COUNT(*) n FROM jobs WHERE status='pending'")["n"] == 0
    env.clock.advance(700)
    say(env, "go", "again")
    book(env, "11:00")
    say(env, "stop", "bye")
    env.clock.t = MONDAY_10
    env.drain()
    assert not [text for text in texts(env) if text.startswith("Soon")]


def test_a_reminder_that_is_late_does_not_come_after_the_start(env):
    ready(env, **REMIND)
    book(env)
    env.clock.t = MONDAY_10 + 5
    env.drain()
    assert texts(env)[-1] == "booked exit" and reminders(env) == [(60, "not_sent")]


def test_a_takeover_in_the_last_moment_holds_the_reminder(env, monkeypatch):
    ready(env, **REMIND)
    book(env)
    env.clock.t = MONDAY_10 - HOUR
    preflight = env.engine._preflight

    def taken_over(job):
        with env.store.tx() as c:
            inbox.set_pause(c, USER, paused=True, until=None, now=env.clock())
        return preflight(job)

    monkeypatch.setattr(env.engine, "_preflight", taken_over)
    env.worker.tick()
    assert texts(env)[-1] == "booked exit" and reminders(env) == [(60, "planned")]


def test_a_cancellation_in_the_last_moment_stops_the_reminder(env, monkeypatch):
    ready(env, **REMIND)
    book(env)
    env.clock.t = MONDAY_10 - HOUR
    preflight = env.engine._preflight

    def cancelled(job):
        out = preflight(job)
        booking.decide(env.store, 1, "cancelled", now=env.clock())
        return out

    monkeypatch.setattr(env.engine, "_preflight", cancelled)
    env.worker.tick()
    monkeypatch.undo()
    env.drain()
    assert texts(env)[-1] == "booked exit"
    row = env.store.q1("SELECT status, result FROM jobs WHERE dedupe_key='booking_reminder:1:60'")
    assert tuple(row) == ("cancelled", "booking cancelled")


def test_a_cancelled_booking_leaves_no_reminder_in_the_conversation(env):
    ready(env, **REMIND)
    book(env)
    env.clock.t = MONDAY_10 - HOUR
    env.meta.next_send = [(400, {"error": {"code": 613, "message": "slow down"}})]
    env.drain()
    status = "SELECT m.status FROM messages m JOIN jobs j ON j.id=m.job_id WHERE j.dedupe_key='booking_reminder:1:60'"
    assert [row[0] for row in env.store.q(status)] == ["queued"] and reminders(env) == [(60, "planned")]
    booking.decide(env.store, 1, "cancelled", now=env.clock())
    assert [row[0] for row in env.store.q(status)] == ["cancelled"]


def test_a_reminder_without_text_is_named(env):
    ready(env, reminders=[60], reminder_text="{{contact.email}}")
    book(env)
    assert reminders(env) == [(60, "not_sendable")]
    env.clock.t = MONDAY_10 - HOUR
    env.drain()
    assert texts(env)[-1] == "booked exit"


def test_the_owner_learns_that_the_text_was_empty(env):
    ready(env, **{**CONFIRM, "confirmed_text": "{{contact.email}}"})
    book(env)
    count = len(sent(env))
    out = booking.decide(env.store, 1, "confirmed", now=env.clock())
    env.drain()
    assert (out["state"], out["notice"]) == ("confirmed", "not_sendable") and len(sent(env)) == count


# ------------------------------------------------------------------------------------------------ the owner
CONFIRM = {"confirm": True, "confirmed_text": "Confirmed: {{booking.starts_at_text}}", "cancelled_text": "Sorry, no",
           "reminders": [60], "reminder_text": "Soon"}


def test_the_owner_confirms(env):
    ready(env, **CONFIRM)
    book(env)
    assert texts(env)[-2:] == ["I will confirm it soon", "booked exit"] and bookings(env, "pending")
    assert reminders(env) == []
    alert = json.loads(env.store.q1("SELECT meta FROM events WHERE type='owner_alert'")["meta"])["text"]
    assert alert.startswith("New booking, waiting for your confirmation: ")
    out = booking.decide(env.store, 1, "confirmed", now=env.clock())
    assert (out["state"], out["notice"]) == ("confirmed", "queued") and reminders(env) == [(60, "planned")]
    env.drain()
    assert texts(env)[-1] == "Confirmed: Mon, 18 January, 10:00 (Berlin)"
    with pytest.raises(booking.BookingError, match="already decided"):
        booking.decide(env.store, 1, "confirmed", now=env.clock())


def test_the_owner_cancels_and_the_place_is_free_again(env):
    ready(env, **CONFIRM)
    book(env)
    assert booking.decide(env.store, 1, "cancelled", now=env.clock())["notice"] == "queued"
    env.drain()
    assert texts(env)[-1] == "Sorry, no"
    env.clock.advance(700)
    say(env, "go", "again")
    press(env, "Mon, 18 January")
    assert titles(sent(env)[-1])[:3] == SLOTS


def test_the_owner_learns_that_nothing_could_be_sent(env):
    ready(env, days={"tue": [["15:00", "16:00"]]}, days_ahead=3, **CONFIRM)
    press(env, "Tue, 19 January")
    press(env, "15:00")
    env.clock.advance(86_400)
    count = len(sent(env))
    assert booking.decide(env.store, 1, "confirmed", now=env.clock())["notice"] == "window_closed"
    say(env, "stop", "bye")
    assert booking.decide(env.store, 1, "cancelled", now=env.clock())["notice"] == "stopped"
    env.drain()
    assert len(sent(env)) == count


# ------------------------------------------------------------------------------------------------ outdated messages
def held(env, title="10:00"):
    """The person has taken a time, and the answer about it waits: the account sends nothing for a while."""
    press(env, "Mon, 18 January")
    press(env, title, drain=False)
    until(env, "pending", "send_dm")
    later(env, "send_dm")


def message_states(env, text):
    return [row["status"] for row in env.store.q("SELECT status FROM messages WHERE text GLOB ?", (text + "*",))]


def test_a_confirmation_of_the_owner_is_dropped_when_the_visit_is_cancelled(env):
    ready(env, **CONFIRM)
    book(env)
    booking.decide(env.store, 1, "confirmed", now=env.clock())
    booking.decide(env.store, 1, "cancelled", now=env.clock())
    env.drain()
    assert texts(env)[-1] == "Sorry, no" and not [text for text in texts(env) if text.startswith("Confirmed")]
    assert message_states(env, "Confirmed") == ["cancelled"] and message_states(env, "Sorry") == ["delivered"]


def test_the_answer_of_the_step_is_dropped_when_the_visit_is_cancelled(env):
    ready(env)
    held(env)
    booking.decide(env.store, 1, "cancelled", now=env.clock())
    count = len(sent(env))
    env.clock.advance(31)
    env.drain()
    run = run_row(env)
    assert len(sent(env)) == count and message_states(env, "See you") == ["cancelled"]
    assert (run["state"], run["error"]) == ("cancelled", "booking_changed")        # nothing waits, nothing goes on
    assert "_wait" not in json.loads(run["data"]) and "_booking" not in json.loads(run["data"])
    assert not env.store.q("SELECT 1 FROM jobs WHERE status IN ('pending','sending')")
    env.clock.advance(700)
    say(env, "go", "again")
    assert texts(env)[-1] == "Which day?"


def test_an_answer_that_was_put_off_by_the_messenger_is_dropped_too(env):
    ready(env)
    press(env, "Mon, 18 January")
    call = env.engine.graph.dm_text

    def cancelled(*args):
        env.engine.graph.dm_text = call
        booking.decide(env.store, 1, "cancelled", now=env.clock())
        env.meta.next_send = [(400, {"error": {"code": 613, "message": "slow down"}})]
        return call(*args)

    env.engine.graph.dm_text = cancelled
    press(env, "10:00")
    env.run_for(7200, step=600)
    assert "booked exit" not in texts(env) and run_row(env)["state"] == "cancelled"


def test_a_visit_the_owner_confirms_first_is_not_called_unconfirmed(env):
    ready(env, **CONFIRM)
    held(env)
    booking.decide(env.store, 1, "confirmed", now=env.clock())
    env.clock.advance(31)
    env.drain()
    assert "I will confirm it soon" not in texts(env)
    assert texts(env)[-3:] == ["Confirmed: Mon, 18 January, 10:00 (Berlin)",
                               "See you Mon, 18 January, 10:00 (Berlin)", "booked exit"]
    assert run_row(env)["state"] == "done" and len(bookings(env)) == 1


def test_an_outdated_answer_under_a_takeover(env):
    ready(env, **CONFIRM)
    held(env)
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=True, until=None, now=env.clock())
    booking.decide(env.store, 1, "confirmed", now=env.clock())
    env.clock.advance(31)
    env.drain()
    assert texts(env)[-1].startswith("Confirmed")
    with env.store.tx() as c:
        inbox.set_pause(c, USER, paused=False, until=None, now=env.clock())
    env.drain()
    assert texts(env)[-2:] == ["See you Mon, 18 January, 10:00 (Berlin)", "booked exit"]


def test_the_message_of_the_owner_is_his_in_the_conversation(env):
    ready(env, **CONFIRM)
    book(env)
    booking.decide(env.store, 1, "confirmed", now=env.clock())
    env.drain()
    rows = env.store.q("SELECT text, author_type FROM messages WHERE direction='out' ORDER BY id")
    assert [row["author_type"] for row in rows] == ["automation"] * (len(rows) - 1) + ["agent"]
    assert rows[-1]["text"].startswith("Confirmed")


# ------------------------------------------------------------------------------------------------ another time zone
@pytest.mark.parametrize("own", [True, False])
def test_a_time_of_the_old_time_zone_does_not_book(env, own):
    week = {"mon": [["08:00", "20:00"]]}
    if not own:
        hours.save(env.store, {"timezone": "Europe/Berlin", "days": week})
    ready(env, days=week, step=240, **({} if own else {"hours": None}))
    press(env, "Mon, 18 January")
    old = sent(env)[-1]
    assert titles(old) == ["08:00", "12:00", "16:00", "Another day"]
    there = {"timezone": "Asia/Dubai", "days": week}               # 12:00 in Berlin is 15:00 there
    if own:
        booking.update_service(env.store, "service1", {**body(days_ahead=2, step=60), "hours": there}, now=env.clock())
    else:
        hours.save(env.store, there)
        booking.update_service(env.store, "service1", {**body(days_ahead=2, step=60), "hours": None}, now=env.clock())
    press(env, "12:00", old)
    assert bookings(env) == []
    assert texts(env)[-1] == "What time?\n\nMon, 18 January. Time zone: Dubai" and titles(sent(env)[-1])[0] == "08:00"
    press(env, "12:00")
    assert bookings(env) == [(at("2027-01-18T12:00", "Asia/Dubai"), USER, "confirmed")]


# ------------------------------------------------------------------------------------------------ conditions
def test_conditions_and_texts(env):
    env.clock.t = SUNDAY
    booking.create_service(env.store, body(), now=SUNDAY)
    publish(env, graph_spec({
        "first": {"type": "condition", "else": "no", "branches": [
            {"when": {"field": "booking.service1.active", "op": "is_true"}, "next": "yes"}]},
        "yes": text_node("We meet {{booking.service1.starts_at_text}}"), "no": text_node("No booking")}))
    say(env, "go", "one")
    hand(env, "2027-01-18T10:00")
    env.clock.advance(700)
    say(env, "go", "two")
    assert texts(env) == ["No booking", "We meet Mon, 18 January, 10:00 (Berlin)"]


def test_a_text_without_a_run_names_the_next_visit(env):
    ready(env)
    book(env)
    hand(env, "2027-01-18T12:00")
    with env.store.tx() as c:
        run_id = c.execute("SELECT run_id FROM bookings WHERE id=1").fetchone()[0]
        for run, hour in ((None, 10), (run_id, 10), (run_id + 1, 10)):
            found = booking.context(c, USER, now=env.clock(), text="x", run_id=run)
            assert found["service1.starts_at_text"] == f"Mon, 18 January, {hour}:00 (Berlin)"
        c.execute("UPDATE bookings SET run_id=? WHERE id=2", (run_id + 1,))
        found = booking.context(c, USER, now=env.clock(), text="x", run_id=run_id + 1)
    assert found["service1.starts_at_text"] == "Mon, 18 January, 12:00 (Berlin)"


def test_a_service_of_a_published_flow_stays(env):
    ready(env)
    publish(env, graph_spec({"first": {"type": "condition", "else": "no", "branches": [
        {"when": {"field": "booking.service1.active", "op": "is_false"}, "next": "yes"}]},
        "yes": text_node("free"), "no": text_node("No")}, flow_id="asks", word="ask"))
    with pytest.raises(booking.BookingError) as exc:
        booking.delete_service(env.store, "service1", now=env.clock())
    assert exc.value.code == "used_by_flow" and {item["path"] for item in exc.value.details} == {
        "/flows/flow", "/flows/asks"}
    env.store.q("UPDATE flow_defs SET active_version=NULL WHERE id='flow'")
    with pytest.raises(booking.BookingError, match="asks"):
        booking.delete_service(env.store, "service1", now=env.clock())
    env.store.q("UPDATE flow_defs SET active_version=NULL")
    booking.delete_service(env.store, "service1", now=env.clock())
    assert booking.list_services(env.store, now=env.clock()) == []


def test_a_service_that_is_gone(env):
    ready(env)
    press(env, "Mon, 18 January")
    publish(env, graph_spec({"first": {"type": "condition", "else": "no", "branches": [
        {"when": {"field": "booking.service1.active", "op": "is_false"}, "next": "yes"}]},
        "yes": text_node("Not booked"), "no": text_node("Else")}, flow_id="asks", word="ask"))
    env.store.q("UPDATE booking_services SET deleted_at=1")         # an older server let a used service go
    press(env, "10:00")
    assert texts(env)[-2:] == ["Nothing is free", "none exit"]
    say(env, "ask", "ask1")
    assert texts(env)[-1] == "Not booked"


# ------------------------------------------------------------------------------------------------ the validator
def errors(**change):
    with pytest.raises(ValidationError) as exc:
        parse_spec(flow(**change))
    return [error["path"] for error in exc.value.errors]


@pytest.mark.parametrize("change,path", [
    ({"service": None}, "service"), ({"service": "a b"}, "service"), ({"day_text": None}, "day_text"),
    ({"time_text": " "}, "time_text"), ({"day_text": "x" * 701}, "day_text"), ({"none_text": "x" * 701}, "none_text"),
    ({"confirmed_text": "{{booking.service1.active}}"}, "confirmed_text"), ({"pending_text": None}, "pending_text"),
    ({"timeout_s": 59}, "timeout_s"), ({"booked": "ghost"}, "booked"), ({"booked": None}, "booked"),
    ({"timeout": "ghost"}, "timeout"), ({"manage": 1}, "manage"), ({"manage": True}, "manage_text")])
def test_validator_points_at_the_field(change, path):
    assert f"/nodes/first/{path}" in errors(**change)


def test_validator_accepts_loops_through_a_press_but_not_at_once(env):
    parse_spec(flow(timeout="first", none=None))
    parse_spec(flow(MANAGE))
    assert errors(none="first")
    spec = flow()
    spec["triggers"][0]["type"] = "comment_keyword"
    with pytest.raises(ValidationError, match="first_reply"):
        parse_spec(spec)


def test_a_flow_names_a_service_that_exists(env):
    with pytest.raises(FlowError, match="this service does not exist"):
        publish(env, flow())


def test_a_text_names_a_service_that_exists(env):
    booking.create_service(env.store, body(), now=SUNDAY)
    spec = graph_spec({"first": {**text_node("See booking.com. We meet {{booking.service1.starts_at_text}}"),
                                 "next": "send"},
                       "send": {"type": "action", "next": "end", "actions": [{
                           "type": "http_request", "method": "POST", "url": "https://shop.example/hook",
                           "body": {"when": ["{{ booking.service2.starts_at_text }}"]}}]}})
    with pytest.raises(FlowError) as exc:
        publish(env, spec)
    assert [(item["path"], item["message"]) for item in exc.value.details] == [
        ("/nodes/send/actions/0/body/when/0", "this service does not exist")]
    booking.create_service(env.store, body(), now=SUNDAY)
    flow_defs.publish(env.store, "flow", now=env.clock())
    env.store.q("UPDATE booking_services SET deleted_at=1 WHERE id='service1'")
    with pytest.raises(FlowError) as exc:
        flow_defs.publish(env.store, "flow", now=env.clock())
    assert [item["path"] for item in exc.value.details] == ["/nodes/first/blocks/0/text"]


def test_the_check_knows_the_node(env):
    assert not [item for item in check(flow()) if "first" in str(item) and item["rule"] == "window"]


# ------------------------------------------------------------------------------------------------ the simulator
def talk(result):
    return [(message["text"], [reply["title"] for reply in message.get("quick_replies", ())])
            for message in result["messages"]]


def test_the_simulator_agrees_with_a_live_run(env):
    ready(env)
    take(env)
    with env.store.tx() as c:
        desk = booking.load_desk(c, now=env.clock())
    book(env, "11:00")
    presses = ["day:2027-01-18", f"time:{at('2027-01-18T11:00')}"]
    result = simulate(flow(), {"event": {"type": "dm"}, "now": SUNDAY, "presses": presses}, desk=desk)
    live = [(message["text"], titles(message)) for message in sent(env)]
    assert result["state"] == "done"
    assert [text for text, _ in talk(result)][-2:] == [text for text, _ in live][-2:]
    assert talk(result)[1] == ("What time?\n\nMon, 18 January. Time zone: Berlin", ["11:00", "12:00", "Another day"])
    assert desk.mine == [] and len(desk.services["service1"].visits) == 1                   # nothing is booked


def test_the_simulator_waits_times_out_and_refuses_an_unknown_press(env):
    ready(env)
    with env.store.tx() as c:
        desk = booking.load_desk(c, now=env.clock())

    def run(*presses, spec=None, now=SUNDAY, **more):
        inputs = {"event": {"type": "dm"}, "now": now, "presses": list(presses), **more}
        return simulate(spec or flow(), inputs, desk=desk)

    assert run()["state"] == "waiting" and run()["trace"][-1]["node_id"] == "first"
    assert run("timeout")["messages"][-1]["text"] == "timeout exit"
    assert run("none")["messages"][-1]["text"] == "none exit"
    assert run("time:1")["state"] == "failed"
    late = run(now=at("2027-01-19T12:00"))
    assert [text for text, _ in talk(late)] == ["Nothing is free", "none exit"]
    mine = run("cancel:1", spec=flow(MANAGE), bookings={"service1": MONDAY_10})
    assert [text for text, _ in talk(mine)][-2:] == ["It is cancelled", "none exit"]
    with pytest.raises(ValidationError):
        run(bookings={"ghost": MONDAY_10})
    with pytest.raises(ValidationError):
        run(bookings={"service1": "soon"})
    assert [text for text, _ in talk(simulate(flow(), {"event": {"type": "dm"}}))] == ["Nothing is free", "none exit"]


def test_the_simulator_tells_two_bookings_apart(env):
    ready(env)
    spec = flow(booked="again")
    spec["nodes"]["again"] = {**NODE, "booked": "list"}
    spec["nodes"]["list"] = MANAGE
    with env.store.tx() as c:
        desk = booking.load_desk(c, now=env.clock())
    presses = ["day:2027-01-18", f"time:{MONDAY_10}", "day:2027-01-18", f"time:{MONDAY_10 + HOUR}"]
    result = simulate(spec, {"event": {"type": "dm"}, "now": SUNDAY, "presses": presses}, desk=desk)
    first, second = [reply["id"] for reply in result["messages"][-1]["quick_replies"]][:2]
    assert first != second
    result = simulate(spec, {"event": {"type": "dm"}, "now": SUNDAY, "presses": [*presses, second]}, desk=desk)
    assert result["state"] == "done" and result["messages"][-2]["text"] == "It is cancelled"


@pytest.mark.parametrize("now", [10**20, 1e300, 253_402_300_799, -10**20])
def test_the_simulator_refuses_a_time_outside_of_the_calendar(env, now):
    ready(env)
    with running(env) as call:
        for path, more in (("/api/v1/flows/flow/simulate", None), ("/api/v1/flows/simulate", flow())):
            inputs = {"event": {"type": "dm"}, "now": now}
            status, answer = call("POST", path, inputs if more is None else {"spec": more, "inputs": inputs})
            assert status == 422 and [item["path"] for item in answer["error"]["details"]] == ["/now"]


@pytest.mark.parametrize("field", ["booking", "booking."])
def test_a_draft_with_an_unfinished_path_is_saved(env, field):
    spec = graph_spec({"first": {"type": "condition", "else": "no", "branches": [
        {"when": {"field": field, "op": "exists"}, "next": "no"}]}, "no": text_node("No")})
    with running(env) as call:
        status, answer = call("POST", "/api/v1/flows", spec)
        assert status == 201 and "this service does not exist" not in json.dumps(answer)


def test_the_api_and_the_agent_see_the_real_times(env):
    ready(env)
    take(env)
    with running(env) as call:
        answer = call("POST", "/api/v1/flows/flow/simulate",
                      {"event": {"type": "dm"}, "now": SUNDAY, "presses": ["day:2027-01-18"]})[1]["data"]
        assert talk(answer)[-1][1] == ["11:00", "12:00", "Another day"]
        agent = mcp.Tools(mcp.Api(call.url, call.token))
        first = agent.simulate_flow("flow", event="dm")                                     # by the clock of today
        assert first["last_step"] in ("first", "no") and first["conversation"][0]["after_seconds"] == 0
    assert len(bookings(env)) == 1


# ------------------------------------------------------------------------------------------------ other messengers
def open_all_day(e):
    e.clock.t = SUNDAY
    booking.create_service(e.store, body(days={"mon": [["08:00", "20:00"]]}, duration=30), now=SUNDAY)
    publish(e, flow())


def test_telegram_pages(tmp_path):
    e = channel_env(tmp_path, "telegram", account_id="7000001", token="7000001:AA", app_secret="")
    try:
        open_all_day(e)
        person = {"id": 555, "is_bot": False, "first_name": "Ann"}
        e.feed({"update_id": 1, "message": {"message_id": 1, "date": int(e.clock()), "text": "go", "from": person,
                                            "chat": {"id": 555, "type": "private"}}})
        e.drain()

        def rows():
            body = [body for _, url, body in e.net.calls if url.endswith("/sendMessage")][-1]
            return [button for row in body["reply_markup"]["inline_keyboard"] for button in row]

        def tap(title, update):
            data = next(button["callback_data"] for button in rows() if button["text"] == title)
            e.clock.advance(1)
            e.feed({"update_id": update, "callback_query": {
                "id": f"cb{update}", "from": person, "chat_instance": "1", "data": data,
                "message": {"message_id": update, "date": int(e.clock()), "chat": {"id": 555, "type": "private"}}}})
            e.drain()

        tap("Mon, 18 January", 2)
        assert len(rows()) == 10 and [button["text"] for button in rows()][-3:] == ["11:30", "Another day", "More"]
        tap("More", 3)
        tap("12:30", 4)
        assert [row["starts_at"] for row in e.store.q("SELECT * FROM bookings")] == [at("2027-01-18T12:30")]
    finally:
        e.store.close()


def test_whatsapp_pages(tmp_path):
    e = channel_env(tmp_path, "whatsapp", account_id="106540352242922")
    try:
        open_all_day(e)

        def hook(number, **message):
            e.clock.advance(1)
            e.feed({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{
                "field": "messages", "value": {
                    "messaging_product": "whatsapp", "metadata": {"phone_number_id": "106540352242922"},
                    "contacts": [{"profile": {"name": "Ann"}, "wa_id": "16505550123"}],
                    "messages": [{"from": "16505550123", "id": f"wamid.{number}", "timestamp": str(int(e.clock())),
                                  **message}]}}]}]})
            e.drain()

        def choices():
            action = [body for _, url, body in e.net.calls
                      if url.endswith("/messages") and "interactive" in body][-1]["interactive"]["action"]
            if "sections" in action:
                return [(row["id"], row["title"]) for section in action["sections"] for row in section["rows"]]
            return [(button["reply"]["id"], button["reply"]["title"]) for button in action["buttons"]]

        def tap(title, number, kind):
            key = next(key for key, name in choices() if name == title)
            hook(number, type="interactive", interactive={"type": kind, kind: {"id": key, "title": title}})

        hook(1, type="text", text={"body": "go"})
        tap("Mon, 18 January", 2, "button_reply")
        assert len(choices()) == 10 and choices()[-1][1] == "More"
        tap("More", 3, "list_reply")
        tap("12:30", 4, "list_reply")
        assert [row["starts_at"] for row in e.store.q("SELECT * FROM bookings")] == [at("2027-01-18T12:30")]
    finally:
        e.store.close()
