"""Sequence definitions: validation, round trips, replacement and subscription guard."""
from __future__ import annotations

import json
import sqlite3

import pytest

from dmtrigger.sequences import (
    MAX_OFFSET,
    SequenceError,
    get_sequence,
    list_sequences,
    save_sequence,
)
from dmtrigger.store import Store


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "sequences.db")
    try:
        yield store
    finally:
        store.close()


_UNSET = object()


def make_spec(
    key="welcome",
    *,
    name="Welcome series",
    active=_UNSET,
    steps=_UNSET,
):
    spec = {
        "key": key,
        "name": name,
        "steps": steps
        if steps is not _UNSET
        else [
            {"delay_s": 0, "message": {"text": "Hello there"}},
            {
                "delay_s": 60,
                "message": {
                    "text": "Here is the guide",
                    "buttons": [{"title": "Open", "url": "https://example.com/guide"}],
                },
            },
        ],
    }
    if active is not _UNSET:
        spec["active"] = active
    return spec


def expect_error(fn, *args, code, **kwargs) -> SequenceError:
    with pytest.raises(SequenceError) as ei:
        fn(*args, **kwargs)
    assert isinstance(ei.value, ValueError)
    assert ei.value.code == code
    assert isinstance(ei.value.message, str) and ei.value.message
    assert isinstance(ei.value.details, list)
    return ei.value


def create(db, spec=None):
    return save_sequence(db, spec if spec is not None else make_spec(), create=True)


def add_subscription(db, key, contact_id="123", state="active"):
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO contacts (igsid) VALUES (?)", (contact_id,))
        c.execute(
            "INSERT INTO sequence_subscriptions "
            "(sequence_key, contact_id, state, next_step, next_due_at, created_at) "
            "VALUES (?, ?, ?, 1, NULL, 10.0)",
            (key, contact_id, state),
        )


# --------------------------------------------------------------------------- round trips


def test_create_get_list_round_trip_and_key_order(db):
    spec = make_spec(
        name="Привет, 𐍈",
        steps=[
            {"delay_s": 5, "message": {"text": "Первый шаг"}},
            {
                "delay_s": 604800,
                "message": {
                    "text": "Второй шаг",
                    "buttons": [
                        {"title": "Открыть", "url": "https://example.com/раз"},
                        {"title": "Ещё", "url": "https://example.com/two?x=1#frag"},
                    ],
                },
            },
        ],
    )
    created = create(db, spec)
    assert list(created) == ["key", "name", "active", "steps"]
    assert created == {
        "key": "welcome",
        "name": "Привет, 𐍈",
        "active": True,
        "steps": [
            {"delay_s": 5, "message": {"text": "Первый шаг"}},
            {
                "delay_s": 604800,
                "message": {
                    "text": "Второй шаг",
                    "buttons": [
                        {"title": "Открыть", "url": "https://example.com/раз"},
                        {"title": "Ещё", "url": "https://example.com/two?x=1#frag"},
                    ],
                },
            },
        ],
    }
    assert list(created["steps"][0]) == ["delay_s", "message"]
    assert list(created["steps"][0]["message"]) == ["text"]
    assert list(created["steps"][1]["message"]) == ["text", "buttons"]
    assert list(created["steps"][1]["message"]["buttons"][0]) == ["title", "url"]
    assert get_sequence(db, "welcome") == created
    assert list_sequences(db, limit=50, offset=0) == [created]

    # Stored message JSON is canonical and rows use zero-based positions.
    rows = db.q(
        "SELECT position, delay_s, spec FROM sequence_steps "
        "WHERE sequence_key = ? ORDER BY position",
        ("welcome",),
    )
    assert [row[0] for row in rows] == [0, 1]
    assert [row[1] for row in rows] == [5, 604800]
    assert rows[0][2] == '{"text":"Первый шаг"}'
    assert rows[1][2] == (
        '{"buttons":[{"title":"Открыть","url":"https://example.com/раз"},'
        '{"title":"Ещё","url":"https://example.com/two?x=1#frag"}],'
        '"text":"Второй шаг"}'
    )
    assert db.q1("SELECT active FROM sequences WHERE key = ?", ("welcome",))[0] == 1


