"""Every ready funnel is valid, follows the house rules and survives a real run through the engine."""
import json
import time

import pytest

from dmtrigger import contact_attributes, demo, flow_defs
from dmtrigger import flow_library as library
from dmtrigger.config import Account, Limits, Secrets
from dmtrigger.flow import Engine
from dmtrigger.flow_check import check
from dmtrigger.runtime import simulate
from dmtrigger.store import Store
from dmtrigger.worker import Worker

ALL = [(template, lang) for lang in library.LANGS for template in library.ids()]


def rules(spec, others=()):
    return {item["rule"] for item in check(spec, others)}


@pytest.mark.parametrize("template,lang", ALL)
def test_template_builds_and_reaches_the_end(template, lang):
    made = library.build(template, lang=lang)
    spec, text = made["spec"], json.dumps(made, ensure_ascii=False)
    assert "[[" not in text and "—" not in text
    assert simulate(spec, made["inputs"])["state"] == "done"
    assert rules(spec) <= {"placeholder"}
    if any(trigger["type"] == "comment_keyword" for trigger in spec["triggers"]):
        greetings, replies = ({block["text"], *block["variants"]} for block in (
            spec["nodes"][key]["blocks"][0] for key in ("hello", "reply")))
        assert len(greetings) == library.GREETINGS + 1 and max(map(len, greetings)) <= 160
        assert len(replies) == library.REPLIES


@pytest.mark.parametrize("text,refused", [
    ("Take it on shop.example/spring", True), ("Hi {{contact.username}}, look in your messages, @shop.example", False)])
def test_a_link_in_a_public_reply_is_named_before_publishing(text, refused):
    spec = library.build("guide", lang="en")["spec"]
    assert spec["nodes"]["reply"]["delivery"] == "comment_reply"
    spec["nodes"]["reply"]["blocks"][0]["variants"][0] = text
    assert [item["level"] for item in check(spec) if item["rule"] == "reply_link"] == ["error"] * refused


def first_texts(spec):
    """Every text a person can get as the first message, whichever way the flow goes."""
    nodes, todo, out = spec["nodes"], [spec["nodes"]["start"]["next"]], []
    while todo:
        node = nodes[todo.pop()]
        if node["type"] == "randomizer":
            todo += [item["next"] for item in node["variants"]]
            continue
        assert node["type"] == "message"
        block = node["blocks"][0]
        out += [block["text"], *block.get("variants", [])]
    return out


@pytest.mark.parametrize("greetings", [1, library.GREETINGS])
@pytest.mark.parametrize("template,lang", ALL)
def test_the_first_message_says_that_an_automated_assistant_writes(template, lang, greetings):
    lines = json.loads(library._file("_greetings"))["assistant"][lang]
    assert len(set(lines)) == len(lines) >= 5
    assert all("автомат" in line.lower() if lang == "ru" else "automat" in line.lower() for line in lines)
    spec = library.build(template, lang=lang, greetings=greetings)["spec"]
    texts = first_texts(spec)
    assert texts and all(sum(line in text for line in lines) == 1 for text in texts), texts
    assert len(set(texts)) == len(texts) and max(map(len, texts)) <= 160
    if greetings == library.GREETINGS:
        assert rules(spec) <= {"placeholder"}
        if len(texts) > greetings:
            assert len({line for line in lines for text in texts if line in text}) == len(lines)


def test_a_long_offer_keeps_the_sentence_about_the_assistant():
    lines = json.loads(library._file("_greetings"))["assistant"]["en"]
    for text in first_texts(library.build("guide", params={"offer": "x" * 200})["spec"]):
        assert "x" * 200 in text and any(line in text for line in lines)


@pytest.mark.parametrize("lang", library.LANGS)
def test_templates_of_one_account_do_not_repeat_each_other(lang):
    specs = [library.build(template, lang=lang)["spec"] for template in library.ids()]
    for spec in specs:
        assert not rules(spec, specs) & {"same_text", "same_word"}, spec["id"]


