"""Tests for dmtrigger.runtime.evaluate: pure single-node FlowSpec evaluation."""
import pytest

from dmtrigger.runtime import RuntimeValidationError, evaluate


def spec(nodes, **kw):
    doc = {"schema": 1, "id": "t", "name": "t", "entry": "start",
           "triggers": [], "nodes": nodes}
    doc.update(kw)
    return doc


N = 1000.0
CTX = {"contact": {"username": "nick"}, "field": {}, "flow": {}, "message": {},
       "trigger": {}, "source": "comment", "private_reply_pending": False}


def ev(nodes, node_id, ctx=CTX, seed=7, step=3, now=N):
    return evaluate(spec(nodes), node_id, ctx, seed=seed, step=step, now=now)


class TestNodeKinds:
    def test_start_follows_next(self):
        assert ev({"start": {"type": "start", "next": "a"},
                   "a": {"type": "end"}}, "start") == {"next": "a", "effects": []}

    def test_goto_follows_target(self):
        assert ev({"start": {"type": "start", "next": "g"},
                   "g": {"type": "goto", "target": "a"},
                   "a": {"type": "end"}}, "g") == {"next": "a", "effects": []}

    def test_end_yields_none_and_no_effects(self):
        assert ev({"start": {"type": "start", "next": "e"},
                   "e": {"type": "end"}}, "e") == {"next": None, "effects": []}

    def test_unknown_node_raises_typed_error(self):
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"start": {"type": "end"}}, "nope")
        assert ei.value.code == "unknown_node"

    def test_action_returns_copies_in_order(self):
        actions = [{"type": "set_field", "field": "a", "value": 1},
                   {"type": "tag_contact", "tag": "b"}]
        out = ev({"start": {"type": "start", "next": "x"},
                 "x": {"type": "action", "next": "e", "actions": actions}}, "x")
        assert out == {"next": "e",
                       "effects": [{"type": "action", "actions": actions}]}
        out["effects"][0]["actions"][0]["value"] = 999
        assert actions[0]["value"] == 1          # no aliasing into the spec


class TestCondition:
    def test_first_matching_branch_wins_in_order(self):
        nodes = {"c": {"type": "condition", "else": "z",
                       "branches": [
                           {"when": {"field": "field.n", "op": "gte", "value": 10}, "next": "hi"},
                           {"when": {"field": "field.n", "op": "gte", "value": 5}, "next": "mid"},
                       ]}}
        assert ev(nodes, "c", ctx={**CTX, "field": {"n": 12}})["next"] == "hi"
        assert ev(nodes, "c", ctx={**CTX, "field": {"n": 7}})["next"] == "mid"
        assert ev(nodes, "c", ctx={**CTX, "field": {"n": 1}})["next"] == "z"

    def test_no_match_falls_to_else(self):
        out = ev({"c": {"type": "condition", "else": "z",
                        "branches": [{"when": {"field": "field.n", "op": "eq", "value": 1},
                                      "next": "one"}]}}, "c")
        assert out["next"] == "z"


class TestRandomizer:
    NODE = {"r": {"type": "randomizer", "variants": [
        {"weight": 1, "next": "a"}, {"weight": 2, "next": "b"}, {"weight": 3, "next": "c"}]}}

    def test_seed_step_reproducible(self):
        a = ev(self.NODE, "r", seed=42, step=5)
        b = ev(self.NODE, "r", seed=42, step=5)
        c = ev(self.NODE, "r", seed=42, step=6)
        d = ev(self.NODE, "r", seed=43, step=5)
        assert a == b
        assert a["next"] in ("a", "b", "c")
        results = {ev(self.NODE, "r", seed=s, step=t)["next"]
                   for s in range(60) for t in (1, 2)}
        assert results == {"a", "b", "c"}

    def test_weights_shape_outcomes(self):
        counts = {"a": 0, "b": 0, "c": 0}
        for s in range(200):
            counts[ev(self.NODE, "r", seed=s, step=1)["next"]] += 1
        assert counts["c"] > counts["b"] > counts["a"]


class TestDelay:
    def test_delay_seconds_adds_epoch(self):
        out = ev({"d": {"type": "delay", "seconds": 30, "next": "x"},
                  "x": {"type": "end"}}, "d")
        assert out == {"next": "x", "effects": [{"type": "delay", "due_at": N + 30}]}

    def test_delay_until_absolute_clamped_to_now(self):
        past = "1970-01-01T00:00:30Z"      # earlier than any injected now
        future = "2030-01-01T00:00:00Z"
        out = ev({"d": {"type": "delay", "until": past, "next": "x"},
                  "x": {"type": "end"}}, "d")
        assert out["effects"][0]["due_at"] == N
        out = ev({"d": {"type": "delay", "until": future, "next": "x"},
                  "x": {"type": "end"}}, "d")
        assert out["effects"][0]["due_at"] > N