def test_accepted_input_detached_from_callers_and_outputs(db):
    spec = make_spec(active=False)
    created = create(db, spec)
    assert created["active"] is False
    assert get_sequence(db, "welcome")["active"] is False

    spec["name"] = "Mutated"
    spec["steps"][0]["message"]["text"] = "Mutated"
    spec["steps"][1]["message"]["buttons"][0]["url"] = "https://evil.example"
    assert get_sequence(db, "welcome") == created

    created["steps"][1]["message"]["buttons"][0]["title"] = "Mutated"
    created["steps"].append({"delay_s": 1, "message": {"text": "extra"}})
    got = get_sequence(db, "welcome")
    assert got["steps"][1]["message"]["buttons"][0]["title"] == "Open"
    assert len(got["steps"]) == 2
    got["steps"][0]["message"]["text"] = "changed"
    listed = list_sequences(db, limit=10, offset=0)
    assert listed[0]["steps"][0]["message"]["text"] == "Hello there"
    listed[0]["name"] = "Changed"
    assert get_sequence(db, "welcome")["name"] == "Welcome series"


def test_optional_active_defaults_true_without_changing_stored_message_shape(db):
    created = create(db, {
        "key": "plain",
        "name": "Plain",
        "steps": [{"delay_s": 0, "message": {"text": "x"}}],
    })
    assert created["active"] is True
    message = created["steps"][0]["message"]
    assert message == {"text": "x"}
    assert "buttons" not in message
    raw = db.q1("SELECT spec FROM sequence_steps WHERE sequence_key = ?", ("plain",))[0]
    assert json.loads(raw) == {"text": "x"}


# --------------------------------------------------------------------------- replacement


def test_update_replaces_full_definition_and_defaults_active_true(db):
    created = create(db, make_spec(active=False))
    replacement = {
        "key": "welcome",
        "name": "Replaced",
        "steps": [
            {"delay_s": 1, "message": {"text": "Only step"}},
            {"delay_s": 2, "message": {"text": "Again"}},
            {"delay_s": 3, "message": {"text": "Third"}},
        ],
    }
    updated = save_sequence(db, replacement, create=False)
    assert updated == {
        "key": "welcome",
        "name": "Replaced",
        "active": True,
        "steps": [
            {"delay_s": 1, "message": {"text": "Only step"}},
            {"delay_s": 2, "message": {"text": "Again"}},
            {"delay_s": 3, "message": {"text": "Third"}},
        ],
    }
    assert get_sequence(db, "welcome") == updated
    assert list_sequences(db, limit=50, offset=0) == [updated]
    rows = db.q(
        "SELECT position, delay_s FROM sequence_steps WHERE sequence_key = ? ORDER BY position",
        ("welcome",),
    )
    assert [(r[0], r[1]) for r in rows] == [(0, 1), (1, 2), (2, 3)]
    assert len(rows) == 3


def test_invalid_update_leaves_existing_definition_untouched(db):
    created = create(db)
    err = expect_error(
        save_sequence,
        db,
        make_spec(name="", steps=[{"delay_s": -1, "message": {"text": ""}}]),
        create=False,
        code="invalid_sequence",
    )
    paths = {item["path"] for item in err.details}
    assert "/name" in paths
    assert "/steps/0/delay_s" in paths
    assert "/steps/0/message/text" in paths
    assert get_sequence(db, "welcome") == created


def test_replacement_rolls_back_atomically_on_midway_failure(db):
    created = create(db, make_spec(steps=[
        {"delay_s": 3, "message": {"text": "old one"}},
        {"delay_s": 4, "message": {"text": "old two"}},
    ]))
    with db.tx() as c:
        c.execute(
            "CREATE TRIGGER fail_second_step BEFORE INSERT ON sequence_steps "
            "WHEN NEW.position = 1 BEGIN SELECT RAISE(ABORT, 'boom'); END"
        )
    with pytest.raises(sqlite3.DatabaseError):
        save_sequence(
            db,
            make_spec(
                name="Should not stick",
                active=False,
                steps=[
                    {"delay_s": 10, "message": {"text": "new one"}},
                    {"delay_s": 20, "message": {"text": "new two"}},
                ],
            ),
            create=False,
        )
    assert get_sequence(db, "welcome") == created
    row = db.q1("SELECT name, active FROM sequences WHERE key = ?", ("welcome",))
    assert (row[0], row[1]) == ("Welcome series", 1)
    rows = db.q(
        "SELECT position, delay_s FROM sequence_steps WHERE sequence_key = ? ORDER BY position",
        ("welcome",),
    )
    assert [(r[0], r[1]) for r in rows] == [(0, 3), (1, 4)]


