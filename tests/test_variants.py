"""Results of the branches of a random split: the engine records them, the route compares them."""
from __future__ import annotations

import json

import pytest
from conftest import USER, feed, graph_spec, postback_env, publish, say
from test_api_flows import FLOWS_PATH, api_ok, assert_error, auth, request, running, token
from test_links import restart, rows, visit

from dmtrigger import flow_defs, runtime, variants
from dmtrigger.contact_attributes import save_tag
from dmtrigger.contacts import ContactError
from dmtrigger.erasure import erase_account, erase_contact, forget_older
from dmtrigger.store import Store

DAY = 86400
BOTH = "button:a/yes,b/yes"


def message(text, *buttons, **rest):
    return {"type": "message", **rest, "blocks": [{"type": "text", "text": text}] + (
        [{"type": "buttons", "buttons": list(buttons)}] if buttons else [])}


def button(key, target):
    return {"id": key, "type": "postback", "title": key, "next": target}


def split_flow(**changes):
    """before -> split -> a or b -> tag -> last. The buttons `again` lead back in front of the split."""
    link = {"id": "site", "type": "url", "title": "Site", "url": "https://example.com/a-rather-long-address"}
    nodes = {
        "first": message("Hello", button("begin", "split")),
        "split": {"type": "randomizer", "variants": [{"weight": 1, "next": "a"}, {"weight": 1, "next": "b"}]},
        "a": message("Text A", button("yes", "tag"), button("again", "first"), link),
        "b": message("Text B", button("yes", "tag"), button("again", "first"), link),
        "tag": {"type": "action", "actions": [{"type": "add_tag", "tag": "lead"}], "next": "last"},
        "last": message("Bye", next="end")}
    return graph_spec({**nodes, **changes})


@pytest.fixture
def e(env, monkeypatch):
    """`e.ways` are the branches of the next splits; without them the engine picks by itself."""
    env.ways = []
    pick = runtime._pick_variant
    monkeypatch.setattr(runtime, "_pick_variant", lambda *args: env.ways.pop(0) if env.ways else pick(*args))
    save_tag(env.store, "lead", "Lead", create=True)
    env.presses = 0
    return env


def person(number):
    return str(30000000000000000 + number)


def press(e, key, user=USER):
    row = e.store.q1("SELECT b.* FROM run_buttons b JOIN flow_runs r ON r.id=b.run_id WHERE r.contact_id=? "
                     "AND b.button_id=? AND b.consumed_at IS NULL ORDER BY b.rowid DESC", (user, key))
    e.presses += 1
    feed(e, postback_env(f"dmtrigger2:{row['run_id']}:{row['node_id']}:{row['nonce']}", user=user, mid=f"p{e.presses}",
                         ts=int(e.clock() * 1000)))
    e.drain()


def come(e, user, way, *keys):
    """One person starts the flow, is sent to a branch and presses the buttons."""
    say(e, "go", f"m{user}-{e.presses}", user=user)
    e.ways.append(way)
    for key in ("begin", *keys):
        press(e, key, user)


def compare(e, goal=BOTH, since=0, until=None, node="split"):
    return variants.compare(e.store, flow_defs.get_flow(e.store, "flow"), node, goal, since=since,
                            until=e.clock() + 1 if until is None else until)


def counts(e, *args, **kw):
    """(people, reached) of the branches of every result."""
    return [[(way["people"], way["reached"]) for way in result["variants"]] for result in compare(e, *args, **kw)["results"]]


def republish(e, spec):
    flow_defs.save_flow(e.store, spec, create=False, now=e.clock())
    flow_defs.publish(e.store, "flow", now=e.clock())


