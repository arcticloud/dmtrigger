"""Winners of a giveaway: fair, fixed at the moment of the draw, and clean after an erasure."""
from __future__ import annotations

import random
from collections import Counter

import pytest
from test_erasure import everything

from dmtrigger import draws
from dmtrigger.contact_attributes import save_tag, set_tag
from dmtrigger.contacts import create_contact, delete_contact, set_consent
from dmtrigger.draws import DrawError, draw, get_draw, list_draws, preview
from dmtrigger.erasure import erase_account, erase_contact
from dmtrigger.store import Store

NOW = 1_800_000_000.0
PEOPLE = [str(7000001 + i) for i in range(6)]


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "draws.db")
    for key in ("giveaway", "staff"):
        save_tag(store, key, key, create=True)
    for n, igsid in enumerate(PEOPLE):
        create_contact(store, igsid, {"username": f"person{n}"}, now=NOW)
        tag(store, igsid, "giveaway")
    yield store
    store.close()


def tag(store, igsid, key, present=True):
    with store.tx() as c:
        set_tag(c, igsid, key, present=present, now=NOW)


def entries(store, draw_id):
    return [tuple(row) for row in store.q(
        "SELECT contact_id, place FROM draw_entries WHERE draw_id=? ORDER BY id", (draw_id,))]


def ids(made):
    return [winner["id"] for winner in made["winners"]]


def test_nobody_wins_twice_and_the_whole_list_is_kept(db):
    made = draw(db, "giveaway", 6, now=NOW)
    assert sorted(ids(made)) == PEOPLE
    assert [winner["place"] for winner in made["winners"]] == [1, 2, 3, 4, 5, 6]
    assert (made["participants"], made["excluded"], len(made["list_hash"])) == (6, 0, 64)
    one = draw(db, "giveaway", 1, exclude_previous=False, now=NOW)
    assert sorted(row[0] for row in entries(db, one["id"])) == PEOPLE
    assert [row[1] for row in entries(db, one["id"])].count(None) == 5
    assert one["list_hash"] != made["list_hash"]                     # same list, another salt
    assert [item["id"] for item in list_draws(db, limit=10, offset=0)[0]] == [one["id"], made["id"]]


def test_earlier_winners_by_the_option(db):
    first = draw(db, "giveaway", 4, now=NOW)
    second = draw(db, "giveaway", 2, now=NOW)
    assert not set(ids(first)) & set(ids(second))
    assert (second["participants"], second["excluded"]) == (2, 4)
    assert preview(db, "giveaway") == {"participants": 0, "excluded": 6, "web_visitors": 0}
    assert preview(db, "giveaway", exclude_previous=False) == {"participants": 6, "excluded": 0, "web_visitors": 0}
    assert draw(db, "giveaway", 6, exclude_previous=False, now=NOW)["participants"] == 6


def test_visitors_of_a_site_are_counted(db):
    """A browser is one visitor, and one person can open many of them: the owner has to see how many there are."""
    for igsid in PEOPLE[:4]:
        db.q("INSERT INTO web_sessions (visitor, key_hash, created_at, last_at) VALUES (?,?,?,?)", (igsid, igsid, NOW, NOW))
    delete_contact(db, PEOPLE[5], now=NOW)
    tag(db, PEOPLE[3], "staff")                                      # left out, so not counted either
    create_contact(db, "7000099", {"username": "one more"}, now=NOW)
    tag(db, "7000099", "giveaway")
    assert preview(db, "giveaway", exclude_tag="staff") == {"participants": 5, "excluded": 1, "web_visitors": 3}
    made = draw(db, "giveaway", 2, exclude_tag="staff", now=NOW)
    assert (made["participants"], made["web_visitors"]) == (5, 3)
    assert get_draw(db, made["id"], now=NOW)["web_visitors"] == 3


def test_winners_of_another_tag_still_take_part(db):
    tag(db, PEOPLE[0], "staff")
    draw(db, "staff", 1, now=NOW)
    assert preview(db, "giveaway")["participants"] == 6


