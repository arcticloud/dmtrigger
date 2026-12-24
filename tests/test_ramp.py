"""The hourly cap for private replies climbs in steps after full hours and steps back when Instagram refuses."""
from __future__ import annotations

import dataclasses

import pytest

from conftest import comment_env, feed, graph_spec, publish
from dmtrigger import admin, ramp
from dmtrigger.config import Limits

LIMITS = Limits(private_replies_per_hour=90, private_replies_max_per_hour=700)
NOW = 1_800_000_000.0


def climb(store, start=NOW, sent=80, lim=LIMITS):
    """One full hour near the cap."""
    with store.tx() as c:
        assert ramp.delivered(c, lim, start, sent) is None
        assert ramp.delivered(c, lim, start + 1800, sent) is None
        return ramp.delivered(c, lim, start + 3600, sent)


def cap(store, now, lim=LIMITS):
    return ramp.cap(lim, store.get_state(ramp.KEY), now)


def test_the_steps():
    assert ramp.steps(LIMITS) == [90, 200, 400, 700]
    assert ramp.steps(Limits(private_replies_per_hour=250, private_replies_max_per_hour=300)) == [250, 300]
    for fixed in (Limits(), Limits(private_replies_per_hour=90, private_replies_max_per_hour=50)):
        assert ramp.steps(fixed) == [90]
    assert ramp.steps(Limits(private_replies_per_hour=0, private_replies_max_per_hour=700)) == [0]     # no limit stays


@pytest.mark.parametrize("bad", [-1, 751, True, 1.5, "700"])
def test_a_wrong_maximum_is_refused(bad):
    with pytest.raises(ValueError, match="private_replies_max_per_hour"):
        Limits(private_replies_max_per_hour=bad)


def test_a_full_hour_climbs_one_step_up_to_the_maximum(env):
    assert cap(env.store, NOW) == 90
    for hour, (sent, step) in enumerate(((80, 200), (170, 400), (330, 700), (600, None))):
        assert climb(env.store, NOW + hour * 4000, sent) == step
    assert cap(env.store, NOW + 16000) == 700


def test_a_quiet_hour_does_not_climb(env):
    assert climb(env.store, sent=30) is None
    assert cap(env.store, NOW + 3600) == 90


def test_a_refusal_steps_back_and_holds_for_a_day(env):
    climb(env.store), climb(env.store, NOW + 4000, 170)
    refused = NOW + 8000
    with env.store.tx() as c:
        assert ramp.refused(c, LIMITS, refused) == 200
    assert climb(env.store, refused + 60, 190) is None
    assert cap(env.store, refused + 4000) == 200
    assert climb(env.store, refused + ramp.HOLD_S, 190) == 400


def test_an_account_that_was_quiet_for_a_week_starts_again(env):
    climb(env.store)
    assert cap(env.store, NOW + 6 * 86400) == 200
    assert cap(env.store, NOW + 9 * 86400) == 90


def with_limits(env, **values):
    lim = dataclasses.replace(env.engine.lim, catchup_after_s=10 ** 6, **values)
    env.engine.lim = env.worker.lim = lim
    first = {"type": "message", "blocks": [{"type": "text", "text": "hello"}, {"type": "buttons", "buttons": [
        {"id": "b", "type": "postback", "title": "Get it", "next": "end"}]}]}
    publish(env, graph_spec({"first": first}, trigger="comment_keyword"))


def test_the_worker_uses_the_cap_that_was_reached(env):
    with_limits(env, private_replies_per_hour=2, private_replies_max_per_hour=700)
    private = {"greet_comment", "greet_catchup", "send_private"}
    now = env.clock()
    with env.store.tx() as c:
        for i in range(2):
            c.execute("INSERT INTO sends (at, kind, ok, igsid) VALUES (?, 'greet_comment', 1, ?)", (now - i, str(i)))
    assert private <= env.worker.blocked_kinds(now)
    with env.store.tx() as c:
        env.store.set_state(c, ramp.KEY, {"cap": 200, "full_since": None, "at": now, "hold_until": 0})
    assert not private & env.worker.blocked_kinds(now)
    assert admin.status(env.store, now)["private_ramp"]["cap"] == 200


@pytest.mark.parametrize("answer", [
    (400, {"error": {"code": 368, "error_subcode": 1404006}}),          # the account is blocked
    (400, {"error": {"code": 4}}),                                      # too many calls
])
def test_a_refusal_of_a_real_send_steps_back(env, answer):
    with_limits(env, private_replies_per_hour=90, private_replies_max_per_hour=700)
    with env.store.tx() as c:
        env.store.set_state(c, ramp.KEY, {"cap": 400, "full_since": None, "at": env.clock(), "hold_until": 0})
    env.meta.next_send = [answer]
    feed(env, comment_env("go"))
    env.run_for(30)
    state = env.store.get_state(ramp.KEY)
    assert state["cap"] == 200 and state["hold_until"] > env.clock()


def test_a_delivered_private_reply_is_counted(env):
    with_limits(env, private_replies_per_hour=1, private_replies_max_per_hour=700)
    feed(env, comment_env("go"))
    env.run_for(30)
    assert env.store.get_state(ramp.KEY)["full_since"] is not None