class TestMessageDelivery:
    def text_node(self, text="hi {{contact.username}}", buttons=None, **extra):
        node = {"type": "message", "blocks": [{"type": "text", "text": text}]}
        if buttons:
            node["blocks"].append({"type": "buttons", "buttons": buttons})
        node.update(extra)
        return node

    def test_dm_by_default(self):
        out = ev({"m": self.text_node()}, "m")
        assert out["effects"][0] == {"type": "message", "delivery": "dm",
                                     "text": "hi nick", "buttons": []}
        assert out["next"] is None

    def test_private_reply_when_pending_flag(self):
        btns = [{"id": "b1", "type": "postback", "title": "Go", "next": "x"}]
        out = ev({"m": self.text_node(buttons=btns)}, "m",
                 ctx={**CTX, "private_reply_pending": True})
        assert out["effects"][0]["delivery"] == "private_reply"

    def test_explicit_comment_reply_beats_pending(self):
        out = ev({"m": self.text_node(delivery="comment_reply")}, "m",
                 ctx={**CTX, "private_reply_pending": True})
        assert out["effects"][0]["delivery"] == "comment_reply"

    def test_when_source_mismatch_skips_effect_keeps_next(self):
        out = ev({"m": self.text_node(when={"source": "dm"})}, "m",
                 ctx={**CTX, "source": "comment"})
        assert out == {"next": None, "effects": []}
        # matching source still sends
        out = ev({"m": self.text_node(when={"source": "comment"})}, "m")
        assert out["effects"][0]["type"] == "message"

    def test_buttons_produce_wait_with_postbacks_only(self):
        btns = [{"id": "b1", "type": "postback", "title": "Go", "next": "x"},
                {"id": "b2", "type": "url", "title": "Site",
                 "url": "https://example.com/p"}]
        out = ev({"m": self.text_node(buttons=btns)}, "m")
        msg, wait = out["effects"]
        assert msg["delivery"] == "dm"
        assert [b["id"] for b in msg["buttons"]] == ["b1", "b2"]
        assert all(b["type"] == "postback" for b in wait["buttons"])
        assert wait["type"] == "wait"
        assert wait["buttons"] == [{"id": "b1", "type": "postback",
                                    "title": "Go", "next": "x"}]

    def test_private_reply_requires_exactly_one_postback(self):
        ok = [{"id": "b1", "type": "postback", "title": "Go", "next": "x"}]
        assert ev({"m": self.text_node(buttons=ok)}, "m",
                  ctx={**CTX, "private_reply_pending": True})
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(buttons=ok + ok)}, "m",
               ctx={**CTX, "private_reply_pending": True})
        assert ei.value.code == "private_reply_postback"
        # a url button instead of postback is also rejected
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(
                buttons=[{"id": "b1", "type": "url", "title": "S",
                          "url": "https://example.com"}])}, "m",
                ctx={**CTX, "private_reply_pending": True})
        assert ei.value.code == "private_reply_postback"

    def test_private_reply_rejects_links_in_text(self):
        pb = [{"id": "b1", "type": "postback", "title": "Go", "next": "x"}]
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(text="see https://example.com/x", buttons=pb)}, "m",
                ctx={**CTX, "private_reply_pending": True})
        assert ei.value.code == "link_in_private_reply"
        # an @handle is not a link
        out = ev({"m": self.text_node(text="hey @studio.ai", buttons=pb)}, "m",
                 ctx={**CTX, "private_reply_pending": True})
        assert out["effects"][0]["text"] == "hey @studio.ai"

    @pytest.mark.parametrize("text", ["Hi {{contact.username}}!", "Hi @{{ contact.username }}!"])
    @pytest.mark.parametrize("username,shown", [("maya.bakes", "@maya.bakes"), ("maya", None)])
    def test_private_reply_accepts_a_dotted_username(self, text, username, shown):
        pb = [{"id": "b1", "type": "postback", "title": "Go", "next": "x"}]
        out = ev({"m": self.text_node(text=text, buttons=pb)}, "m",
                 ctx={**CTX, "contact": {"username": username}, "private_reply_pending": True})
        shown = shown or ("@maya" if "@" in text else "maya")
        assert out["effects"][0]["text"] == f"Hi {shown}!"

    @pytest.mark.parametrize("text", ["hi https://evil.example/x", "hi www.evil.example", "hi evil.example"])
    def test_public_reply_rejects_links_of_the_commenter(self, text):
        node = self.text_node(text="You said: {{message.text}}", delivery="comment_reply")
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": node}, "m", ctx={**CTX, "message": {"text": text}})
        assert ei.value.code == "link_in_private_reply"
        out = ev({"m": node}, "m", ctx={**CTX, "message": {"text": "hi @studio.ai"}})
        assert out["effects"][0]["text"] == "You said: hi @studio.ai"

    @pytest.mark.parametrize("text", ["Hi {{contact.username}}!", "Hi @{{ contact.username }}!"])
    def test_public_reply_accepts_a_dotted_username(self, text):
        out = ev({"m": self.text_node(text=text, delivery="comment_reply")}, "m",
                 ctx={**CTX, "contact": {"username": "maya.bakes"}})
        assert out["effects"][0]["text"] == "Hi @maya.bakes!"

    def test_public_reply_rejects_buttons(self):
        btns = [{"id": "b1", "type": "postback", "title": "Go", "next": "x"}]
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(delivery="comment_reply", buttons=btns)}, "m")
        assert ei.value.code == "public_reply_buttons"

    def test_public_reply_limit_is_2200_chars(self):
        ok = "x" * 2200
        assert ev({"m": self.text_node(text=ok, delivery="comment_reply")}, "m")
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(text="x" * 2201, delivery="comment_reply")}, "m")
        assert ei.value.code == "text_limit_public"

    def test_plain_dm_limit_is_1000_utf8_bytes(self):
        assert ev({"m": self.text_node(text="y" * 1000)}, "m")
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(text="y" * 1001)}, "m")
        assert ei.value.code == "text_limit_plain"
        # non-ASCII counts by bytes: 500 two-byte chars = 1000 bytes
        assert ev({"m": self.text_node(text="б" * 500)}, "m")
        with pytest.raises(RuntimeValidationError):
            ev({"m": self.text_node(text="б" * 501)}, "m")

    def test_buttons_text_limit_is_640_chars(self):
        btns = [{"id": "b1", "type": "postback", "title": "Go", "next": "x"}]
        assert ev({"m": self.text_node(text="z" * 640, buttons=btns)}, "m")
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(text="z" * 641, buttons=btns)}, "m")
        assert ei.value.code == "text_limit_buttons"

    def test_template_expansion_can_blow_the_limit(self):
        long_field = {"field": {"bio": "b" * 1500}}
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": self.text_node(text="{{field.bio}}")}, "m", ctx={**CTX, **long_field})
        assert ei.value.code == "text_limit_plain"