# --------------------------------------------------------------------------- subscription guard


def test_active_subscription_blocks_any_step_layout_change_but_allows_metadata(db):
    created = create(db)
    add_subscription(db, "welcome")

    # Changing text, delay, count/order, or omitting steps all conflict.
    variants = [
        make_spec(steps=[
            {"delay_s": 0, "message": {"text": "Changed"}},
            {"delay_s": 60, "message": {"text": "Here is the guide"}},
        ]),
        make_spec(steps=[
            {"delay_s": 1, "message": {"text": "Hello there"}},
            {"delay_s": 60, "message": {"text": "Here is the guide"}},
        ]),
        make_spec(steps=[{"delay_s": 0, "message": {"text": "Hello there"}}]),
        make_spec(steps=[
            {"delay_s": 0, "message": {"text": "Hello there"}},
            {"delay_s": 60, "message": {"text": "Here is the guide"}},
            {"delay_s": 120, "message": {"text": "Extra"}},
        ]),
    ]
    for variant in variants:
        err = expect_error(save_sequence, db, variant, create=False, code="conflict")
        assert err.details == []
        assert get_sequence(db, "welcome") == created

    # Name and active changes with identical steps remain allowed.
    renamed = make_spec(name="Renamed series", active=False)
    updated = save_sequence(db, renamed, create=False)
    assert updated["name"] == "Renamed series"
    assert updated["active"] is False
    assert updated["steps"] == created["steps"]

    subs = db.q(
        "SELECT sequence_key, contact_id, state, next_step, next_due_at, created_at "
        "FROM sequence_subscriptions ORDER BY id"
    )
    assert [tuple(row) for row in subs] == [
        ("welcome", "123", "active", 1, None, 10.0)
    ]


def test_step_replacement_allowed_without_active_subscription_and_preserves_history(db):
    created = create(db)
    add_subscription(db, "welcome", state="done")
    replacement = make_spec(steps=[
        {"delay_s": 7, "message": {"text": "Fresh start", "buttons": [
            {"title": "Go", "url": "https://example.com/go"}
        ]}},
    ])
    updated = save_sequence(db, replacement, create=False)
    assert updated != created
    assert updated["steps"] == replacement["steps"]
    assert get_sequence(db, "welcome") == updated
    subs = db.q(
        "SELECT sequence_key, contact_id, state, next_step, created_at "
        "FROM sequence_subscriptions WHERE sequence_key = ?",
        ("welcome",),
    )
    assert [tuple(row) for row in subs] == [("welcome", "123", "done", 1, 10.0)]


# --------------------------------------------------------------------------- collisions and missing rows


def test_collisions_and_not_found(db):
    created = create(db)
    err = expect_error(
        save_sequence, db, make_spec(name="Other"), create=True, code="already_exists"
    )
    assert err.details == []
    assert get_sequence(db, "welcome") == created

    err = expect_error(
        save_sequence, db, make_spec(key="absent"), create=False, code="not_found"
    )
    assert err.details == []
    err = expect_error(get_sequence, db, "absent", code="not_found")
    assert err.details == []
    assert list_sequences(db, limit=10, offset=0) == [created]


