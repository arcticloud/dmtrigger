"""The registry of code words: the admin commands keep their words, drafts live beside the published ones."""
import json

import pytest
from conftest import comment_env, dm_env, feed, make_spec

from dmtrigger import cli, words
from dmtrigger.admin import AdminError, dispatch, word_add
from dmtrigger.matching import find
from dmtrigger.texts import parse_spec


def refusal(env, req):
    with pytest.raises(AdminError) as caught:
        dispatch(env.store, req, 5.0)
    return str(caught.value)


def test_admin_commands_keep_their_answers_and_texts(env):
    """Pinned before the registry moved to words.py: the video pipeline and the skill read these."""
    def add(spec, **more):
        return {"cmd": "word.add", "spec": spec, **more}

    aliases = ["ufql", "ufqls", "\u0433\u0430\u0439\u0434", "\u0433\u0430\u0439\u0434\u044b"]
    assert dispatch(env.store, add(make_spec()), 5.0) == {
        "word_id": 1, "key": "gaid", "aliases": aliases, "replaced": False}
    assert dispatch(env.store, add(make_spec(), replace=True), 6.0) == {
        "word_id": 1, "key": "gaid", "aliases": aliases, "replaced": True}
    assert refusal(env, add(make_spec())) == "word 'gaid' exists (use replace)"
    assert refusal(env, add(make_spec("other", tag="B"))) == "alias 'ufql' already belongs to word 'gaid'"
    copy = make_spec("other", "promo", "B")
    copy["not_subscribed"] = make_spec()["not_subscribed"]
    assert refusal(env, add(copy)) == (
        "text repeats word 'gaid': '\u043f\u043e\u043a\u0430 \u043d\u0435 \u0432\u0438\u0436\u0443 "
        "\u043f\u043e\u0434\u043f\u0438\u0441\u043a\u0438 a \u043f\u043e\u0434\u043f\u0438\u0448\u0438\u0441\u044c "
        "\u0438 \u043d\u0430\u0436\u043c\u0438 \u0435\u0449\u0435 \u0440\u0430\u0437' (anti-spam rule)")
    for req in ({"cmd": "word.add"}, add({})):
        assert refusal(env, req) == "key: latin lowercase, digits, dash, 2-32 chars"
    assert refusal(env, add({**make_spec("other", "promo", "B"), "greetings": []})) == \
        "greetings: exactly 20 variants (anti-spam rule)"
    assert refusal(env, {"cmd": "word.set_active", "key": "nope", "active": False}) == "no word 'nope'"
    assert dispatch(env.store, {"cmd": "word.set_active", "key": "gaid", "active": False}, 7.0) == {
        "key": "gaid", "active": False}
    assert dispatch(env.store, {"cmd": "word.list"}, 8.0) == [
        {"key": "gaid", "active": False, "aliases": aliases, "flows": {}}]


def save(env, spec, *, agent=None, key=None, **over):
    """A save by an editor who has just read the word and its draft."""
    key = key or spec["key"]
    try:
        seen = words.get(env.store, key)
    except words.WordError:
        seen = {"revision": None, "draft": None}
    read = {"revision": seen["draft"] and seen["draft"]["revision"], "live": seen["revision"], **over}
    return words.save_draft(env.store, key, spec, read["revision"], read["live"], agent=agent, now=env.clock())


def publish(env, shape):
    return words.publish(env.store, shape["key"], shape["draft"]["revision"], now=env.clock())


def refused(code, call, *args, **kwargs):
    with pytest.raises(words.WordError) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code, caught.value.message
    return caught.value


def answering(env, text):
    """The material of the word the engine answers this text with."""
    hit = find(text, env.engine.aliases())
    return hit and env.engine.word(hit[0]).spec.material