def test_every_goal_counts_by_branch_and_the_sums_fit(e):
    publish(e, split_flow())
    come(e, person(1), 0, "yes")
    come(e, person(2), 0)
    come(e, person(3), 1, "yes")
    come(e, person(4), 1)
    come(e, person(5), 1)
    for goal in (BOTH, "tag:lead", "step:last", "step:tag", "finish"):
        (result,) = compare(e, goal)["results"]
        assert [(way["people"], way["reached"]) for way in result["variants"]] == [(2, 1), (3, 1)], goal
        assert (result["people"], result["reached"], result["share"]) == (5, 2, .4)
    entered = e.store.q1("SELECT COUNT(DISTINCT run_id) n FROM run_buttons WHERE node_id IN ('a', 'b')")["n"]
    assert compare(e)["people"] == entered == 5
    assert counts(e, "button:a/yes") == [[(2, 1), (3, 0)]]
    assert [(way["index"], way["weight"], way["next"], way["share"]) for way in result["variants"]] == [
        (0, 1, "a", .5), (1, 1, "b", 1 / 3)]


def test_a_run_counts_once_in_its_first_branch(e):
    publish(e, split_flow())
    come(e, USER, 0, "again")
    e.ways.append(1)
    press(e, "begin")
    assert e.store.q1("SELECT COUNT(*) n FROM events WHERE type='node_visited' AND node_id='split'")["n"] == 2
    assert counts(e) == [[(1, 0), (0, 0)]]
    press(e, "yes")
    assert counts(e) == counts(e, "tag:lead") == [[(1, 1), (0, 0)]]
    come(e, USER, 1)                                                # the same person starts the flow again
    assert counts(e) == [[(1, 1), (1, 0)]]


def test_a_goal_before_the_split_does_not_count(e):
    publish(e, split_flow())
    come(e, person(1), 0)
    assert counts(e, "button:first/begin") == counts(e, "step:first") == [[(1, 0), (0, 0)]]
    e.ways.append(1)
    press(e, "again", person(1))
    assert counts(e, "step:first") == [[(1, 1), (0, 0)]] and counts(e, "button:first/begin") == [[(1, 0), (0, 0)]]
    press(e, "begin", person(1))
    assert counts(e, "button:first/begin") == counts(e, "step:split") == [[(1, 1), (0, 0)]]


def test_a_goal_that_is_not_behind_the_split_has_no_number(e):
    spec = split_flow(a=message("A", button("yes", "tag")), b=message("B", button("yes", "tag")))
    publish(e, spec)
    come(e, person(1), 0, "yes")
    (result,) = compare(e, "button:first/begin")["results"]
    assert (result["people"], result["reached"], result["share"], result["enough"]) == (1, None, None, False)
    assert [way["reached"] for way in result["variants"]] == [None, None]


def test_the_finish_needs_the_end_of_the_flow(e):
    publish(e, split_flow(last=message("Bye")))                      # ends with a message, without an end step
    come(e, person(1), 0, "yes")
    e.meta.next_send = [(200, {"recipient_id": "x", "message_id": f"x{n}"}) for n in range(2)] + [
        (400, {"error": {"code": 100, "message": "no"}})]
    come(e, person(2), 1, "yes")
    assert e.store.q1("SELECT state FROM flow_runs WHERE contact_id=?", (person(2),))["state"] == "failed"
    assert counts(e, "finish") == [[(1, 1), (1, 0)]]
    assert counts(e, "tag:lead") == [[(1, 1), (1, 1)]]


def test_opened_links(e):
    restart(e)
    publish(e, split_flow())
    come(e, person(1), 0)
    come(e, person(2), 1)
    come(e, person(3), 1, "again")                                   # a link of this run was sent before the second split
    e.ways.append(0)
    press(e, "begin", person(3))
    links = {(row["contact_id"], row["node_id"]): row["token"] for row in rows(e)}
    visit(e, *[(f"/r/{links[key]}",) for key in ((person(2), "b"), (person(3), "a"))])
    assert counts(e, "link:a/site,b/site") == [[(1, 0), (2, 2)]]
    assert counts(e, "link:b/site") == [[(1, 0), (2, 1)]]
    forget_older(e.store, e.clock() + 1)
    visit(e, (f"/r/{links[person(1), 'a']}",))                       # opened after the person was forgotten
    assert counts(e, "link:a/site,b/site") == [[(1, 1), (2, 2)]]