def test_invalid_identifiers_and_arguments(db):
    for bad_key in ("", "-bad", "_bad", "has space", "я", "a" * 41, 7, None):
        err = expect_error(
            save_sequence, db, make_spec(key=bad_key), create=True, code="invalid_sequence"
        )
        assert {item["path"] for item in err.details} == {"/key"}
    for bad_key in ("", "bad key", "a" * 41, None):
        err = expect_error(get_sequence, db, bad_key, code="invalid_sequence")
        assert {item["path"] for item in err.details} == {"/key"}
    err = expect_error(
        save_sequence, db, make_spec(), create="yes", code="invalid_sequence"
    )
    assert err.details == []
    assert list_sequences(db, limit=10, offset=0) == []


# --------------------------------------------------------------------------- pagination


def test_pagination_orders_by_key_and_bounds_inputs(db):
    for key in ("zeta", "alpha", "mid", "beta"):
        create(db, make_spec(key=key, name=key.upper()))
    assert [s["key"] for s in list_sequences(db, limit=50, offset=0)] == [
        "alpha", "beta", "mid", "zeta"
    ]
    assert [s["key"] for s in list_sequences(db, limit=2, offset=0)] == ["alpha", "beta"]
    assert [s["key"] for s in list_sequences(db, limit=2, offset=2)] == ["mid", "zeta"]
    assert [s["key"] for s in list_sequences(db, limit=2, offset=3)] == ["zeta"]
    assert list_sequences(db, limit=10, offset=4) == []
    assert list_sequences(db, limit=10, offset=MAX_OFFSET) == []
    page = list_sequences(db, limit=2, offset=0)[0]
    assert page["steps"] == make_spec(key="alpha")["steps"]

    for bad_limit in (0, -1, 201, True, 1.0, "10", None):
        err = expect_error(
            list_sequences, db, limit=bad_limit, offset=0, code="invalid_sequence"
        )
        assert err.details == []
    for bad_offset in (-1, MAX_OFFSET + 1, True, 1.0, "0", None):
        err = expect_error(
            list_sequences, db, limit=10, offset=bad_offset, code="invalid_sequence"
        )
        assert err.details == []
    assert len(list_sequences(db, limit=200, offset=0)) == 4


# --------------------------------------------------------------------------- validation rules


def test_root_schema_unknown_fields_and_types(db):
    def paths_of(spec):
        err = expect_error(save_sequence, db, spec, create=True, code="invalid_sequence")
        return err

    for bad in (None, [], "x", 1, True):
        err = paths_of(bad)
        assert err.details == [{"path": "", "message": "a sequence must be a JSON object"}]

    doc = make_spec()
    doc["extra"] = 1
    err = paths_of(doc)
    assert [item["path"] for item in err.details] == ["/extra"]
    assert "unknown" in err.details[0]["message"]

    for field in ("key", "name", "steps"):
        doc = make_spec()
        doc.pop(field)
        err = paths_of(doc)
        assert any(item["path"] == "" and field in item["message"] for item in err.details)

    for bad_active in (1, 0, "true", None, [], {}):
        err = paths_of(make_spec(active=bad_active))
        assert {item["path"] for item in err.details} == {"/active"}

    for bad_name in (None, 3, [], "", "   ", "\t\n", "я" * 121):
        err = paths_of(make_spec(name=bad_name))
        assert {item["path"] for item in err.details} == {"/name"}

    # 120 characters is accepted, including non-ASCII.
    accepted = create(db, make_spec(key="longname", name="я" * 120))
    assert accepted["name"] == "я" * 120


