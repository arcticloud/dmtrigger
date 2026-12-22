"""Legacy caption recognition (English/Russian) and strict/relaxed word-spec profiles."""
import json

import pytest

from dmtrigger import admin
from dmtrigger.admin import AdminError
from dmtrigger.texts import SpecError, parse_spec, spec_from_json

from conftest import IG, comment_env, feed, make_spec


def relaxed_spec(*, key="mini", word="мини", tag="R", greetings=None, replies=None):
    raw = make_spec(key=key, word=word, tag=tag)
    raw["profile"] = "relaxed"
    if greetings is not None:
        raw["greetings"] = greetings
    if replies is not None:
        raw["comment_replies"] = replies
    return raw


def caption_route(e, captions):
    real = e.meta.__call__

    def route(method, url, headers, body):
        if method == "GET" and "fields=caption" in url:
            mid = url.split("?")[0].rsplit("/", 1)[-1]
            return 200, {}, json.dumps({"caption": captions.get(mid, "")}).encode()
        return real(method, url, headers, body)
    e.engine.graph.transport = route


# ------------------------------------------------------------------ profiles


def test_profile_resolution_and_unknowns():
    raw = make_spec()
    assert parse_spec(raw).profile == "strict"
    assert parse_spec(raw, profile="strict").profile == "strict"
    assert parse_spec(raw, profile="chatplace").profile == "strict"
    assert parse_spec(raw, profile="relaxed").profile == "relaxed"
    assert parse_spec(raw, profile="default").profile == "relaxed"
    assert parse_spec({**raw, "profile": "default"}).profile == "relaxed"
    assert parse_spec({**raw, "profile": "relaxed"}, profile="strict").profile == "strict"
    for bad in ("loose", "unknown", "", 1):
        with pytest.raises(SpecError, match="profile"):
            parse_spec(raw, profile=bad)
    with pytest.raises(SpecError, match="profile"):
        parse_spec({**raw, "profile": "loose"})
    with pytest.raises(SpecError, match="profile"):
        parse_spec({**raw, "profile": None})


def test_strict_defaults_unchanged():
    raw = make_spec()
    raw["greetings"] = raw["greetings"][:19]
    with pytest.raises(SpecError, match="exactly 20"):
        parse_spec(raw)
    raw = make_spec()
    raw["comment_replies"] = []
    with pytest.raises(SpecError, match="10-15"):
        parse_spec(raw)
    raw = make_spec()
    raw["comment_replies"][0] = "Отправил в директ, проверь"
    with pytest.raises(SpecError, match="fallback"):
        parse_spec(raw)
    raw = make_spec()
    raw["greetings"][0] += " 🔥🔥"
    with pytest.raises(SpecError, match="emoji"):
        parse_spec(raw)
    assert "profile" not in parse_spec(make_spec()).to_json()


def test_relaxed_counts_emoji_fallback_and_serialization():
    raw = relaxed_spec(greetings=["Привет, {name}! 🔥🔥 Кнопка ниже"], replies=[])
    spec = parse_spec(raw)
    assert spec.profile == "relaxed"
    assert spec.greetings == ("Привет, {name}! 🔥🔥 Кнопка ниже",)
    assert spec.comment_replies == ()
    data = spec.to_json()
    assert data["profile"] == "relaxed"
    assert spec_from_json(data) == spec

    spec = parse_spec(relaxed_spec(replies=["Ответ без обязательного слова 🔥🔥"]))
    assert spec.comment_replies == ("Ответ без обязательного слова 🔥🔥",)

    too_many_greetings = relaxed_spec()
    too_many_greetings["greetings"].append("Ещё один вариант")
    with pytest.raises(SpecError, match="1-20"):
        parse_spec(too_many_greetings)
    with pytest.raises(SpecError, match="1-20"):
        parse_spec(relaxed_spec(greetings=[]))
    too_many_replies = relaxed_spec(replies=[f"Ответ {i}" for i in range(16)])
    with pytest.raises(SpecError, match="0-15"):
        parse_spec(too_many_replies)
    assert len(parse_spec(relaxed_spec()).greetings) == 20
    assert len(parse_spec(relaxed_spec(replies=[f"Ответ {i}" for i in range(15)])).comment_replies) == 15


def test_relaxed_keeps_links_and_channel_limits():
    with pytest.raises(SpecError, match="links"):
        parse_spec(relaxed_spec(greetings=["Привет https://evil.example/x"]))
    with pytest.raises(SpecError, match="links"):
        parse_spec(relaxed_spec(greetings=["Привет на evil.example"]))
    raw = relaxed_spec()
    raw["greeting_button"] = "Очень длинная кнопка тут"
    with pytest.raises(SpecError, match="> 20"):
        parse_spec(raw)
    raw = relaxed_spec()
    raw["material_buttons"] = []
    with pytest.raises(SpecError, match="1-3"):
        parse_spec(raw)


def test_relaxed_admin_allows_shared_texts_strict_still_rejects(env):
    base = make_spec()
    admin.word_add(env.store, base, now=env.clock())
    relaxed = relaxed_spec(key="mini", word="мини", tag="R", greetings=[base["greetings"][0]], replies=[])
    relaxed["material"] = base["material"]
    res = admin.word_add(env.store, relaxed, now=env.clock())
    stored = env.store.q1("SELECT spec FROM words WHERE id=?", (res["word_id"],))
    spec = spec_from_json(json.loads(stored["spec"]))
    assert spec.profile == "relaxed"
    assert spec.greetings == (base["greetings"][0],)
    strict_copy = make_spec(key="other", word="другой", tag="C")
    strict_copy["material"] = base["material"]
    with pytest.raises(AdminError, match="repeats"):
        admin.word_add(env.store, strict_copy, now=env.clock())


