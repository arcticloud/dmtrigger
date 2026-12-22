"""A message with several texts sends a random one; a pause can have a random length."""
import copy

import pytest

from dmtrigger.flow_spec import ValidationError, parse_spec
from dmtrigger.runtime import simulate

SPEC = {"schema": 1, "id": "v", "name": "V", "entry": "start", "variables": {}, "triggers": [], "nodes": {
    "start": {"type": "start", "next": "hello"},
    "hello": {"type": "message", "next": "wait", "blocks": [
        {"type": "text", "text": "Hi {{contact.username}}", "variants": ["Hello {{contact.username}}", "Hello!"]}]},
    "wait": {"type": "delay", "seconds": 5, "seconds_max": 15, "next": "end"},
    "end": {"type": "end"}}}


def run(seed, username="anna", spec=SPEC):
    return simulate(parse_spec(spec), {"event": {"type": "dm"}, "contact": {"username": username}, "seed": seed})


def test_every_text_gets_its_turn_and_one_seed_always_gives_the_same():
    texts = [run(seed)["messages"][0]["text"] for seed in range(60)]
    assert set(texts) == {"Hi anna", "Hello anna", "Hello!"}
    assert texts == [run(seed)["messages"][0]["text"] for seed in range(60)]


@pytest.mark.parametrize("username", [None, ""])
def test_a_text_with_a_hole_is_not_sent(username):
    assert {run(seed, username)["messages"][0]["text"] for seed in range(30)} == {"Hello!"}


def test_all_texts_with_holes_still_send_one():
    spec = copy.deepcopy(SPEC)
    spec["nodes"]["hello"]["blocks"][0]["variants"].pop()
    assert run(1, None, spec)["messages"][0]["text"].strip() in ("Hi", "Hello")


def test_the_pause_stays_inside_its_range():
    waits = {run(seed)["trace"][-1]["at"] for seed in range(80)}
    assert min(waits) == 5 and max(waits) == 15 and len(waits) > 5


@pytest.mark.parametrize("change", [
    lambda n: n["hello"]["blocks"][0].update(variants=[]),
    lambda n: n["hello"]["blocks"][0].update(variants=["x"] * 41),
    lambda n: n["hello"]["blocks"][0].update(variants=[" "]),
    lambda n: n["hello"]["blocks"][0].update(variants=[1]),
    lambda n: n["hello"]["blocks"][0].update(variants="x"),
    lambda n: n["hello"]["blocks"][0].update(variants=["{{secret}}"]),
    lambda n: n["hello"]["blocks"][0].update(variants=["\u044f" * 501]),
    lambda n: n["wait"].update(seconds_max=4),
    lambda n: n["wait"].update(seconds_max=604801),
    lambda n: n["wait"].update(seconds_max="9"),
    lambda n: (n["wait"].pop("seconds"), n["wait"].update(until="2030-01-01T00:00:00Z")),
])
def test_bad_variants_and_ranges_are_refused(change):
    spec = copy.deepcopy(SPEC)
    change(spec["nodes"])
    with pytest.raises(ValidationError):
        parse_spec(spec)