def test_forgotten_people_stay_in_both_numbers(e):
    publish(e, split_flow())
    for number, (way, *keys) in enumerate([(0, "yes"), (0,), (1, "yes"), (1,)]):
        come(e, person(number), way, *keys)
    goals = (BOTH, "tag:lead", "step:last", "finish")
    before = [compare(e, goal) for goal in goals]
    assert erase_contact(e.store, person(0), now=e.clock()) and erase_contact(e.store, person(3), now=e.clock())
    assert [compare(e, goal) for goal in goals] == before
    groups = {row[0] for row in e.store.q("SELECT run_group FROM events WHERE contact_id IS NULL AND run_group IS NOT NULL")}
    assert len(groups) == 2
    assert not groups & {row[0] for row in e.store.q("SELECT run_group FROM flow_runs")}
    e.clock.advance(40 * DAY)
    until = e.clock() - 30 * DAY
    forget_older(e.store, until)
    assert [compare(e, goal, until=until) for goal in goals] == before
    kept = [json.loads(row[0]) for row in e.store.q("SELECT meta FROM events WHERE contact_id IS NULL")]
    assert kept and all(set(meta) <= {"variant", "version", "tag"} for meta in kept)
    assert not e.store.q("SELECT 1 FROM flow_runs WHERE run_group IS NOT NULL")       # no way back to the person
    erase_account(e.store, now=e.clock())
    assert compare(e)["people"] == 0


def test_a_paused_run_keeps_its_branch_when_its_past_is_forgotten(e):
    publish(e, split_flow(tag={"type": "delay", "seconds": 5 * DAY, "next": "last"}))
    come(e, USER, 1, "yes")
    e.clock.advance(3 * DAY)
    forget_older(e.store, e.clock() - DAY)
    say(e, "hello", "later")                                         # keeps the 24-hour window open
    e.clock.advance(2 * DAY + 60)
    e.drain()
    assert counts(e, "step:last") == [[(0, 0), (1, 1)]]


def test_versions_are_added_up_only_while_the_way_after_the_split_is_the_same(e):
    publish(e, split_flow())
    come(e, person(1), 0, "yes")
    spec = split_flow(first=message("Another hello", button("begin", "split")))
    spec["nodes"]["a"]["ui"] = {"x": 5, "y": 5}
    spec["nodes"]["a"]["blocks"][1]["buttons"][1]["next"] = spec["nodes"]["b"]["blocks"][1]["buttons"][1]["next"] = "tag"
    republish(e, spec)                                               # version 2: `again` does not lead back any more
    come(e, person(2), 1, "yes")
    spec["nodes"]["first"]["blocks"][0]["text"] = "Third hello"
    spec["nodes"]["b"]["ui"] = {"x": 9, "y": 9}
    republish(e, spec)                                               # version 3: only the text before the split
    come(e, person(3), 1)
    out = compare(e)
    assert [(r["versions"], r["current"], [(w["people"], w["reached"]) for w in r["variants"]]) for r in out["results"]] == [
        ([2, 3], True, [(0, 0), (2, 1)]), ([1], False, [(1, 1), (0, 0)])]
    assert out["people"] == 3

    changed = split_flow()
    changed["nodes"]["split"]["variants"] = [{"weight": 3, "next": "b"}, {"weight": 1, "next": "a"}, {"weight": 1, "next": "last"}]
    republish(e, changed)
    assert [(r["versions"], r["people"]) for r in compare(e)["results"]] == [([4], 0), ([2, 3], 2), ([1], 1)]
    come(e, person(4), 2)
    assert counts(e, "step:last")[0] == [(0, 0), (0, 0), (1, 1)]

    without = split_flow(split={"type": "goto", "target": "a"})
    republish(e, without)
    assert [(r["versions"], r["current"]) for r in compare(e)["results"]] == [([4], False), ([2, 3], False), ([1], False)]