def test_an_unfinished_draft_becomes_a_word_the_engine_finds(env):
    spec = make_spec("job", "job")
    draft = save(env, {"key": "job", "aliases": ["job"]})
    assert (draft["live"], draft["active"], draft["revision"], draft["spec"]) == (False, None, None, None)
    assert [i["path"] for i in draft["draft"]["issues"]] == ["/greetings"] and answering(env, "job") is None
    assert refused("invalid_word", publish, env, draft).details == draft["draft"]["issues"]
    fixed = save(env, spec)
    assert fixed["draft"]["issues"] == [] and fixed["words"] == spec["aliases"]
    done = publish(env, fixed)
    assert (done["live"], done["active"], done["draft"], done["spec"]["material"]) == (True, True, None, spec["material"])
    assert answering(env, "job") == spec["material"]


def test_the_published_word_stays_as_it_is_until_publish(env):
    word_add(env.store, make_spec(), now=1)
    words.set_active(env.store, "gaid", False)
    old = words.get(env.store, "gaid")
    new = {**make_spec(word="newword"), "material": "New material"}
    draft = save(env, new)
    assert draft["spec"] == old["spec"] and draft["revision"] == old["revision"] == draft["draft"]["base"]
    assert draft["draft"]["outdated"] is False and draft["words"] == old["words"]
    assert env.engine.word(1).spec.material == make_spec()["material"]
    done = publish(env, draft)
    assert (done["active"], done["spec"]["material"], done["words"]) == (False, "New material", new["aliases"])
    assert done["revision"] != old["revision"] and answering(env, "newword") is None     # still switched off


def test_what_was_changed_meanwhile_is_not_overwritten(env):
    spec = make_spec()
    refused("word_changed", save, env, spec, live="0" * 32)
    first = save(env, spec)
    refused("conflict", save, env, spec, revision=None)                  # somebody else has started one already
    second = save(env, {**spec, "material": "Second"}, live="ignored by later saves")
    assert second["draft"]["base"] is None
    refused("conflict", save, env, spec, revision=first["draft"]["revision"])
    refused("conflict", publish, env, first)
    word_add(env.store, spec, replace=True, now=2)                       # the video pipeline comes in between
    assert words.get(env.store, "gaid")["draft"]["outdated"] is True
    refused("word_changed", publish, env, second)
    words.delete_draft(env.store, "gaid", second["draft"]["revision"])
    assert words.get(env.store, "gaid")["draft"] is None and answering(env, spec["aliases"][0]) == spec["material"]
    refused("conflict", publish, env, second)
    refused("not_found", words.delete_draft, env.store, "gaid", second["draft"]["revision"])
    refused("not_found", words.get, env.store, "nope")
    refused("not_found", words.publish, env.store, "nope", "0" * 32, now=3)


def test_a_draft_written_again_over_another_word_is_another_draft(env):
    spec = make_spec()
    word_add(env.store, spec, now=1)
    written = {**spec, "material": "Mine"}
    seen = save(env, written)
    words.delete_draft(env.store, "gaid", seen["draft"]["revision"])
    word_add(env.store, {**spec, "material": "By the pipeline"}, replace=True, now=2)
    again = save(env, written)
    refused("conflict", publish, env, seen)
    refused("conflict", words.delete_draft, env.store, "gaid", seen["draft"]["revision"])
    assert words.get(env.store, "gaid")["spec"]["material"] == "By the pipeline"
    assert again["revision"] == words.export(env.store)[0]["revision"] == again["draft"]["base"]


def test_what_is_stored_reads_back_as_the_same_word(env):
    padded = make_spec("pad", "guide", "B")
    padded["aliases"] = [" " * 4093 + "guide", "book"]
    # Padded, the first alias normalizes to "gui" at the cut, but it is stored as "guide".
    cut = {**padded, "comment_replies": [r.replace("guide", "gui") for r in padded["comment_replies"]]}
    refused("invalid_word", words.add, env.store, cut)
    for raw in (make_spec(), padded):
        words.add(env.store, raw)
        [row] = env.store.q("SELECT spec FROM words WHERE key=?", (raw["key"],))
        assert parse_spec(json.loads(row["spec"])) == parse_spec(raw)