@pytest.mark.parametrize("template", library.ids())
def test_template_runs_in_the_engine(tmp_path, template):
    clock = demo._Clock(time.time())
    account = Account(name="demo", username="demo", ig_user_id=demo.IG_USER_ID, app_id="1", state_dir=tmp_path,
                      runtime_dir=tmp_path, dry_run=True, limits=Limits(sends_min_gap_s=0, reconcile_every_s=0))
    store = Store(tmp_path / "demo.db", clock=clock)
    made = library.build(template, lang="ru")
    spec, inputs = made["spec"], made["inputs"]
    person, count = "20000000000000003", iter(range(1, 1000))
    try:
        engine = Engine(account, store, demo.DemoGraph(account, Secrets("demo", "demo", "demo")), clock=clock)
        worker = Worker(engine, clock=clock, sleep=clock.sleep)
        for tag in made["tags"]:
            contact_attributes.save_tag(store, tag["key"], tag["name"], create=True)
        for field in made["fields"]:
            contact_attributes.save_field(store, field["key"], field["name"], field["type"], None, create=True)
        flow_defs.save_flow(store, spec, create=True, now=clock())
        flow_defs.publish(store, spec["id"], now=clock())

        def feed(envelope):
            engine.ingest(json.dumps(envelope).encode())
            for _ in range(200):
                if not worker.tick():
                    break

        def direct(**content):
            feed(demo._direct(person, next(count), clock(), **content))

        def until(ready):
            """Let the virtual hours pass until the next step of the flow is there."""
            for _ in range(24 * 6):
                for _ in range(200):
                    if not worker.tick():
                        break
                if found := ready():
                    return found
                clock.sleep(600)
            raise AssertionError(store.q("SELECT state, error FROM flow_runs"))

        word = next(iter(spec["triggers"][0].get("match", {}).get("whole_word", ["привет"])))
        kind = inputs["event"]["type"]
        if kind == "comment":
            feed(demo._comment(person, "anna.k", word, next(count), clock()))
        elif kind == "live_comment":
            envelope = demo._comment(person, "anna.k", word, next(count), clock())
            envelope["entry"][0]["changes"][0]["field"] = "live_comments"
            feed(envelope)
        elif kind == "story_mention":
            direct(message={"mid": "m0", "attachments": [{"type": "story_mention", "payload": {"url": "https://example.com/s"}}]})
        elif kind == "story_reply":
            direct(message={"mid": "m0", "text": word, "reply_to": {"story": {"id": "1", "url": "https://example.com/s"}}})
        else:
            direct(message={"mid": "m0", "text": word})

        nodes, presses, answers = spec["nodes"], list(inputs["presses"]), list(inputs["answers"])
        while presses or answers:
            def waiting():
                run = store.q1("SELECT * FROM flow_runs ORDER BY id DESC LIMIT 1")
                if run is None or run["state"] != "waiting":
                    return None
                return run
            run = until(waiting)
            if nodes[run["current_node"]]["type"] == "question":
                clock.sleep(5)
                direct(message={"mid": f"a{next(count)}", "text": answers.pop(0)})
                continue
            button = presses.pop(0)
            row = until(lambda: store.q1("SELECT * FROM run_buttons WHERE button_id=? AND consumed_at IS NULL "
                                         "ORDER BY rowid DESC LIMIT 1", (button,)))
            payload = f"dmtrigger2:{row['run_id']}:{row['node_id']}:{row['nonce']}"
            clock.sleep(5)
            if any(block["type"] == "quick_replies" for block in nodes[row["node_id"]]["blocks"]):
                direct(message={"mid": f"p{next(count)}", "text": button, "quick_reply": {"payload": payload}})
            else:
                direct(postback={"mid": f"p{next(count)}", "title": button, "payload": payload})
        run = until(lambda: store.q1("SELECT * FROM flow_runs WHERE state NOT IN ('waiting', 'running', 'delayed')"))
        assert (run["state"], run["error"]) == ("done", None)
        assert not store.q("SELECT 1 FROM inbox WHERE error IS NOT NULL")
        bad = store.q("SELECT kind, status, result FROM jobs WHERE status IN ('failed', 'unconfirmed', 'expired')")
        assert not [dict(row) for row in bad]
        given = {row["tag_key"] for row in store.q("SELECT tag_key FROM contact_tags")}
        assert given <= {tag["key"] for tag in made["tags"]} and given
    finally:
        store.close()