class TestContextAndPurity:
    def test_context_not_mutated(self):
        ctx = {"contact": {"username": "nick"}, "field": {"n": 1},
               "source": "dm", "private_reply_pending": False}
        before = {"contact": dict(ctx["contact"]), "field": dict(ctx["field"]),
                  "source": ctx["source"], "private_reply_pending": ctx["private_reply_pending"]}
        ev({"m": {"type": "message",
                  "blocks": [{"type": "text", "text": "{{contact.username}} {{field.n}}"}]}},
           "m", ctx=ctx)
        assert ctx["contact"] == before["contact"]
        assert ctx["field"] == before["field"]
        assert ctx["source"] == before["source"]
        assert ctx["private_reply_pending"] == before["private_reply_pending"]
        assert "now" not in ctx

    def test_now_overridden_per_evaluation(self):
        import datetime
        out = ev({"m": {"type": "message",
                       "blocks": [{"type": "text", "text": "{{now}}"}]}}, "m", now=1766227200.0)
        expected = datetime.datetime.fromtimestamp(
            1766227200.0, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert out["effects"][0]["text"] == expected

    def test_errors_never_carry_contact_text(self):
        long_field = {"field": {"bio": "SECRET" + "b" * 1500}}
        with pytest.raises(RuntimeValidationError) as ei:
            ev({"m": {"type": "message",
                      "blocks": [{"type": "text", "text": "{{field.bio}}"}]}},
               "m", ctx={**CTX, **long_field})
        assert "SECRET" not in str(ei.value)

    def test_spec_not_mutated(self):
        nodes = {"m": {"type": "message",
                       "blocks": [{"type": "text", "text": "{{contact.username}}"}]}}
        doc = spec(nodes)
        import copy
        snapshot = copy.deepcopy(doc)
        evaluate(doc, "m", CTX, seed=1, step=1, now=N)
        assert doc == snapshot


class TestTypedTemplateContext:
    def test_typed_values_render_json(self):
        ctx = {**CTX, "field": {"flag": True, "nothing": None, "num": 1.5,
                                "arr": [1, "a"]}}
        out = ev({"m": {"type": "message",
                        "blocks": [{"type": "text", "text":
                                    "{{field.flag}} {{field.nothing}} {{field.num}} {{field.arr}}"}]}},
                 "m", ctx=ctx)
        assert out["effects"][0]["text"] == "true  1.5 [1,\"a\"]"

    def test_flow_and_message_paths(self):
        ctx = {**CTX, "flow": {"attempt": 2}, "message": {"text": "hello"},
               "trigger": {"media_id": "m7"}}
        out = ev({"m": {"type": "message",
                        "blocks": [{"type": "text", "text":
                                    "{{flow.attempt}} {{message.text}} {{trigger.media_id}}"}]}},
                 "m", ctx=ctx)
        assert out["effects"][0]["text"] == "2 hello m7"