def test_what_other_words_hold_is_an_issue_and_stops_publishing(env):
    word_add(env.store, make_spec(), now=1)
    copy = make_spec("other", "promo", "B")
    broken = [{"title": "Go", "url": "https://["}]
    for change, path in (({"aliases": [*copy["aliases"], make_spec()["aliases"][0]]}, "/aliases"),
                         ({"material": make_spec()["material"]}, "/texts"),
                         ({"media_ids": ["7", "7"]}, "/media_ids"),
                         ({"material_buttons": broken}, "/material_buttons")):
        draft = save(env, {**copy, **change})
        assert path in [i["path"] for i in draft["draft"]["issues"]], change
        assert refused("invalid_word", publish, env, draft).details == draft["draft"]["issues"]
    assert [w["key"] for w in words.export(env.store)] == ["gaid"]


def test_the_list_shows_words_and_drafts_with_their_results(env):
    spec = make_spec()
    spec["material"] = "See https://example.com/a_(b), then https://example.com/gaid."
    word_add(env.store, spec, now=1)
    feed(env, comment_env(spec["aliases"][0]))
    env.drain()
    env.store.q("INSERT INTO flows (word_id, igsid, source, greeting_idx, nonce, state, created_at, updated_at, "
                "delivered_at) VALUES (1, '5', 'dm', 0, 'n', 'delivered', 1, 1, 2)")
    save(env, {"key": "abc"})
    empty, live = words.summaries(env.store)
    assert (empty["key"], empty["live"], empty["greeting"], empty["links"]) == ("abc", False, "", [])
    assert empty["draft"]["issues"] == 1 and "spec" not in empty
    assert live["results"] == {"started": 2, "delivered": 1} and live["draft"] is None
    assert live["links"] == ["https://example.com/a_(b)", "https://example.com/gaid"]        # in order, once
    assert (live["greeting"], live["button"]) == (spec["greetings"][0], spec["greeting_button"])


def test_an_address_of_a_button_keeps_its_last_mark(env):
    buttons = [{"title": "Go", "url": " https://a.example/go! "}, {"title": "App", "url": "tg://resolve"}]
    draft = save(env, {"key": "abc", "material": "Read https://a.example/go!", "material_buttons": buttons})
    assert draft["links"] == ["https://a.example/go", "https://a.example/go!"]


HOSTILE = [None, True, 0, -1, 10 ** 400, 1.5e308, "", "x", "https://[", [], [None], [[[]]], ["x", 1], [{"title": 1}],
           [{"title": "Go", "url": 5}], {}, {"url": "https://[::1"}, "https://x" + ")" * 300_000]


def test_no_draft_breaks_reading(env):
    word_add(env.store, make_spec(), now=1)
    for value in HOSTILE:
        for spec in ({**dict.fromkeys(words.KEYS, value), "key": "bad"},
                     *({**make_spec("bad", "promo", "B"), name: value} for name in words.KEYS if name != "key")):
            save(env, spec)
            json.dumps([words.get(env.store, "bad"), words.summaries(env.store)], allow_nan=False).encode("utf-8")
    for spec in (None, [], "x", {}, {"key": "other"}, {"key": "bad", "extra": 1}, {"key": "bad", "material": "\ud800"},
                 {"key": "bad", "aliases": [float("nan")]}, {"key": "bad", "aliases": {"\udfff": 1}}):
        refused("invalid_word", save, env, spec, key="bad")
    refused("invalid_word", save, env, {"key": "Bad\n"})


def test_the_mark_of_an_agent_stays_until_the_draft_is_gone(env):
    spec = make_spec()
    at = env.clock()
    assert save(env, spec, agent="helper")["draft"]["agent"] == {"name": "helper", "at": at}
    env.clock.advance(5)
    later = save(env, {**spec, "material": "By a person"})
    assert later["draft"]["agent"] == {"name": "helper", "at": at} and later["draft"]["updated_at"] == at + 5
    assert publish(env, later)["draft"] is None
    assert save(env, spec)["draft"]["agent"] is None