@pytest.mark.parametrize("contact", [{}, {"username": None}])
def test_a_person_without_a_handle_gets_a_clean_greeting(contact):
    spec = library.build("guide", lang="ru")["spec"]
    for seed in range(20):
        first = simulate(spec, {"event": {"type": "dm"}, "contact": contact, "seed": seed})["messages"][0]
        assert first["node_id"] == "hello" and "@" not in first["text"]


def test_parameters_reach_the_texts_and_the_triggers():
    made = library.build("guide", lang="ru", flow_id="spring", params={
        "word": "Весна, весенний", "offer": "Весенний гайд готов.", "link": "https://shop.test/spring"})
    text = json.dumps(made["spec"], ensure_ascii=False)
    assert made["spec"]["id"] == "spring" and "Весенний гайд готов." in text and "https://shop.test/spring" in text
    assert made["spec"]["triggers"][0]["match"]["whole_word"] == ["Весна", "весенний"]
    assert "«Весна»" in made["post"] and not rules(made["spec"])


@pytest.mark.parametrize("params", [{"link": "http://a.test"}, {"link": "javascript:alert(1)"}, {"link": "https://u:p@a.test"},
                                     {"word": " , "}, {"offer": ""}, {"offer": "x" * 201}, {"offer": "[[link]]"}, {"nope": "x"},
                                     {"offer": 1}])
def test_bad_parameters_are_explained(params):
    with pytest.raises(library.LibraryError):
        library.build("guide", params=params)


def test_limits_of_instagram_are_reported_not_trimmed():
    with pytest.raises(library.LibraryError, match="do not fit"):
        library.build("booking", params={"service1": "A name that is much too long for a button"})
    with pytest.raises(library.LibraryError):
        library.build("../flow_spec")


def test_check_finds_what_breaks_code_words():
    spec = library.build("guide", greetings=1)["spec"]
    assert {"greetings", "replies"} <= rules(spec)
    nodes = spec["nodes"]
    nodes["later"]["seconds"] = 86400
    assert "window" in rules(spec)
    nodes["start"]["next"] = "early"
    nodes["early"] = {"type": "condition", "else": "hello", "branches": [
        {"when": {"field": "contact.is_follower", "op": "is_true"}, "next": "hello"}]}
    assert "follow" in rules(spec)
    nodes["hello"].pop("next")
    spec["triggers"].pop()
    assert {"no_reply", "no_dm"} <= rules(spec)
    other = library.build("guide", flow_id="second")["spec"]
    assert {"same_word", "same_text"} <= rules(library.build("guide")["spec"], [other])


def test_check_ends_on_a_loop_over_a_delay():
    spec = library.build("followers")["spec"]
    spec["nodes"]["follow"] = {"type": "delay", "seconds": 60, "next": "check"}
    assert isinstance(check(spec), list)


@pytest.mark.parametrize("template", ["followers", "giveaway"])
def test_a_stranger_is_asked_to_follow_and_can_check_again(template):
    spec = library.build(template)["spec"]
    result = simulate(spec, {"event": {"type": "comment"}, "contact": {"username": "anna", "is_follower": False},
                             "presses": ["go", "again"]})
    assert result["state"] == "waiting" and [m["node_id"] for m in result["messages"]][-2:] == ["follow", "follow"]
