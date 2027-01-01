import hashlib
import hmac

import pytest

from dmtrigger.events import parse, verify_signature
from dmtrigger.matching import UK_TO_EN, distance, expand_aliases, find, find_home, normalize
from dmtrigger.meta import classify, quota_pause_s
from dmtrigger.texts import SpecError, parse_spec, press_delay_s, render_greeting

from conftest import IG, USER, comment_env, dm_env, make_spec


def test_signature():
    body = b'{"object":"instagram"}'
    good = "sha256=" + hmac.new(b"sec", body, hashlib.sha256).hexdigest()
    assert verify_signature("sec", body, good)
    assert not verify_signature("sec", body + b" ", good)
    assert not verify_signature("other", body, good)
    assert not verify_signature("sec", body, None)
    assert not verify_signature("sec", body, good.replace("sha256=", "sha1="))


def test_normalize_and_match():
    aliases = {a: 1 for a in expand_aliases(["гайд", "промпт"])}
    assert normalize("ГАЙД!!!🔥") == "гайд"
    assert find("хочу гайд 🙏", aliases) == (1, "гайд")
    assert find("Гайд", aliases)
    assert find("ufql", aliases)                       # wrong keyboard layout
    ukrainian = {a: 1 for a in expand_aliases(["помилка"])}
    assert find("gjvbkrf", ukrainian) == (1, "gjvbkrf")  # Ukrainian typed on an English keyboard
    assert find("уищщл", {a: 1 for a in expand_aliases(["ebook"])})       # English typed on a Cyrillic keyboard
    assert find("іфду", {a: 1 for a in expand_aliases(["sale"])})         # English typed on a Ukrainian keyboard
    for word in ("ідея", "поїздка", "євро", "ґрунт"):
        typed = word.translate(UK_TO_EN)
        assert find(typed, {a: 1 for a in expand_aliases([word])}), typed
    assert expand_aliases(["гайды"]) == {"гайды", "ufqls"}  # no half-translated twin of a Russian word
    assert find("скинь ПРОМПТ.", aliases)
    assert find("гайды", aliases) is None              # whole words only, typos come from the spec
    assert find("переgайд", aliases) is None
    assert find("ёлка", {"елка": 2}) == (2, "елка")    # ё == е


def test_no_partial_word_hits():
    aliases = {a: 1 for a in expand_aliases(["редакт"])}
    assert find("буду редактировать", aliases) is None


def test_earliest_then_longest():
    aliases = {"гайд": 1, "гайд по рилс": 2, "рилс": 3}
    assert find("дай гайд по рилс", aliases) == (2, "гайд по рилс")
    assert find("рилс и гайд", aliases) == (3, "рилс")


def test_typo_match():
    al = expand_aliases(["baktool"])
    m = {a: 2 for a in al}
    m.update({a: 3 for a in expand_aliases(["insomnia"])})
    m.update({a: 4 for a in expand_aliases(["api", "bug"])})
    assert find("Backtool", m) == (2, "baktool")
    assert find("baktol", m)[0] == 2
    assert find("bkatool", m)[0] == 2                    # adjacent swap
    assert find("Backtool please!!", m)[0] == 2
    assert find("insomina", m)[0] == 3
    assert find("apo", m) is None                        # short words: exact only
    assert find("bag", m) is None
    assert find("i think the backtool thing is really cool honestly", m) is None   # long comment: no fuzzy
    assert find("baktoolxyz", m) is None                 # distance 3
    amb = {"abcdefg": 5, "abcdefh": 6}
    assert find("abcdefx", amb) is None                  # two words within one edit: ambiguous


def test_find_home():
    m = {a: 2 for a in expand_aliases(["baktool"])}
    for t in ["Backtool", "bakctol", "bac tool", "Bak tool please", "baktoolpls", "BAKTOOOOL", "baktul", "bktool"]:
        assert find_home(t, m), t
    assert find_home("McKinsey is garbage", m) is None
    assert find_home("McC", m) is None
    assert find_home("great video thanks a lot for this one bro really", m) is None   # 10 tokens
    a = {x: 3 for x in expand_aliases(["abl"])}
    assert find_home("abl", a) and find_home("abll", a)
    assert find_home("i am able to do this", a) is None          # short alias, long comment
    assert distance("baktool", "backtool", 3) == 1 and distance("abc", "xyzuvw", 2) == 3