def test_the_period_is_the_time_of_the_split(e):
    publish(e, split_flow())
    at = e.clock()
    come(e, person(1), 0)
    split = e.store.q1("SELECT at FROM events WHERE node_id='split'")["at"]
    assert split == at
    e.clock.advance(3600)
    e.ways.append(1)
    press(e, "again", person(1))
    press(e, "begin", person(1))
    press(e, "yes", person(1))
    assert counts(e, since=at, until=at + 1) == [[(1, 1), (0, 0)]]     # the goal came later and still belongs to it
    assert counts(e, since=at - 5, until=at) == [[(0, 0), (0, 0)]]     # the end is exclusive
    assert counts(e, since=at + 1) == [[(0, 0), (0, 0)]]               # the second pass is not a new person


def test_splits_from_before_the_counting_are_left_out(e):
    publish(e, split_flow())
    come(e, person(1), 0)
    e.store.q("UPDATE events SET run_group=NULL, meta=json_remove(meta, '$.variant', '$.version')")
    e.store.q("UPDATE flow_runs SET run_group=NULL")
    press(e, "yes", person(1))
    come(e, person(2), 1, "yes")
    assert counts(e) == [[(0, 0), (1, 1)]]


def test_two_splits_in_one_flow_are_counted_apart(e):
    publish(e, split_flow(tag={"type": "randomizer", "variants": [{"weight": 1, "next": "last"}, {"weight": 1, "next": "end"}]}))
    e.ways[:] = []
    come(e, person(1), 0)
    e.ways.append(1)
    press(e, "yes", person(1))
    assert counts(e, "step:last") == [[(1, 0), (0, 0)]]
    assert counts(e, "step:last", node="tag") == [[(0, 0), (1, 0)]] and counts(e, "finish", node="tag") == [[(0, 0), (1, 1)]]


def test_the_engine_records_the_branch_it_takes(env):
    save_tag(env.store, "lead", "Lead", create=True)
    env.presses = 0
    publish(env, split_flow())
    for number in range(12):
        say(env, "go", f"m{number}", user=person(number))
        press(env, "begin", person(number))
    visited = {row["run_group"]: row["node_id"] for row in env.store.q(
        "SELECT run_group, node_id FROM events WHERE type='node_visited' AND node_id IN ('a','b')")}
    picked = {row["run_group"]: json.loads(row["meta"]) for row in env.store.q(
        "SELECT run_group, meta FROM events WHERE type='node_visited' AND node_id='split'")}
    assert len(picked) == 12 and {meta["variant"] for meta in picked.values()} == {0, 1}
    assert {group: "ab"[meta["variant"]] for group, meta in picked.items()} == visited
    assert {meta["version"] for meta in picked.values()} == {1}


@pytest.mark.parametrize("numbers, expected", [
    ([(49, 30), (400, 10)], (False, "unclear")),                     # one branch is too small
    ([(500, 4), (500, 5)], (False, "unclear")),                      # hardly anybody reached the goal
    ([(100, 100)], (False, "unclear")),                              # nothing to compare with
    ([(100, 30), (100, 30)], (True, "unclear")),
    ([(100, 30), (100, 20)], (True, "unclear")),
    ([(100, 40), (100, 20)], (True, "likely")),
    ([(100, 20), (100, 40)], (True, "likely")),
    ([(1000, 300), (1000, 200)], (True, "likely")),
    ([(60, 0), (60, 60)], (True, "likely")),
    ([(100, 34), (100, 20)], (True, "likely")),                      # enough for two branches ...
    ([(100, 34), (100, 20), (100, 20)], (True, "unclear")),          # ... but not for the best of three
    ([(100, 50), (100, 50), (100, 5)], (True, "unclear")),           # two leaders: nobody knows which is better
    ([(200, 100), (200, 50), (200, 20)], (True, "likely")),
])
def test_when_a_difference_is_worth_saying(numbers, expected):
    assert variants.verdict(numbers) == expected


