from __future__ import annotations

import copy
import json

import pytest

from dmtrigger import analytics
from dmtrigger.contacts import ContactError, create_contact, delete_contact, set_consent
from dmtrigger.delivery import EnqueueConflict, enqueue
from dmtrigger.flow_runs import postback
from dmtrigger.inbox import ensure_thread, set_pause
from dmtrigger.store import Store

FLOW_ID = "flow1"
CONTACT = "1001"
OTHER_CONTACT = "2002"
NONCE_YES = "1" * 32
NONCE_NO = "2" * 32
NONCE_EXTRA = "3" * 32
_UNSET = object()


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path / "flow_runs_postback.db")
    try:
        yield db
    finally:
        db.close()


def default_wait_buttons() -> list[dict]:
    return [
        {"button_id": "yes", "nonce": NONCE_YES, "target": "yes_target"},
        {"button_id": "no", "nonce": NONCE_NO, "target": "no_target"},
    ]


def menu_spec(*, menu_buttons: list[dict] | None = None) -> dict:
    if menu_buttons is None:
        menu_buttons = [
            {"id": "yes", "type": "postback", "title": "Yes", "next": "yes_target"},
            {"id": "url", "type": "url", "title": "Docs", "url": "https://example.com/docs"},
            {"id": "no", "type": "postback", "title": "No", "next": "no_target"},
        ]
    return {
        "schema": 1,
        "id": FLOW_ID,
        "name": "Menu",
        "entry": "entry",
        "variables": {},
        "triggers": [],
        "nodes": {
            "entry": {"type": "start", "next": "menu"},
            "menu": {
                "type": "message",
                "blocks": [
                    {"type": "text", "text": "Pick one"},
                    {"type": "buttons", "buttons": copy.deepcopy(menu_buttons)},
                ],
            },
            "yes_target": {"type": "end"},
            "no_target": {"type": "end"},
            "other_target": {"type": "end"},
        },
    }


def seed_flow(
    store: Store,
    *,
    versions: tuple[tuple[int, dict], ...] | None = None,
    active_version: int = 1,
    draft: str = "{}",
) -> None:
    if versions is None:
        versions = ((1, menu_spec()),)
    with store.tx() as c:
        c.execute(
            "INSERT INTO flow_defs (id, name, draft, active_version, created_at,"
            " updated_at, deleted_at) VALUES (?, 'Menu', ?, NULL, 1.0, 1.0, NULL)",
            (FLOW_ID, draft),
        )
        for version, spec in versions:
            c.execute(
                "INSERT INTO flow_versions (flow_id, version, spec, created_at)"
                " VALUES (?, ?, ?, 1.0)",
                (FLOW_ID, version, json.dumps(spec, ensure_ascii=False)),
            )
        c.execute(
            "UPDATE flow_defs SET active_version = ? WHERE id = ?",
            (active_version, FLOW_ID),
        )


def add_contact(store: Store, igsid: str = CONTACT, *, optin: str | None = None) -> None:
    profile = {"username": "alice"}
    if optin is not None:
        profile["optin"] = optin
    create_contact(store, igsid, profile, now=1.0)


def insert_waiting_run(
    store: Store,
    *,
    flow_version: int = 1,
    contact_id: str = CONTACT,
    state: str = "waiting",
    current_node: str | None = "menu",
    node_id: str = "menu",
    steps: int = 2,
    generation: int = 2,
    created_at: float = 40.0,
    updated_at: float = 40.0,
    expires_at: object = 100.0,
    wait_buttons: list[dict] | None = None,
    extra_data: dict | None = None,
    event_id: str = "comment:c1",
    source_event_id: str = "external:seed",
) -> int:
    entries = default_wait_buttons() if wait_buttons is None else wait_buttons
    wait: dict = {
        "node_id": node_id,
        "generation": generation,
        "created_at": created_at,
        "buttons": copy.deepcopy(entries),
    }
    if expires_at is not _UNSET:
        wait["expires_at"] = expires_at
    data: dict = {
        "source": "comment",
        "event": {
            "id": event_id,
            "type": "comment",
            "contact_id": contact_id,
            "at": 1.0,
            "text": "menu",
            "username": "alice",
            "media_id": "media-1",
            "comment_id": "comment-1",
        },
        "_wait": wait,
    }
    if extra_data:
        data.update(extra_data)
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with store.tx() as c:
        cur = c.execute(
            "INSERT INTO flow_runs (flow_id, flow_version, contact_id, trigger_id,"
            " source_event_id, source, current_node, state, data, seed, steps, depth,"
            " next_due_at, error, created_at, updated_at)"
            " VALUES (?, ?, ?, NULL, ?, 'comment', ?, ?, ?, 11, ?, 0, NULL, NULL, 10.0, ?)",
            (
                FLOW_ID,
                flow_version,
                contact_id,
                source_event_id,
                current_node,
                state,
                encoded,
                steps,
                updated_at,
            ),
        )
        run_id = int(cur.lastrowid)
        for entry in entries:
            c.execute(
                "INSERT INTO run_buttons (nonce, run_id, node_id, button_id, target,"
                " consumed_at) VALUES (?, ?, ?, ?, ?, NULL)",
                (entry["nonce"], run_id, node_id, entry["button_id"], entry["target"]),
            )
        return run_id