def test_legacy_engine_single_greeting_and_no_public_reply(env):
    raw = relaxed_spec(key="mini", word="мини", tag="R",
                       greetings=["Привет, {name}! Единственное приветствие"], replies=[])
    admin.word_add(env.store, raw, now=env.clock())
    feed(env, comment_env("мини", cid="c1", user="101", media="m1"))
    env.run_for(30)
    posts = env.meta.posts()
    assert len(posts) == 1, "no public reply job is queued when comment_replies is empty"
    assert posts[0][0].endswith(f"/{IG}/messages")
    flow = admin.recent_flows(env.store)[0]
    assert flow["greeting_idx"] == 0 and flow["state"] == "greeted"
    assert env.store.q("SELECT 1 FROM jobs WHERE kind='comment_reply'") == []


def test_legacy_catchup_picks_different_greeting_from_actual_count(env):
    raw = relaxed_spec(
        key="mini", word="мини", tag="R",
        greetings=[f"Привет, {{name}}! Вариант Р{i}" for i in range(3)],
        replies=[],
    )
    admin.word_add(env.store, raw, now=env.clock())
    env.meta.next_send = [(400, {"error": {"code": 100, "error_subcode": 2534001}})]
    feed(env, comment_env("мини", cid="c1", user="101", media="m1"))
    env.run_for(60, step=5)
    flow = admin.recent_flows(env.store)[0]
    assert flow["state"] == "refused"
    first_idx = flow["greeting_idx"]
    assert 0 <= first_idx < 3
    first_text = env.meta.posts()[0][1]["message"]["attachment"]["payload"]["text"]
    env.run_for(13 * 60, step=30)
    assert len(env.meta.posts()) == 1, "no catch-up before 15 minutes"
    env.run_for(4 * 60, step=1)
    flow = admin.recent_flows(env.store)[0]
    assert flow["state"] == "greeted"
    new_idx = flow["greeting_idx"]
    assert 0 <= new_idx < 3 and new_idx != first_idx
    posts = env.meta.posts()
    assert len(posts) == 2
    catchup_text = posts[1][1]["message"]["attachment"]["payload"]["text"]
    assert catchup_text != first_text
    assert any(f"Р{i}" in catchup_text for i in range(3))


# ------------------------------------------------------------------ captions


@pytest.mark.parametrize("caption", [
    'Comment "промпт" and I will DM you',
    "COMMENT 'промпт' now",
    "comment \u201cпромпт\u201d",
    "Напиши «промпт» в комментариях",
    'НАПИШИ "промпт"',
    "Пиши «промпт» или смотри описание",
    'Пиши "промпт"',
    'коммент: "промпт"',
    "Коммент — «промпт»",
    'слово "промпт"',
    "Слово «промпт»",
    'comment "чужое» и слово «промпт»',
])
def test_caption_keywords_and_quotes_match_active_alias(env, caption):
    res = admin.word_add(env.store, make_spec(key="promt", word="промпт", tag="P"), now=env.clock())
    caption_route(env, {"M1": caption})
    assert env.engine._home_word("M1") == res["word_id"]


@pytest.mark.parametrize("caption", [
    "Комментарий «промпт»",
    'Закомменть "промпт"',
    'Commentary "промпт"',
    'Uncomment "промпт"',
    "Запиши «промпт»",
    'Перепиши "промпт"',
    "Подпиши «промпт»",
    'comment "промпт»',
    'напиши «промпт"',
    'command "промпт"',
    "пишит «промпт»",
])
def test_caption_rejects_unbounded_keywords_and_unpaired_quotes(env, caption):
    admin.word_add(env.store, make_spec(key="promt", word="промпт", tag="P"), now=env.clock())
    caption_route(env, {"M1": caption})
    assert env.engine._home_word("M1") is None


def test_caption_multiple_matches_use_active_aliases_in_order(env):
    alpha = admin.word_add(env.store, make_spec(key="alpha", word="альфа", tag="A"), now=env.clock())["word_id"]
    beta = admin.word_add(env.store, make_spec(key="beta", word="бета", tag="B"), now=env.clock())["word_id"]
    caption_route(env, {
        "M1": 'Напиши «альфа» или слово "бета"',
        "M2": 'Напиши «чужое» или слово "бета"',
        "M3": 'Пиши "альфа", потом слово «бета»',
        "M4": 'Слово "бета" и напиши «альфа»',
    })
    assert env.engine._home_word("M1") == alpha
    assert env.engine._home_word("M2") == beta
    admin.word_set_active(env.store, "alpha", False)
    assert env.engine._home_word("M3") == beta
    assert env.engine._home_word("M4") == beta


def test_russian_caption_route_end_to_end(env):
    admin.word_add(env.store, make_spec(key="promt", word="промпт", tag="P"), now=env.clock())
    caption_route(env, {"M1": "Напиши «промпт» в комментариях"})
    feed(env, comment_env("промп", cid="c1", user="101", media="M1"))
    env.run_for(10)
    flows = admin.recent_flows(env.store)
    assert len(flows) == 1 and flows[0]["key"] == "promt"