def test_step_and_delay_validation(db):
    def paths_of(steps):
        err = expect_error(
            save_sequence, db, make_spec(steps=steps), create=True, code="invalid_sequence"
        )
        return err

    for bad_steps in (None, {}, "steps", 1, True):
        err = paths_of(bad_steps)
        assert {item["path"] for item in err.details} == {"/steps"}
    err = paths_of([])
    assert {item["path"] for item in err.details} == {"/steps"}
    err = paths_of([{"delay_s": 0, "message": {"text": "x"}}] * 101)
    assert {item["path"] for item in err.details} == {"/steps"}

    for bad_step in (None, [], "x", 1, True):
        err = paths_of([bad_step])
        assert {item["path"] for item in err.details} == {"/steps/0"}
    err = paths_of([{"delay_s": 0, "message": {"text": "x"}, "extra": 1}])
    assert {item["path"] for item in err.details} == {"/steps/0/extra"}
    for field in ("delay_s", "message"):
        bad_step = {"delay_s": 0, "message": {"text": "x"}}
        bad_step.pop(field)
        err = paths_of([bad_step])
        assert any(
            item["path"] == "/steps/0" and field in item["message"]
            for item in err.details
        )

    for bad_delay in (True, False, -1, 604801, 1.0, "1", None, [], {}):
        err = paths_of([{"delay_s": bad_delay, "message": {"text": "x"}}])
        assert {item["path"] for item in err.details} == {"/steps/0/delay_s"}
    # Boundary delays are accepted.
    for index, delay in enumerate((0, 604800)):
        created = create(db, make_spec(
            key=f"delay-{index}",
            steps=[{"delay_s": delay, "message": {"text": "x"}}],
        ))
        assert created["steps"][0]["delay_s"] == delay

    err = paths_of([{"delay_s": 0, "message": "x"}])
    assert {item["path"] for item in err.details} == {"/steps/0/message"}
    err = paths_of([{"delay_s": 0, "message": {"text": "x", "extra": 1}}])
    assert {item["path"] for item in err.details} == {"/steps/0/message/extra"}
    err = paths_of([{"delay_s": 0, "message": {}}])
    assert any(
        item["path"] == "/steps/0/message" and "text" in item["message"]
        for item in err.details
    )


def test_outbound_text_limits_and_buttons(db):
    def paths_of(message):
        err = expect_error(
            save_sequence,
            db,
            make_spec(key="bad", steps=[{"delay_s": 0, "message": message}]),
            create=True,
            code="invalid_sequence",
        )
        return err

    for bad_text in (None, 1, [], {}, "", "   ", "\n\t"):
        err = paths_of({"text": bad_text})
        assert {item["path"] for item in err.details} == {"/steps/0/message/text"}

    # Plain text: 1000 UTF-8 bytes accepted, 1001 rejected.
    exact_bytes = "a" * 1000
    ok = create(db, make_spec(
        key="plain-ok",
        steps=[{"delay_s": 0, "message": {"text": exact_bytes}}],
    ))
    assert ok["steps"][0]["message"]["text"] == exact_bytes

    # Multi-byte characters count by UTF-8 bytes, not code points.
    err = paths_of({"text": "я" * 501})
    assert "1000" in next(
        item["message"] for item in err.details if item["path"] == "/steps/0/message/text"
    )
    ok = create(db, make_spec(
        key="utf8-ok",
        steps=[{"delay_s": 0, "message": {"text": "я" * 500}}],
    ))
    assert len(ok["steps"][0]["message"]["text"].encode("utf-8")) == 1000

    # With buttons: 640 characters accepted, 641 rejected.
    buttons = [{"title": "Open", "url": "https://example.com"}]
    ok = create(db, make_spec(
        key="buttons-ok",
        steps=[{"delay_s": 0, "message": {"text": "b" * 640, "buttons": buttons}}],
    ))
    assert ok["steps"][0]["message"]["buttons"] == buttons
    err = paths_of({"text": "b" * 641, "buttons": buttons})
    assert {item["path"] for item in err.details} == {"/steps/0/message/text"}

    for bad_buttons in (None, {}, "x", [], [buttons[0]] * 4):
        err = paths_of({"text": "x", "buttons": bad_buttons})
        assert {item["path"] for item in err.details} == {"/steps/0/message/buttons"}

    err = paths_of({"text": "x", "buttons": [None]})
    assert {item["path"] for item in err.details} == {"/steps/0/message/buttons/0"}
    err = paths_of({"text": "x", "buttons": [{"title": "Open"}]})
    assert any(
        item["path"] == "/steps/0/message/buttons/0" and "url" in item["message"]
        for item in err.details
    )
    err = paths_of({"text": "x", "buttons": [{"url": "https://example.com"}]})
    assert any(
        item["path"] == "/steps/0/message/buttons/0" and "title" in item["message"]
        for item in err.details
    )
    err = paths_of({"text": "x", "buttons": [
        {"title": "Open", "url": "https://example.com", "extra": 1}
    ]})
    assert {item["path"] for item in err.details} == {"/steps/0/message/buttons/0/extra"}

    for bad_title in (None, 1, "", "   ", "t" * 21):
        err = paths_of({"text": "x", "buttons": [
            {"title": bad_title, "url": "https://example.com"}
        ]})
        assert {item["path"] for item in err.details} == {
            "/steps/0/message/buttons/0/title"
        }

    for bad_url in (
        None,
        1,
        "",
        "   ",
        "http://example.com",
        "example.com",
        "//example.com",
        "https://",
        "https://user:pw@example.com",
        "https://user@example.com",
        "https://example.com/a b",
        " https://example.com",
    ):
        err = paths_of({"text": "x", "buttons": [
            {"title": "Open", "url": bad_url}
        ]})
        assert {item["path"] for item in err.details} == {
            "/steps/0/message/buttons/0/url"
        }

    # One and three valid buttons are accepted with boundary titles.
    for key, count in (("one-button", 1), ("three-buttons", 3)):
        btns = [
            {"title": f"{index + 1}" + "x" * 19, "url": f"https://example.com/{index}"}
            for index in range(count)
        ]
        created = create(db, make_spec(
            key=key,
            steps=[{"delay_s": 0, "message": {"text": "x", "buttons": btns}}],
        ))
        assert created["steps"][0]["message"]["buttons"] == btns