def add_unconfirmed_send(store: Store, run_id: int) -> int:
    with store.tx() as c:
        job_id = enqueue(
            c,
            "send_dm",
            contact_id=CONTACT,
            dedupe_key=f"run:{run_id}:send:menu",
            due_at=40.0,
            now=40.0,
            params={"text": "Pick one", "buttons": []},
            run_id=run_id,
        )
        c.execute(
            "UPDATE jobs SET status = 'unconfirmed', attempts = 1, result = ?"
            " WHERE id = ?",
            (json.dumps({"error": "timeout"}), job_id),
        )
        return job_id


def snapshot(store: Store, run_id: int) -> dict:
    return {
        "run": tuple(store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))),
        "buttons": [
            tuple(row)
            for row in store.q("SELECT * FROM run_buttons ORDER BY nonce")
        ],
        "jobs": [tuple(row) for row in store.q("SELECT * FROM jobs ORDER BY id")],
        "events": [tuple(row) for row in store.q("SELECT * FROM events WHERE type<>'contact_created' ORDER BY id")],
        "threads": [tuple(row) for row in store.q("SELECT * FROM threads ORDER BY id")],
    }


def call_postback(
    store: Store,
    payload: str,
    *,
    contact_id: str = CONTACT,
    now: float = 50.0,
) -> bool:
    with store.tx() as c:
        return postback(c, contact_id=contact_id, payload=payload, now=now)