def test_exclusion_tag_and_deleted_people(db):
    tag(db, PEOPLE[0], "staff")
    delete_contact(db, PEOPLE[1], now=NOW)
    made = draw(db, "giveaway", 4, exclude_tag="staff", now=NOW)
    assert sorted(ids(made)) == PEOPLE[2:]
    assert (made["participants"], made["excluded"]) == (4, 1)


@pytest.mark.parametrize("count", [7, 100])
def test_too_few(db, count):
    with pytest.raises(DrawError) as caught:
        draw(db, "giveaway", count, now=NOW)
    assert caught.value.code == "not_enough_participants"
    assert caught.value.details == [{"path": "/count", "message": "6"}]
    assert list_draws(db, limit=10, offset=0) == ([], 0)


def test_nobody_and_bad_requests(db):
    for kwargs in ({"tag": "staff", "count": 1}, {"tag": "missing", "count": 1}, {"tag": "giveaway", "count": 0},
                   {"tag": "giveaway", "count": 101}, {"tag": "giveaway", "count": True},
                   {"tag": "giveaway", "count": 1, "exclude_tag": "missing"}):
        with pytest.raises(DrawError):
            draw(db, now=NOW, **kwargs)
    assert db.q1("SELECT COUNT(*) FROM draw_entries")[0] == 0


def test_the_same_request_gives_one_draw(db):
    first = draw(db, "giveaway", 2, now=NOW, request_id="one")
    tag(db, PEOPLE[0], "giveaway", present=False)
    assert draw(db, "giveaway", 2, now=NOW + 5, request_id="one")["winners"] == first["winners"]
    assert list_draws(db, limit=10, offset=0)[1] == 1
    with pytest.raises(DrawError) as caught:
        draw(db, "giveaway", 3, now=NOW, request_id="one")
    assert caught.value.code == "conflict"


def test_later_tag_changes_do_not_change_the_list(db):
    made = draw(db, "giveaway", 2, now=NOW)
    before = entries(db, made["id"])
    for igsid in PEOPLE:
        tag(db, igsid, "giveaway", present=False)
    assert entries(db, made["id"]) == before
    again = get_draw(db, made["id"], now=NOW)
    assert (again["participants"], ids(again)) == (6, ids(made))


def test_flags_of_a_winner(db):
    with db.tx() as c:
        set_consent(c, PEOPLE[0], "out", now=NOW)
        c.execute("UPDATE contacts SET last_user_action_at=? WHERE igsid=?", (NOW - 60, PEOPLE[0]))
    winners = {winner["id"]: winner for winner in draw(db, "giveaway", 6, now=NOW)["winners"]}
    assert winners[PEOPLE[0]]["opted_out"] and winners[PEOPLE[0]]["window_open"]
    assert not winners[PEOPLE[1]]["opted_out"] and not winners[PEOPLE[1]]["window_open"]


def test_erasure_of_a_winner_and_of_another_participant(db):
    made = draw(db, "giveaway", 1, now=NOW)
    winner = ids(made)[0]
    losers = [igsid for igsid in PEOPLE if igsid != winner]
    for igsid in (winner, losers[0], losers[1]):                    # several anonymous rows in one draw
        assert erase_contact(db, igsid, now=NOW)
        assert igsid not in everything(db)
    again = get_draw(db, made["id"], now=NOW)
    assert again["participants"] == 6
    assert again["winners"] == [{"place": 1, "id": None, "username": None, "first_name": None,
                                 "opted_out": False, "window_open": False}]
    rows = entries(db, made["id"])
    assert len(rows) == 6 and [row[0] for row in rows].count(None) == 3


def test_a_new_account_starts_without_draws(db):
    draw(db, "giveaway", 1, now=NOW)
    erase_account(db, now=NOW)
    assert db.q1("SELECT COUNT(*) FROM draws")[0] == db.q1("SELECT COUNT(*) FROM draw_entries")[0] == 0


def test_every_participant_can_win(db, monkeypatch):
    monkeypatch.setattr(draws, "_random", random.Random(5))
    wins = Counter(ids(draw(db, "giveaway", 1, exclude_previous=False, now=NOW))[0] for _ in range(300))
    assert sorted(wins) == PEOPLE
    assert min(wins.values()) > 25                                   # 50 each on average


def test_the_real_source_is_the_system_one():
    assert isinstance(draws._random, random.SystemRandom)