def test_newcombe_interval_matches_the_published_example():
    """Newcombe 1998, method 10: 56/70 against 48/80 gives 0.0524 to 0.3339."""
    z = 1.959964
    (low1, high1), (low2, high2) = variants._wilson(56, 70, z), variants._wilson(48, 80, z)
    assert .2 - ((.8 - low1) ** 2 + (high2 - .6) ** 2) ** .5 == pytest.approx(.0524, abs=1e-4)
    assert .2 + ((high1 - .8) ** 2 + (.6 - low2) ** 2) ** .5 == pytest.approx(.3339, abs=1e-4)


@pytest.mark.parametrize("goal", [None, "", "button", "button:", "button:a", "button:a/yes/x", "button:a/yes,", "tag:", "step:,a",
                                  "finish:", "finish:end", "other:a", "step:" + ",".join(f"n{n}" for n in range(51))])
def test_goals_that_make_no_sense(goal):
    with pytest.raises(ContactError):
        variants.parse_goal(goal)


def test_the_route(e):
    publish(e, split_flow())
    come(e, person(1), 0, "yes")
    now = e.clock()
    read = token(e.store, "reader", ("read",))
    with running(e.store) as (port, clock):
        clock.now = now + 5

        def get(path, tok=read):
            return request(port, "GET", FLOWS_PATH + path, headers=auth(tok) if tok else {})

        data = api_ok(*get("/flow/variants/split?goal=button:a/yes,b/yes"))
        assert data == compare(e) and data["needed"] == {"people": 50, "reached": 10}
        assert (data["goal"], data["node_id"], data["people"]) == (BOTH, "split", 1)
        assert (data["results"][0]["enough"], data["results"][0]["difference"]) == (False, "unclear")
        assert api_ok(*get("/flow/variants/split?goal=button%3Aa%2Fyes%2Cb%2Fyes")) == data
        assert api_ok(*get(f"/flow/variants/split?goal=finish&from=0&to={now}"))["people"] == 0
        clock.now = now + 8 * DAY                                     # the last 7 days by default
        assert api_ok(*get("/flow/variants/split?goal=finish"))["people"] == 0
        for path in ("/none/variants/split?goal=finish", "/flow/variants/none?goal=finish", "/flow/variants/a?goal=finish"):
            assert_error(*get(path), 404, "not_found")
        for query in ("", "?goal=button:a/none", "?goal=button:a/site", "?goal=link:a/yes", "?goal=tag:vip", "?goal=step:none",
                      "?goal=finish&from=5&to=1", "?goal=finish&from=x", "?goal=finish&limit=1"):
            assert_error(*get("/flow/variants/split" + query), 422, "invalid_flow")
        assert_error(*get("/flow/variants/split?goal=finish", None), 401, "unauthorized")


def test_a_split_that_is_only_in_the_draft_has_no_results(e):
    flow_defs.save_flow(e.store, split_flow(), create=True, now=e.clock())
    assert compare(e, "finish")["results"] == []


def test_an_older_database_gets_the_columns_and_the_index(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    store.q("DROP INDEX idx_events_run_group")
    store.q("ALTER TABLE events DROP COLUMN run_group")
    store.q("ALTER TABLE flow_runs DROP COLUMN run_group")
    store.close()
    store = Store(path)
    try:
        assert store.q("SELECT run_group FROM events") == store.q("SELECT run_group FROM flow_runs") == []
        plan = " | ".join(row["detail"] for row in store.q(
            "EXPLAIN QUERY PLAN " + variants._COUNT.format(goal="type = 'node_visited' AND node_id = 'x'"),
            {"flow": "f", "node": "n", "since": 0, "until": 1}))
        assert plan.count("idx_events_run_group (flow_id=? AND type=? AND node_id=?)") == 2 and "SCAN events" not in plan
    finally:
        store.close()