def rewrite_wait(store: Store, run_id: int, mutate) -> None:
    with store.tx() as c:
        raw = c.execute(
            "SELECT data FROM flow_runs WHERE id = ?", (run_id,)
        ).fetchone()[0]
        data = json.loads(raw)
        mutate(data)
        c.execute(
            "UPDATE flow_runs SET data = ? WHERE id = ?",
            (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")), run_id),
        )


def q1_payload(run_id: int, button: str, nonce: str, node: str = "menu") -> str:
    return f"dmtrigger2:{run_id}:{node}:{nonce}"


# --------------------------------------------------------------------------- happy path


def test_valid_postback_resumes_wait_consumes_siblings_and_enqueues_one_step(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    payload = q1_payload(run_id, "yes", NONCE_YES)

    assert call_postback(store, payload, now=50.0) is True

    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "running"
    assert run["current_node"] == "yes_target"
    assert run["steps"] == 2
    assert run["next_due_at"] is None
    assert run["error"] is None
    assert run["updated_at"] == 50.0
    data = json.loads(run["data"])
    assert "_wait" not in data
    assert data["source"] == "comment"
    assert data["event"]["id"] == "comment:c1"

    buttons = store.q("SELECT * FROM run_buttons ORDER BY nonce")
    assert [(row["nonce"], row["consumed_at"]) for row in buttons] == [
        (NONCE_YES, 50.0),
        (NONCE_NO, 50.0),
    ]

    jobs = store.q("SELECT * FROM jobs ORDER BY id")
    assert len(jobs) == 1
    job = jobs[0]
    assert job["kind"] == "run_step"
    assert job["run_id"] == run_id
    assert job["contact_id"] == CONTACT
    assert job["dedupe_key"] == f"run:{run_id}:step:2"
    assert job["due_at"] == 50.0
    assert job["status"] == "pending"
    assert job["flow_id"] is None
    assert json.loads(job["params"]) == {"run_id": run_id}

    events = store.q("SELECT * FROM events WHERE type<>'contact_created' ORDER BY id")
    assert len(events) == 1
    event = events[0]
    assert event["type"] == analytics.BUTTON_CLICKED
    assert event["at"] == 50.0
    assert event["contact_id"] == CONTACT
    assert event["flow_id"] == FLOW_ID
    assert event["node_id"] == "menu"
    assert event["button_id"] == "yes"
    assert event["event_key"] == f"run:{run_id}:button:{NONCE_YES}:clicked"
    assert json.loads(event["meta"]) == {
        "run_id": run_id,
        "step": 2,
        "target": "yes_target",
    }
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("expires_at", [_UNSET, None])
def test_wait_without_an_expiry_can_resume(store, expires_at):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store, expires_at=expires_at)
    payload = q1_payload(run_id, "no", NONCE_NO)

    assert call_postback(store, payload, now=500.0) is True
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "running"
    assert run["current_node"] == "no_target"


def test_valid_postback_resumes_waiting_run_whose_send_is_unconfirmed(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    send_id = add_unconfirmed_send(store, run_id)
    before_send = tuple(store.q1("SELECT * FROM jobs WHERE id = ?", (send_id,)))
    payload = q1_payload(run_id, "no", NONCE_NO)

    assert call_postback(store, payload, now=60.0) is True

    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "running"
    assert run["current_node"] == "no_target"
    assert tuple(store.q1("SELECT * FROM jobs WHERE id = ?", (send_id,))) == before_send
    new_jobs = store.q(
        "SELECT * FROM jobs WHERE dedupe_key = ?", (f"run:{run_id}:step:2",)
    )
    assert len(new_jobs) == 1
    assert new_jobs[0]["kind"] == "run_step"
    assert new_jobs[0]["due_at"] == 60.0
    event = store.q1("SELECT * FROM events WHERE type<>'contact_created'")
    assert event["type"] == analytics.BUTTON_CLICKED
    assert event["button_id"] == "no"


def test_replayed_or_sibling_button_after_resume_is_ignored_without_new_writes(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    payload_yes = q1_payload(run_id, "yes", NONCE_YES)
    payload_no = q1_payload(run_id, "no", NONCE_NO)

    with store.tx() as c:
        assert postback(c, contact_id=CONTACT, payload=payload_yes, now=50.0) is True
        assert postback(c, contact_id=CONTACT, payload=payload_yes, now=51.0) is False
        assert postback(c, contact_id=CONTACT, payload=payload_no, now=52.0) is False

    before = snapshot(store, run_id)
    assert call_postback(store, payload_yes, now=60.0) is False
    assert call_postback(store, payload_no, now=61.0) is False
    assert snapshot(store, run_id) == before
    assert len(store.q("SELECT * FROM jobs")) == 1
    assert len(store.q("SELECT * FROM events WHERE type<>'contact_created'")) == 1


def test_postback_uses_pinned_version_not_active_version_or_draft(store):
    add_contact(store)
    pinned_spec = menu_spec()
    active_spec = menu_spec(
        menu_buttons=[
            {"id": "yes", "type": "postback", "title": "Yes", "next": "other_target"},
            {"id": "no", "type": "postback", "title": "No", "next": "no_target"},
        ]
    )
    seed_flow(
        store,
        versions=((1, pinned_spec), (2, active_spec)),
        active_version=2,
        draft=json.dumps(pinned_spec),
    )
    run_id = insert_waiting_run(store, flow_version=1)
    payload = q1_payload(run_id, "yes", NONCE_YES)

    assert call_postback(store, payload, now=50.0) is True
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["current_node"] == "yes_target"
    assert run["flow_version"] == 1


def test_button_absent_from_pinned_version_is_rejected_even_when_active_has_it(store):
    add_contact(store)
    pinned_spec = menu_spec(
        menu_buttons=[
            {"id": "no", "type": "postback", "title": "No", "next": "no_target"}
        ]
    )
    active_spec = menu_spec()
    seed_flow(
        store,
        versions=((1, pinned_spec), (2, active_spec)),
        active_version=2,
        draft=json.dumps(active_spec),
    )
    run_id = insert_waiting_run(
        store,
        flow_version=1,
        wait_buttons=[
            {"button_id": "yes", "nonce": NONCE_YES, "target": "yes_target"}
        ],
    )
    before = snapshot(store, run_id)

    assert call_postback(store, q1_payload(run_id, "yes", NONCE_YES), now=50.0) is False
    assert snapshot(store, run_id) == before


# --------------------------------------------------------------------------- payload / args / ownership


def test_malformed_payloads_and_unknown_buttons_return_false_without_mutation(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    before = snapshot(store, run_id)
    invalid_payloads = [
        "",
        "dmtrigger2",
        "dmtrigger2:",
        "dmtrigger:1:menu:" + NONCE_YES,
        f"dmtrigger2:0:menu:{NONCE_YES}",
        f"dmtrigger2:01:menu:{NONCE_YES}",
        f"dmtrigger2:-1:menu:{NONCE_YES}",
        f"dmtrigger2:{1 << 63}:menu:{NONCE_YES}",
        f"dmtrigger2:{run_id}:menu:{'A' * 32}",
        f"dmtrigger2:{run_id}:menu:{'a' * 31}",
        f"dmtrigger2:{run_id}:menu:{NONCE_YES}0",
        f"dmtrigger2:{run_id}:menu:{NONCE_YES}:extra",
        f" dmtrigger2:{run_id}:menu:{NONCE_YES}",
        f"dmtrigger2:{run_id}:bad node:{NONCE_YES}",
        f"dmtrigger2:{run_id}:{'n' * 41}:{NONCE_YES}",
        f"dmtrigger2:{run_id}:menu:{'f' * 32}",
        f"dmtrigger2:{run_id + 1}:menu:{NONCE_YES}",
        f"dmtrigger2:{run_id}:other:{NONCE_YES}",
        f"dmtrigger2:{run_id}:menu:{NONCE_NO}x",
    ]
    for payload in invalid_payloads:
        assert call_postback(store, payload, now=50.0) is False, payload
    assert snapshot(store, run_id) == before


def test_invalid_api_arguments_raise_invalid_contact_without_mutation(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    payload = q1_payload(run_id, "yes", NONCE_YES)
    before = snapshot(store, run_id)

    for bad_contact in ("", "abc", "1" * 26, "1001\n", None, 1001, True):
        with pytest.raises(ContactError) as exc_info:
            call_postback(store, payload, contact_id=bad_contact, now=50.0)
        assert exc_info.value.code == "invalid_contact"
    for bad_now in (True, False, None, "50", float("nan"), float("inf"), -float("inf")):
        with pytest.raises(ContactError) as exc_info:
            call_postback(store, payload, now=bad_now)
        assert exc_info.value.code == "invalid_contact"
    for bad_payload in (None, 123, b"dmtrigger2", ["dmtrigger2"]):
        with pytest.raises(ContactError) as exc_info:
            call_postback(store, bad_payload, now=50.0)
        assert exc_info.value.code == "invalid_contact"

    assert snapshot(store, run_id) == before


def test_foreign_or_missing_contact_cannot_resume_another_contacts_run(store):
    add_contact(store)
    add_contact(store, OTHER_CONTACT)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    payload = q1_payload(run_id, "yes", NONCE_YES)
    before = snapshot(store, run_id)

    assert call_postback(store, payload, contact_id=OTHER_CONTACT, now=50.0) is False
    assert call_postback(store, payload, contact_id="9999", now=50.0) is False
    assert snapshot(store, run_id) == before


# --------------------------------------------------------------------------- state and metadata corruption


@pytest.mark.parametrize(
    "state",
    ["running", "delayed", "paused", "done", "failed", "cancelled"],
)
def test_non_waiting_run_is_not_resumed(store, state):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store, state=state)
    before = snapshot(store, run_id)

    assert call_postback(store, q1_payload(run_id, "yes", NONCE_YES), now=50.0) is False
    assert snapshot(store, run_id) == before


def test_current_node_mismatch_is_not_resumed(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store, current_node="other_target")
    before = snapshot(store, run_id)

    assert call_postback(store, q1_payload(run_id, "yes", NONCE_YES), now=50.0) is False
    assert snapshot(store, run_id) == before


@pytest.mark.parametrize(
    "case",
    [
        "missing_wait",
        "wait_not_object",
        "wait_node_differs",
        "generation_stale",
        "generation_bool",
        "negative_steps",
        "wait_buttons_empty",
        "wait_buttons_not_list",
        "clicked_missing_from_wait",
        "duplicate_wait_nonce",
        "bad_nonce_shape",
        "wait_target_differs",
        "db_target_differs",
        "db_button_id_differs",
        "extra_button_in_db",
        "sibling_missing_in_db",
        "sibling_consumed",
        "takeover_key_present",
        "corrupt_run_data",
        "corrupt_pinned_spec",
        "pinned_button_missing",
        "pinned_wrong_target",
    ],
)
def test_inconsistent_wait_state_is_rejected_without_mutation(store, case):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    payload = q1_payload(run_id, "yes", NONCE_YES)

    if case == "missing_wait":
        rewrite_wait(store, run_id, lambda data: data.pop("_wait"))
    elif case == "wait_not_object":
        rewrite_wait(store, run_id, lambda data: data.__setitem__("_wait", []))
    elif case == "wait_node_differs":
        rewrite_wait(store, run_id, lambda data: data["_wait"].__setitem__("node_id", "other_target"))
    elif case == "generation_stale":
        rewrite_wait(store, run_id, lambda data: data["_wait"].__setitem__("generation", 1))
    elif case == "generation_bool":
        with store.tx() as c:
            c.execute("UPDATE flow_runs SET steps = 1 WHERE id = ?", (run_id,))
        rewrite_wait(store, run_id, lambda data: data["_wait"].update({"generation": True, "created_at": 40.0}))
    elif case == "negative_steps":
        with store.tx() as c:
            c.execute("UPDATE flow_runs SET steps = -1 WHERE id = ?", (run_id,))
        rewrite_wait(store, run_id, lambda data: data["_wait"].__setitem__("generation", -1))
    elif case == "wait_buttons_empty":
        rewrite_wait(store, run_id, lambda data: data["_wait"].__setitem__("buttons", []))
    elif case == "wait_buttons_not_list":
        rewrite_wait(store, run_id, lambda data: data["_wait"].__setitem__("buttons", {}))
    elif case == "clicked_missing_from_wait":
        rewrite_wait(
            store,
            run_id,
            lambda data: data["_wait"].__setitem__(
                "buttons", [default_wait_buttons()[1]]
            ),
        )
    elif case == "duplicate_wait_nonce":
        rewrite_wait(
            store,
            run_id,
            lambda data: data["_wait"]["buttons"].append(
                copy.deepcopy(data["_wait"]["buttons"][0])
            ),
        )
    elif case == "bad_nonce_shape":
        rewrite_wait(
            store,
            run_id,
            lambda data: data["_wait"]["buttons"][0].__setitem__(
                "nonce", "A" * 32
            ),
        )
    elif case == "wait_target_differs":
        rewrite_wait(
            store,
            run_id,
            lambda data: data["_wait"]["buttons"][0].__setitem__("target", "no_target"),
        )
    elif case == "db_target_differs":
        with store.tx() as c:
            c.execute(
                "UPDATE run_buttons SET target = 'no_target' WHERE nonce = ?",
                (NONCE_YES,),
            )
    elif case == "db_button_id_differs":
        with store.tx() as c:
            c.execute(
                "UPDATE run_buttons SET button_id = 'no' WHERE nonce = ?",
                (NONCE_YES,),
            )
    elif case == "extra_button_in_db":
        with store.tx() as c:
            c.execute(
                "INSERT INTO run_buttons (nonce, run_id, node_id, button_id, target,"
                " consumed_at) VALUES (?, ?, 'menu', 'extra', 'yes_target', NULL)",
                (NONCE_EXTRA, run_id),
            )
    elif case == "sibling_missing_in_db":
        with store.tx() as c:
            c.execute("DELETE FROM run_buttons WHERE nonce = ?", (NONCE_NO,))
    elif case == "sibling_consumed":
        with store.tx() as c:
            c.execute(
                "UPDATE run_buttons SET consumed_at = 1.0 WHERE nonce = ?",
                (NONCE_NO,),
            )
    elif case == "takeover_key_present":
        rewrite_wait(
            store,
            run_id,
            lambda data: data.__setitem__(
                "_takeover", {"state": "waiting", "next_due_at": None}
            ),
        )
    elif case == "corrupt_run_data":
        with store.tx() as c:
            c.execute("UPDATE flow_runs SET data = 'not json' WHERE id = ?", (run_id,))
    elif case == "corrupt_pinned_spec":
        with store.tx() as c:
            c.execute(
                "UPDATE flow_versions SET spec = '{broken' WHERE flow_id = ? AND version = 1",
                (FLOW_ID,),
            )
    elif case == "pinned_button_missing":
        spec = menu_spec(
            menu_buttons=[
                {"id": "no", "type": "postback", "title": "No", "next": "no_target"}
            ]
        )
        with store.tx() as c:
            c.execute(
                "UPDATE flow_versions SET spec = ? WHERE flow_id = ? AND version = 1",
                (json.dumps(spec), FLOW_ID),
            )
    elif case == "pinned_wrong_target":
        spec = menu_spec(
            menu_buttons=[
                {"id": "yes", "type": "postback", "title": "Yes", "next": "other_target"},
                {"id": "no", "type": "postback", "title": "No", "next": "no_target"},
            ]
        )
        with store.tx() as c:
            c.execute(
                "UPDATE flow_versions SET spec = ? WHERE flow_id = ? AND version = 1",
                (json.dumps(spec), FLOW_ID),
            )
    else:
        raise AssertionError(f"unknown case {case}")

    before = snapshot(store, run_id)
    assert call_postback(store, payload, now=50.0) is False, case
    assert snapshot(store, run_id) == before, case


@pytest.mark.parametrize(
    "created_at,expires_at,now",
    [
        (40.0, 100.0, 39.0),
        (40.0, 100.0, 100.0),
        (40.0, 100.0, 101.0),
        (40.0, 50.0, 50.0),
        ("40", 100.0, 50.0),
        (None, 100.0, 50.0),
        (40.0, "100", 50.0),
        (40.0, True, 50.0),
        (40.0, False, 50.0),
    ],
)
def test_invalid_or_expired_wait_timestamps_are_rejected(store, created_at, expires_at, now):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store, created_at=created_at, expires_at=expires_at)
    before = snapshot(store, run_id)

    assert call_postback(store, q1_payload(run_id, "yes", NONCE_YES), now=now) is False
    assert snapshot(store, run_id) == before


# --------------------------------------------------------------------------- consent / pause / takeover


@pytest.mark.parametrize(
    "gate",
    [
        "optout_profile",
        "optout_later",
        "deleted_contact",
        "takeover_pause",
        "thread_paused_forever",
        "thread_paused_until_future",
    ],
)
def test_consent_deleted_contact_takeover_and_pause_block_postback(store, gate):
    if gate == "deleted_contact":
        add_contact(store)
    elif gate == "optout_profile":
        add_contact(store, optin="out")
    else:
        add_contact(store, optin="in")
    seed_flow(store)
    run_id = insert_waiting_run(store)
    payload = q1_payload(run_id, "yes", NONCE_YES)

    if gate == "optout_later":
        with store.tx() as c:
            set_consent(c, CONTACT, "out", now=20.0)
    elif gate == "deleted_contact":
        assert delete_contact(store, CONTACT, now=20.0) is True
    elif gate == "takeover_pause":
        with store.tx() as c:
            ensure_thread(c, CONTACT, now=40.0)
            set_pause(c, CONTACT, paused=True, until=None, now=45.0)
    elif gate == "thread_paused_forever":
        with store.tx() as c:
            ensure_thread(c, CONTACT, now=40.0)
            c.execute(
                "UPDATE threads SET automation_paused_forever = 1,"
                " automation_paused_until = NULL WHERE contact_id = ?",
                (CONTACT,),
            )
    elif gate == "thread_paused_until_future":
        with store.tx() as c:
            ensure_thread(c, CONTACT, now=40.0)
            c.execute(
                "UPDATE threads SET automation_paused_forever = 0,"
                " automation_paused_until = 80.0 WHERE contact_id = ?",
                (CONTACT,),
            )

    before = snapshot(store, run_id)
    assert call_postback(store, payload, now=50.0) is False, gate
    assert snapshot(store, run_id) == before, gate


def test_postback_resumes_after_a_finite_thread_pause_elapses(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    with store.tx() as c:
        ensure_thread(c, CONTACT, now=40.0)
        c.execute(
            "UPDATE threads SET automation_paused_forever = 0,"
            " automation_paused_until = 80.0 WHERE contact_id = ?",
            (CONTACT,),
        )

    assert call_postback(store, q1_payload(run_id, "yes", NONCE_YES), now=80.0) is True
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "running"
    assert run["current_node"] == "yes_target"


# --------------------------------------------------------------------------- transactions and dedupe


def test_postback_does_not_commit_or_roll_back_for_caller(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    before = snapshot(store, run_id)

    class Boom(Exception):
        pass

    with pytest.raises(Boom):
        with store.tx() as c:
            assert postback(
                c,
                contact_id=CONTACT,
                payload=q1_payload(run_id, "yes", NONCE_YES),
                now=50.0,
            ) is True
            assert c.in_transaction
            raise Boom()

    assert snapshot(store, run_id) == before


def test_error_after_analytics_insert_compensates_run_buttons_and_event(store, monkeypatch):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    before = snapshot(store, run_id)
    import dmtrigger.flow_runs as flow_runs_module

    real_record = flow_runs_module.analytics.record

    def record_then_fail(c, event_type, **kwargs):
        event_id = real_record(c, event_type, **kwargs)
        if event_type == analytics.BUTTON_CLICKED:
            raise RuntimeError("simulated failure after analytics insert")
        return event_id

    monkeypatch.setattr(flow_runs_module.analytics, "record", record_then_fail)
    with store.tx() as c:
        with pytest.raises(RuntimeError, match="simulated failure after analytics insert"):
            postback(
                c,
                contact_id=CONTACT,
                payload=q1_payload(run_id, "yes", NONCE_YES),
                now=50.0,
            )

    assert snapshot(store, run_id) == before
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_error_after_enqueue_insert_compensates_run_buttons_job_and_event(store, monkeypatch):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    before = snapshot(store, run_id)
    import dmtrigger.flow_runs as flow_runs_module

    real_enqueue = flow_runs_module.enqueue

    def enqueue_then_fail(c, kind, **kwargs):
        real_enqueue(c, kind, **kwargs)
        raise RuntimeError("simulated failure after enqueue insert")

    monkeypatch.setattr(flow_runs_module, "enqueue", enqueue_then_fail)
    with store.tx() as c:
        with pytest.raises(RuntimeError, match="simulated failure after enqueue insert"):
            postback(
                c,
                contact_id=CONTACT,
                payload=q1_payload(run_id, "yes", NONCE_YES),
                now=50.0,
            )

    assert snapshot(store, run_id) == before
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_enqueue_conflict_rolls_back_and_preserves_existing_job(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    with store.tx() as c:
        existing_id = enqueue(
            c,
            "send_dm",
            contact_id=CONTACT,
            dedupe_key=f"run:{run_id}:step:2",
            due_at=5.0,
            now=1.0,
            params={"text": "keep"},
        )
    before = snapshot(store, run_id)
    before_existing = tuple(store.q1("SELECT * FROM jobs WHERE id = ?", (existing_id,)))

    with store.tx() as c:
        with pytest.raises(EnqueueConflict):
            postback(
                c,
                contact_id=CONTACT,
                payload=q1_payload(run_id, "yes", NONCE_YES),
                now=50.0,
            )

    assert snapshot(store, run_id) == before
    existing = store.q1("SELECT * FROM jobs WHERE id = ?", (existing_id,))
    assert tuple(existing) == before_existing
    assert existing["kind"] == "send_dm"
    assert json.loads(existing["params"]) == {"text": "keep"}
    with store.tx() as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_identical_existing_successor_job_is_reused_without_duplicate_or_retime(store):
    add_contact(store)
    seed_flow(store)
    run_id = insert_waiting_run(store)
    with store.tx() as c:
        existing_id = enqueue(
            c,
            "run_step",
            contact_id=CONTACT,
            dedupe_key=f"run:{run_id}:step:2",
            due_at=5.0,
            now=1.0,
            params={"run_id": run_id},
            run_id=run_id,
        )
    before_existing = tuple(store.q1("SELECT * FROM jobs WHERE id = ?", (existing_id,)))

    assert call_postback(store, q1_payload(run_id, "yes", NONCE_YES), now=50.0) is True

    jobs = store.q("SELECT * FROM jobs ORDER BY id")
    assert len(jobs) == 1
    assert tuple(jobs[0]) == before_existing
    run = store.q1("SELECT * FROM flow_runs WHERE id = ?", (run_id,))
    assert run["state"] == "running"
    assert run["current_node"] == "yes_target"
    assert [row["consumed_at"] for row in store.q("SELECT * FROM run_buttons")] == [
        50.0,
        50.0,
    ]
    assert len(store.q("SELECT * FROM events WHERE type<>'contact_created'")) == 1
