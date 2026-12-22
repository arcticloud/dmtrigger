"""A press whose answer Meta refused: the same button works again and repeats only the refused step."""
import pytest

from conftest import USER, feed, graph_spec, postback_env, publish, run_row, say, sent
from dmtrigger import contacts
from test_is_follower import label, text_node

REFUSED = (400, {"error": {"code": 10, "error_subcode": 2534001}})
PERMANENT = (400, {"error": {"code": 551}})
LOST = (500, {"error": {"code": 1}})


def buttons(text, *entries):
    return {"type": "message", "blocks": [{"type": "text", "text": text}, {"type": "buttons", "buttons": [
        {"id": key, "type": "postback", "title": key, "next": target} for key, target in entries]}]}


def flow(answer):
    return graph_spec({
        "first": buttons("menu", ("get", "tag"), ("other", "bye")),
        "tag": {"type": "action", "actions": [{"type": "add_tag", "tag": "guide"}], "next": "answer"},
        "answer": answer, "bye": text_node("bye")})


def press(env, message, n=0, mid="p"):
    payload = message["attachment"]["payload"]["buttons"][n]["payload"]
    env.clock.advance(3)
    feed(env, postback_env(payload, mid=mid, ts=int(env.clock() * 1000)))
    env.drain()


def start(env, answer):
    with env.store.tx() as c:
        c.execute("INSERT INTO tags (key, name) VALUES ('guide', 'guide')")
    publish(env, flow(answer))
    say(env, "go", "m1")
    return sent(env)[0]


@pytest.mark.parametrize("refusal", [REFUSED, PERMANENT])
@pytest.mark.parametrize("answer", [text_node("material"), buttons("follow first", ("again", "bye"))])
def test_refused_answer_comes_with_the_next_press(env, refusal, answer):
    menu = start(env, answer)
    env.meta.next_send = [refusal]
    press(env, menu, mid="p1")
    assert (run_row(env)["state"], run_row(env)["error"]) == ("failed", "message_failed")
    press(env, menu, mid="p2")
    assert run_row(env)["state"] == ("waiting" if "blocks" in answer and len(answer["blocks"]) == 2 else "done")
    assert label(sent(env)[-1]) == answer["blocks"][0]["text"] and len(sent(env)) == 3
    assert env.store.q1("SELECT COUNT(*) n FROM events WHERE type='node_visited' AND node_id='tag'")["n"] == 1
    press(env, menu, mid="p3")                                  # answered now: the button is one-time again
    assert len(sent(env)) == 3


def test_only_the_pressed_button_repeats(env):
    menu = start(env, text_node("material"))
    env.meta.next_send = [REFUSED]
    press(env, menu, mid="p1")
    press(env, menu, n=1, mid="p2")
    assert run_row(env)["state"] == "failed" and len(sent(env)) == 2


def test_unconfirmed_answer_is_not_repeated(env):
    menu = start(env, text_node("material"))
    env.meta.next_send = [LOST]
    press(env, menu, mid="p1")
    press(env, menu, mid="p2")
    assert len(sent(env)) == 2


def test_earlier_button_does_not_revive_a_later_step(env):
    menu = start(env, buttons("second", ("next", "bye")))
    press(env, menu, mid="p1")
    env.meta.next_send = [REFUSED]
    press(env, sent(env)[1], mid="p2")
    press(env, menu, mid="p3")
    assert run_row(env)["state"] == "failed" and len(sent(env)) == 3
    press(env, sent(env)[1], mid="p4")
    assert label(sent(env)[-1]) == "bye" and run_row(env)["state"] == "done"


def test_somebody_else_cannot_use_the_button(env):
    menu = start(env, text_node("material"))
    env.meta.next_send = [REFUSED]
    press(env, menu, mid="p1")
    payload = menu["attachment"]["payload"]["buttons"][0]["payload"]
    feed(env, postback_env(payload, user="4242", mid="p2", ts=int(env.clock() * 1000)))
    env.drain()
    assert run_row(env)["state"] == "failed" and len(sent(env)) == 2


@pytest.mark.parametrize("refusals", [1, 2])
def test_buttons_of_the_repeated_answer_work(env, refusals):
    menu = start(env, buttons("follow first", ("again", "bye")))
    env.meta.next_send = [REFUSED] * refusals
    for n in range(refusals + 1):
        press(env, menu, mid=f"p{n}")
    press(env, sent(env)[-1], mid="next")
    assert label(sent(env)[-1]) == "bye" and run_row(env)["state"] == "done"


@pytest.mark.parametrize("image, sends", [(None, ["pic", "text", "text"]), (PERMANENT, ["pic", "text", "pic", "text"])])
def test_a_delivered_picture_is_not_sent_again(env, image, sends):
    menu = start(env, {"type": "message", "blocks": [
        {"type": "text", "text": "material"}, {"type": "image", "url": "https://cdn.example/a.png"}]})
    env.meta.next_send = [image or (200, {"message_id": "x"}), REFUSED]
    press(env, menu, mid="p1")
    assert run_row(env)["state"] == "failed"
    press(env, menu, mid="p2")
    assert ["pic" if "attachment" in m else "text" for m in sent(env)[1:]] == sends
    assert run_row(env)["state"] == "done"


def test_the_picture_stays_sent_through_several_refusals(env):
    menu = start(env, {"type": "message", "blocks": [
        {"type": "text", "text": "material"}, {"type": "image", "url": "https://cdn.example/a.png"}]})
    env.meta.next_send = [(200, {"message_id": "x"}), REFUSED, REFUSED, REFUSED]
    for n in range(4):
        press(env, menu, mid=f"p{n}")
    assert ["pic" if "attachment" in m else "text" for m in sent(env)[1:]] == ["pic"] + ["text"] * 4
    assert run_row(env)["state"] == "done"


def test_stop_ends_a_refused_run_for_good(env):
    menu = start(env, text_node("material"))
    env.meta.next_send = [REFUSED]
    press(env, menu, mid="p1")
    say(env, "stop", "m2")
    assert run_row(env)["state"] == "cancelled"
    with env.store.tx() as c:
        contacts.set_consent(c, USER, "in", now=env.clock())
    count = len(sent(env))
    press(env, menu, mid="p2")
    assert len(sent(env)) == count and run_row(env)["state"] == "cancelled"