def test_export_gives_the_published_specs(env, monkeypatch, capsys):
    word_add(env.store, make_spec(), now=1)
    save(env, {"key": "abc"})
    [item] = dispatch(env.store, {"cmd": "word.export"}, 5.0)
    assert item == {"key": "gaid", "active": True, "revision": words.get(env.store, "gaid")["revision"],
                    "spec": words.get(env.store, "gaid")["spec"]}
    assert refusal(env, {"cmd": "word.export", "key": "gaid"}) == "unknown request field"
    asked = []
    monkeypatch.setattr(cli.admin, "call", lambda path, req, *a, **kw: asked.append(req) or {"ok": True})
    cli.main(["--socket", "x.sock", "word", "export"])
    assert asked == [{"cmd": "word.export"}]
    # The skill dmtrigger reads the envelope as it is printed.
    monkeypatch.setattr(cli.admin, "call", lambda path, req, *a, **kw: {"ok": True, "result": [item]})
    capsys.readouterr()
    assert cli.main(["--socket", "x.sock", "word", "export"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "result": [item]}


def made_earlier(env, key="job", tag="job"):
    """A word of an earlier version, whose pattern let a key end with one newline."""
    word_add(env.store, make_spec(key, tag, tag), now=1)
    env.store.q("UPDATE words SET key = ?, spec = json_set(spec, '$.key', ?) WHERE key = ?", (key + "\n", key + "\n", key))


def stored_keys(env):
    return [r["key"] for r in env.store.q("SELECT key FROM words ORDER BY id")]


def test_a_stored_key_with_a_newline_still_answers(env):
    made_earlier(env)
    feed(env, dm_env("job"))
    feed(env, comment_env("job", user="5550001"))
    env.drain()
    assert [r["error"] for r in env.store.q("SELECT error FROM inbox")] == [None, None]
    greetings = [body["message"] for url, body in env.meta.posts() if url.endswith("/messages")]
    assert len(greetings) == 2
    assert [r["source"] for r in env.store.q("SELECT source FROM flows ORDER BY source")] == ["comment", "dm"]


def test_a_new_key_with_a_newline_is_still_refused(env):
    refused("invalid_word", words.add, env.store, make_spec("job\n", "job"))
    refused("invalid_word", save, env, make_spec("job\n", "job"))


def test_the_plain_key_reaches_a_stored_key_with_a_newline(env):
    made_earlier(env)
    assert dispatch(env.store, {"cmd": "word.set_active", "key": "job", "active": False}, 2.0)["active"] is False
    assert answering(env, "job") is None
    words.set_active(env.store, "job", True)
    [listed] = words.summaries(env.store)
    shape = words.get(env.store, "job")
    assert (listed["key"], shape["key"], shape["spec"]["key"]) == ("job", "job", "job")
    done = publish(env, save(env, {**shape["spec"], "material": "Repaired"}))
    assert (done["spec"]["material"], stored_keys(env), answering(env, "job")) == ("Repaired", ["job"], "Repaired")


def test_word_add_replace_repairs_a_stored_key_with_a_newline(env):
    made_earlier(env)
    assert word_add(env.store, make_spec("job", "job", "job"), replace=True, now=2) == {
        "word_id": 1, "key": "job", "aliases": words.list_words(env.store)[0]["aliases"], "replaced": True}
    assert stored_keys(env) == ["job"]


def test_a_second_word_does_not_take_the_key_of_one_with_a_newline(env):
    made_earlier(env)
    refused("already_exists", words.add, env.store, make_spec("job", "promo", "B"))
    assert stored_keys(env) == ["job\n"]


def test_the_plain_key_wins_over_the_one_with_a_newline(env):
    made_earlier(env)
    # Both are there only in a base where an earlier version has added the second one.
    word_add(env.store, make_spec("other", "promo", "B"), now=2)
    env.store.q("UPDATE words SET key = 'job', spec = json_set(spec, '$.key', 'job') WHERE key = 'other'")
    words.set_active(env.store, "job", False)
    assert (answering(env, "job"), answering(env, "promo")) == (make_spec("job", "job", "job")["material"], None)
    assert words.get(env.store, "job")["spec"]["material"] == make_spec("job", "promo", "B")["material"]
    assert [w["key"] for w in words.summaries(env.store)] == ["job", "job\n"]
    word_add(env.store, make_spec("job", "promo", "C"), replace=True, now=3)
    assert stored_keys(env) == ["job\n", "job"]
