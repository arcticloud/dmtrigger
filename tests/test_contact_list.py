"""The contact list: total, sorting and combined filters, with a bounded amount of work."""
from __future__ import annotations

import pytest

from dmtrigger.contact_attributes import save_field, save_tag, set_field, set_tag
from dmtrigger.contacts import create_contact, delete_contact, ensure_contact, update_contact
from dmtrigger.segments import _build_sql_filters, _page_sql, contacts_page, validate_filters
from dmtrigger.store import Store

PEOPLE = (                                          # id, username, first name, last activity
    ("5", "zed", "\u0430\u043d\u043d\u0430", 300.0), ("4", "Bella", None, None), ("3", None, "\u0411\u043e\u0440\u0438\u0441", 100.0),
    ("2", None, None, 200.0), ("1", "x", "alice", None),
)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "contacts.db")
    for number, (igsid, username, first_name, active) in enumerate(PEOPLE):
        create_contact(s, igsid, {"username": username, "first_name": first_name}, now=1000.0 + number)
        with s.tx() as c:
            ensure_contact(c, igsid, action_at=active)
    yield s
    s.close()


def ids(store, **query):
    return [c["id"] for c in contacts_page(store, **query)[0]]


def test_every_sort_in_both_directions(store):
    assert ids(store) == ["1", "2", "3", "4", "5"]
    assert ids(store, sort="last_activity") == ["5", "2", "3", "4", "1"]          # never active: last
    assert ids(store, sort="last_activity", order="asc") == ["3", "2", "5", "1", "4"]
    # alice, Bella, anna, Boris (Cyrillic, any case), then the one without a name
    assert ids(store, sort="name") == ["1", "4", "5", "3", "2"]
    assert ids(store, sort="name", order="desc") == ["3", "5", "4", "1", "2"]
    assert ids(store, sort="created") == ["1", "2", "3", "4", "5"]
    assert ids(store, sort="created", order="asc") == ["5", "4", "3", "2", "1"]


def test_sort_and_search_follow_a_changed_profile(store):
    update_contact(store, "1", {"first_name": None, "username": "Zoe"}, now=1.0)
    assert ids(store, sort="name")[:2] == ["4", "1"]
    assert ids(store, filters={"q": "ZOE"}) == ["1"] and ids(store, filters={"q": "alice"}) == []
    delete_contact(store, "1", now=2.0)
    assert ids(store, filters={"q": "zoe"}) == [] and "1" not in ids(store, sort="name")
    assert store.q1("SELECT search FROM contacts WHERE igsid='1'")["search"].strip() == "1"


def test_total_counts_all_pages_and_filters_combine(store):
    for tag in ("vip", "buyer"):
        save_tag(store, tag, tag, create=True)
    save_field(store, "city", "City", "text", create=True)
    with store.tx() as c:
        for igsid in ("1", "2", "3"):
            set_tag(c, igsid, "vip", present=True, now=1.0)
            set_field(c, igsid, "city", "Rome" if igsid != "3" else "Oslo", now=1.0)
        for igsid in ("2", "3", "4"):
            set_tag(c, igsid, "buyer", present=True, now=1.0)
    page, total = contacts_page(store, limit=2, offset=1)
    assert ([c["id"] for c in page], total) == (["2", "3"], 5)
    assert contacts_page(store, offset=5) == ([], 5)
    for sort in (None, "last_activity", "name", "created"):
        page, total = contacts_page(store, filters={"tags": ["vip", "buyer"]}, sort=sort, limit=1)
        assert len(page) == 1 and total == 2
        page, total = contacts_page(store, filters={"tags": ["vip", "buyer"], "fields": {"city": "Rome"}}, sort=sort)
        assert ([c["id"] for c in page], total) == (["2"], 1)
        assert page[0]["tags"] == ["buyer", "vip"] and page[0]["fields"] == {"city": "Rome"}


def test_a_page_needs_no_sorting_and_a_fixed_number_of_statements(store):
    clauses, params = _build_sql_filters([validate_filters({"q": "a", "tags": ["vip"]})])
    for sort, index in ((None, "sqlite_autoindex_contacts_1"), ("last_activity", "contacts_activity"),
                        ("name", "contacts_name"), ("created", "contact_arrivals_at")):
        for descending in (False, True):
            plan = " | ".join(r["detail"] for r in store.q(
                "EXPLAIN QUERY PLAN " + _page_sql(clauses, sort, descending, few=False), (*params, 50, 0)))
            assert index in plan and "TEMP B-TREE" not in plan, (sort, plan)
    counts = []
    for limit in (1, 5):
        statements = []
        store._con.set_trace_callback(statements.append)
        contacts_page(store, limit=limit)
        store._con.set_trace_callback(None)
        counts.append(len(statements))
    assert counts[0] == counts[1] <= 8, counts
