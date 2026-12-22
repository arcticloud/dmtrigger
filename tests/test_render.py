import pytest


def test_render_interpolates_only_documented_paths_once():
    from dmtrigger.render import render

    context = {
        "contact": {"username": "{{field.score}}", "private": "hidden", "email": None},
        "field": {"score": 8},
        "flow": {"flags": [True, None]},
        "now": "2026-12-21T00:00:00Z",
    }
    assert render(
        "{{contact.username}} {{ field.score }} {{flow.flags}} {{contact.email}} "
        "{{contact.private}} {{field.missing}} {{now}}", context,
    ) == "{{field.score}} 8 [true,null]    2026-12-21T00:00:00Z"


@pytest.mark.parametrize(("field", "op", "operand", "expected"), [
    ("field.absent", "neq", 1, False),
    ("field.absent", "not_in", [], False),
    ("field.null", "exists", None, True),
    ("field.null", "eq", None, True),
    ("field.flag", "is_true", None, True),
    ("field.number", "is_true", None, False),
    ("field.flag", "eq", 1, False),
    ("field.number", "gte", 1.0, True),
    ("field.number", "lt", "2", False),
    ("field.text", "lt", "beta", True),
    ("field.text", "contains", 1, False),
    ("field.list", "contains", {"enabled": 1}, False),
    ("field.list", "contains", {"enabled": True}, True),
    ("field.flag", "in", [1, True], True),
    ("field.flag", "not_in", "true", False),
    ("contact.private", "exists", None, False),
])
def test_predicates_use_typed_json_values(field, op, operand, expected):
    from dmtrigger.render import matches

    context = {
        "contact": {"private": "hidden"},
        "field": {"null": None, "flag": True, "number": 1, "text": "alpha", "list": [{"enabled": True}]},
    }
    assert matches({"field": field, "op": op, "value": operand}, context) is expected


@pytest.mark.parametrize(("template", "named", "unnamed"), [
    ("{{contact.first_name}}, what next?", "Ann, what next?", "What next?"),
    ("{{ contact.username }},  что показать?", "ann,  что показать?", "Что показать?"),
    ("Hi, {{contact.first_name}}!", "Hi, Ann!", "Hi!"),
    ("One\n{{contact.first_name}}, two", "One\nAnn, two", "One\nTwo"),
    ("Your name: {{contact.first_name}}", "Your name: Ann", "Your name: "),
    ("{{contact.first_name}},", "Ann,", ""),
    ("{{contact.email}}, {{field.city}}", ", ", ", "),
])
def test_an_unknown_name_takes_its_comma_along(template, named, unnamed):
    from dmtrigger.render import render_text

    assert render_text(template, {"contact": {"first_name": "Ann", "username": "ann"}}) == named
    assert render_text(template, {"contact": {"first_name": None}}) == unnamed