def test_spec_rules():
    parse_spec(make_spec())
    bad = make_spec()
    bad["greetings"] = bad["greetings"][:19]
    with pytest.raises(SpecError, match="exactly 20"):
        parse_spec(bad)
    bad = make_spec()
    bad["greetings"][3] = "Привет! Забирай https://evil.example/x"
    with pytest.raises(SpecError, match="links"):
        parse_spec(bad)
    ok = make_spec()
    ok["greetings"][3] = "Привет, {name}! Это для подписчиков @studio.ai, кнопка ниже"
    parse_spec(ok)
    bad = make_spec()
    bad["greetings"][3] = "Привет! Забирай на studio.ai"
    with pytest.raises(SpecError, match="links"):
        parse_spec(bad)
    bad = make_spec()
    bad["greetings"][3] = "Привет, {name}! {0.__class__}"
    with pytest.raises(SpecError, match="placeholder"):
        parse_spec(bad)
    bad = make_spec()
    bad["greeting_button"] = "Очень длинная кнопка тут"
    with pytest.raises(SpecError, match="> 20"):
        parse_spec(bad)
    bad = make_spec()
    bad["comment_replies"][0] = "Отправил в директ, проверь"
    with pytest.raises(SpecError, match="fallback"):
        parse_spec(bad)
    bad = make_spec()
    bad["material_buttons"][0]["url"] = "http://example.com"
    with pytest.raises(SpecError, match="https"):
        parse_spec(bad)
    bad = make_spec()
    bad["greetings"][5] = bad["greetings"][4]
    with pytest.raises(SpecError, match="duplicate"):
        parse_spec(bad)


def test_render_and_delays():
    assert render_greeting("Привет, {name}! Держи", "ada") == "Привет, ada! Держи"
    assert render_greeting("Привет, {name}! Держи", None) == "Привет! Держи"
    assert render_greeting("Привет, {name}! Держи", "ada", "Никита") == "Привет, ada! Держи"
    assert render_greeting("Привет, {name}! Держи", None, "Никита") == "Привет, Никита! Держи"
    assert render_greeting("Привет, {name}! Держи", None, "site.com") == "Привет! Держи"
    assert [press_delay_s(i) for i in (0, 6, 7, 13, 14, 19)] == [5, 5, 10, 10, 15, 15]


def test_parse_filters_own_and_echo():
    assert parse(comment_env("гайд", user=IG), IG) == []
    assert parse(dm_env("гайд", echo=True), IG) == []
    assert parse(comment_env("гайд"), "999999") == []
    [c] = parse(comment_env("гайд"), IG)
    assert c.igsid == USER and c.media_id == "m100"
    env = comment_env("гайд")
    v = env["entry"][0]["changes"][0]["value"]
    v["comment_id"] = v.pop("id")
    assert parse(env, IG)[0].comment_id == "c1"


def test_classify():
    assert classify(200, {"message_id": "x"}).outcome == "ok"
    assert classify(400, {"error": {"code": 100, "error_subcode": 2534001}}).outcome == "thread_refused"
    assert classify(400, {"error": {"code": 613, "error_subcode": 2534040}}).outcome == "rate_limit"
    assert classify(429, {}).outcome == "rate_limit"
    assert classify(400, {"error": {"code": 190}}).outcome == "token"
    assert classify(500, {"error": {"code": 1}}).outcome == "unconfirmed"
    assert classify(400, {"error": {"code": 100}}).outcome == "permanent"
    assert classify(400, {"error": {"code": 551}}).outcome == "permanent"
    assert classify(400, {"error": {"code": 368}}, post=True).outcome == "blocked"


def test_quota_header():
    h = {"X-Business-Use-Case-Usage": '{"1":[{"call_count":20,"total_cputime":5,"total_time":5,'
                                      '"estimated_time_to_regain_access":3}]}'}
    assert quota_pause_s(h) == 180
    assert quota_pause_s({"X-App-Usage": '{"call_count":95,"total_cputime":1,"total_time":1}'}) == 30
    assert quota_pause_s({}) == 0


def test_signature_non_ascii_header():
    assert not verify_signature("sec", b"x", "sha256=ж" * 3)


def test_no_redirects():
    from dmtrigger.meta import _NoRedirect
    assert _NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example/") is None


def test_5xx_post_is_unconfirmed_even_with_rate_code():
    assert classify(503, {"error": {"code": 613}}, post=True).outcome == "unconfirmed"
    assert classify(503, {"error": {"code": 613}}).outcome == "rate_limit"