def test_unicode_and_non_utf8_text_validation(db):
    def expect_utf8_error(spec):
        err = expect_error(
            save_sequence, db, spec, create=True, code="invalid_sequence"
        )
        assert all("UTF-8" in item["message"] for item in err.details)
        for item in err.details:
            item["path"].encode("utf-8")
            item["message"].encode("utf-8")
        return err

    err = expect_utf8_error(make_spec(key="bad\ud800"))
    assert {item["path"] for item in err.details} == {"/key"}
    err = expect_utf8_error(make_spec(name="bad\ud800"))
    assert {item["path"] for item in err.details} == {"/name"}
    err = expect_utf8_error(make_spec(steps=[
        {"delay_s": 0, "message": {"text": "bad\ud800"}}
    ]))
    assert {item["path"] for item in err.details} == {"/steps/0/message/text"}
    err = expect_utf8_error(make_spec(steps=[
        {"delay_s": 0, "message": {"text": "x", "buttons": [
            {"title": "bad\ud800", "url": "https://example.com"}
        ]}}
    ]))
    assert {item["path"] for item in err.details} == {
        "/steps/0/message/buttons/0/title"
    }
    err = expect_utf8_error(make_spec(steps=[
        {"delay_s": 0, "message": {"text": "x", "buttons": [
            {"title": "Open", "url": "https://example.com/\ud800"}
        ]}}
    ]))
    assert {item["path"] for item in err.details} == {
        "/steps/0/message/buttons/0/url"
    }

    # A real astral character (surrogate pair in JSON) is valid UTF-8 and round-trips.
    created = create(db, make_spec(
        key="emoji",
        name="Привет 😀",
        steps=[{"delay_s": 0, "message": {
            "text": "Шаг 😀",
            "buttons": [{"title": "😀", "url": "https://example.com/😀"}],
        }}],
    ))
    assert get_sequence(db, "emoji") == created


def test_json_pointer_details_are_escaped_and_safe(db):
    doc = make_spec()
    doc["a/b~c"] = 1
    doc["a/b~d"] = 2
    doc["surrogate\ud800key"] = 3
    doc[1] = 4
    err = expect_error(save_sequence, db, doc, create=True, code="invalid_sequence")
    paths = [item["path"] for item in err.details]
    assert "/a~1b~0c" in paths
    assert "/a~1b~0d" in paths
    assert "" in paths  # surrogate and non-string keys cannot enter a safe pointer
    assert all("surrogate" not in path and "\ud800" not in path for path in paths)
    for item in err.details:
        item["path"].encode("utf-8")
        item["message"].encode("utf-8")
    # Nothing was persisted from the bad document.
    assert list_sequences(db, limit=10, offset=0) == []
