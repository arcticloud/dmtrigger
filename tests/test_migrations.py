from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from dmtrigger import migrations
from dmtrigger.migrations import TARGET_VERSION, MigrationError, migrate, read_version
from dmtrigger.store import SCHEMA, VERSION, Store

FIXTURE = Path(__file__).parent / "fixtures" / "schema_v1.sql"

V2_TABLES = {
    "flow_defs", "flow_versions", "flow_runs", "run_buttons",
    "tags", "contact_tags", "custom_fields", "contact_fields", "contact_optins",
    "segments", "threads", "messages", "thread_notes",
    "sequences", "sequence_steps", "sequence_subscriptions",
    "broadcasts", "events", "api_tokens",
}


def v1_sql() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _seed(conn: sqlite3.Connection, *, full_flows: bool = True) -> None:
    """Populate every legacy v1 table, with linked words/flows/jobs."""
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema', '1')")
    conn.execute("INSERT INTO meta (key, value) VALUES ('note', 'keep me')")

    conn.execute("INSERT INTO inbox (id, received_at, digest, body, processed_at, error) VALUES (?, ?, ?, ?, ?, ?)",
                 (1, 1700000000.0, "digest-1", sqlite3.Binary(b'{"object":"instagram"}'), 1700000001.0, "RuntimeError"))
    conn.execute("INSERT INTO inbox (id, received_at, digest, body, processed_at, error) VALUES (?, ?, ?, ?, ?, ?)",
                 (2, 1700000002.0, "digest-2", sqlite3.Binary(b'{"object":"instagram","entry":[]}'), None, None))

    conn.execute("INSERT INTO words (id, key, spec, active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                 (1, "gaid", json.dumps({"key": "gaid", "text": "Привет"}, ensure_ascii=False), 1, 100.0, 100.5))
    conn.execute("INSERT INTO words (id, key, spec, active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                 (2, "prompt", '{"key":"prompt"}', 0, 101.0, 101.5))
    conn.execute("INSERT INTO aliases (alias, word_id) VALUES (?, ?)", ("гайд", 1))
    conn.execute("INSERT INTO aliases (alias, word_id) VALUES (?, ?)", ("prompt", 2))
    conn.execute("INSERT INTO word_media (word_id, media_id) VALUES (?, ?)", (1, "m100"))
    conn.execute("INSERT INTO word_media (word_id, media_id) VALUES (?, ?)", (2, "m200"))
    conn.execute("INSERT INTO media_home (media_id, word_id, checked_at) VALUES (?, ?, ?)", ("m100", 1, 1000.0))
    conn.execute("INSERT INTO media_home (media_id, word_id, checked_at) VALUES (?, ?, ?)", ("m300", None, 1001.0))

    conn.execute("INSERT INTO contacts (igsid, username, last_user_action_at) VALUES (?, ?, ?)",
                 ("1784", "ada", 1700000000.25))
    conn.execute("INSERT INTO contacts (igsid, username, last_user_action_at) VALUES (?, ?, ?)",
                 ("999", None, None))

    flow_cols = ("id, word_id, igsid, username, source, comment_id, media_id, commented_at, greeting_idx,"
                 " nonce, state, checks, created_at, updated_at, pressed_at, delivered_at")
    if full_flows:
        flow_cols += ", prompt_gen, catchup_at"
    conn.execute(
        f"INSERT INTO flows ({flow_cols}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        if full_flows else
        f"INSERT INTO flows ({flow_cols}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (10, 1, "1784", "ada", "comment", "c1", "m100", 1700000001.0, 4,
         "n1", "greeted", 2, 1700000002.0, 1700000003.0, None, None, 1, 1700000100.0)
        if full_flows else
        (10, 1, "1784", "ada", "comment", "c1", "m100", 1700000001.0, 4,
         "n1", "greeted", 2, 1700000002.0, 1700000003.0, None, None),
    )
    conn.execute(
        f"INSERT INTO flows ({flow_cols}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        if full_flows else
        f"INSERT INTO flows ({flow_cols}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (11, 2, "999", None, "dm", None, None, None, 0,
         "n2", "delivered", 0, 1700000004.0, 1700000005.0, 1700000020.0, 1700000019.5, 0, None)
        if full_flows else
        (11, 2, "999", None, "dm", None, None, None, 0,
         "n2", "delivered", 0, 1700000004.0, 1700000005.0, 1700000020.0, 1700000019.5),
    )

    conn.execute("INSERT INTO comment_claims (comment_id, igsid, media_id, flow_id, created_at) VALUES (?, ?, ?, ?, ?)",
                 ("c1", "1784", "m100", 10, 1700000002.0))
    conn.execute("INSERT INTO comment_claims (comment_id, igsid, media_id, flow_id, created_at) VALUES (?, ?, ?, ?, ?)",
                 ("c0", "555", "m100", None, 1700000001.5))

    conn.execute("INSERT INTO jobs (id, flow_id, kind, due_at, deadline_at, status, attempts, dedupe_key,"
                 " priority, params, result, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (7, 10, "greet_dm", 1700000005.0, 1700000100.0, "pending", 0, "greet_dm:10:",
                  1, '{"text":"hi"}', None, 1700000002.5, 1700000002.5))
    conn.execute("INSERT INTO jobs (id, flow_id, kind, due_at, deadline_at, status, attempts, dedupe_key,"
                 " priority, params, result, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (8, 10, "greet_comment", 1700000006.0, 1700000600.0, "sending", 2, "greet_comment:10:",
                  2, "{}", None, 1700000002.6, 1700000002.7))
    conn.execute("INSERT INTO jobs (id, flow_id, kind, due_at, deadline_at, status, attempts, dedupe_key,"
                 " priority, params, result, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (9, 11, "material", 1700000007.0, None, "unconfirmed", 1, "material:11:",
                  0, '{"n":1}', '{"outcome":"unconfirmed"}', 1700000004.0, 1700000006.0))

    conn.execute("INSERT INTO sends (id, job_id, at, kind, ok, http_status, error_code, error_subcode, igsid)"
                 " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (1, 9, 1700000008.0, "material", 1, 200, None, None, "1784"))
    conn.execute("INSERT INTO sends (id, job_id, at, kind, ok, http_status, error_code, error_subcode, igsid)"
                 " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (2, 8, 1700000009.0, "greet_comment", 0, 400, 100, 2534001, "1784"))
    conn.execute("INSERT INTO seen_events (key, at) VALUES (?, ?)", ("mid:abc", 1700000000.0))
    conn.execute("INSERT INTO seen_events (key, at) VALUES (?, ?)", ("comment:c1", 1700000001.0))
    conn.execute("INSERT INTO account_state (key, value) VALUES (?, ?)", ("pause_all_until", "1700000500.0"))
    conn.execute("INSERT INTO account_state (key, value) VALUES (?, ?)", ("refusals", "[]"))


def create_v1_file(path: Path, *, full_flows: bool = True, schema: str | None = "1") -> None:
    conn = connect(path)
    try:
        sql = v1_sql()
        if not full_flows:
            sql = sql.replace("  prompt_gen INTEGER NOT NULL DEFAULT 0,\n", "")
            sql = sql.replace("  catchup_at REAL,\n", "")
        conn.executescript(sql)
        _seed(conn, full_flows=full_flows)
        if schema is not None and schema != "1":
            conn.execute("UPDATE meta SET value=? WHERE key='schema'", (schema,))
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def snapshot(conn: sqlite3.Connection) -> dict[str, tuple[list[str], list[tuple]]]:
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    out = {}
    for table in tables:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        out[table] = (cols, rows)
    return out


def table_names(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def columns(conn: sqlite3.Connection, table: str) -> dict[str, tuple]:
    return {r[1]: r for r in conn.execute(f"PRAGMA table_info({table})")}


def assert_legacy_preserved(conn: sqlite3.Connection, before: dict[str, tuple[list[str], list[tuple]]]) -> None:
    for table, (cols, rows) in before.items():
        if table == "meta":
            continue
        got = conn.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY rowid").fetchall()
        assert got == rows, f"{table} rows/columns changed"
        current = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        assert set(cols) <= set(current)
        if table not in ("contacts", "jobs"):
            assert cols == current, f"{table} columns changed"


def test_fixture_freezes_original_v1_ddl():
    assert SCHEMA.strip() == v1_sql().strip()
    conn = connect(":memory:")
    try:
        conn.executescript(v1_sql())
        names = table_names(conn)
        assert names == {
            "meta", "inbox", "words", "aliases", "word_media", "media_home", "contacts",
            "flows", "comment_claims", "jobs", "sends", "seen_events", "account_state",
        }
        assert "flow_defs" not in names
        assert set(columns(conn, "contacts")) == {"igsid", "username", "last_user_action_at"}
        assert "prompt_gen" in columns(conn, "flows") and "catchup_at" in columns(conn, "flows")
    finally:
        conn.close()


def test_upgrade_from_v1_preserves_every_legacy_row(tmp_path):
    path = tmp_path / "legacy.db"
    create_v1_file(path)
    conn = connect(path)
    try:
        before = snapshot(conn)
        assert set(before) == {
            "meta", "inbox", "words", "aliases", "word_media", "media_home", "contacts",
            "flows", "comment_claims", "jobs", "sends", "seen_events", "account_state",
        }
        assert before["inbox"][1] and before["contacts"][1] and before["sends"][1]
        assert before["words"][1] and before["flows"][1] and before["jobs"][1]
        assert len(before["jobs"][1]) == 3

        assert migrate(conn) is None
        assert not conn.in_transaction
        assert read_version(conn) == TARGET_VERSION
        assert migrations.read_version(conn) == TARGET_VERSION
        assert conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0] == TARGET_VERSION
        assert conn.execute("SELECT value FROM meta WHERE key='note'").fetchone()[0] == "keep me"

        assert_legacy_preserved(conn, before)

        # contacts gained exactly the three nullable TEXT columns
        contacts = columns(conn, "contacts")
        for name, kind in (("first_name", "TEXT"), ("email", "TEXT"), ("deleted_at", "REAL")):
            assert name in contacts
            assert contacts[name][2] == kind and contacts[name][3] == 0 and contacts[name][4] is None
        for igsid, *_ in conn.execute("SELECT igsid, first_name, email, deleted_at FROM contacts"):
            assert conn.execute("SELECT first_name, email, deleted_at FROM contacts WHERE igsid=?",
                                (igsid,)).fetchone() == (None, None, None)

        # all new v2 tables exist, plus the rebuilt jobs table
        names = table_names(conn)
        assert V2_TABLES <= names
        assert "jobs_new" not in names

        # jobs was rebuilt: same IDs/columns plus nullable run_id/contact_id/flow_id,
        # legacy FK and status check preserved
        jobs_cols = columns(conn, "jobs")
        assert list(jobs_cols) == [
            "id", "flow_id", "run_id", "contact_id", "kind", "due_at", "deadline_at", "status",
            "attempts", "dedupe_key", "priority", "params", "result", "created_at", "updated_at",
        ]
        assert jobs_cols["flow_id"][3] == 0
        assert jobs_cols["run_id"][3] == 0
        assert jobs_cols["contact_id"][3] == 0
        assert [r[0] for r in conn.execute("SELECT id FROM jobs ORDER BY id")] == [7, 8, 9]
        assert conn.execute("SELECT COUNT(*) FROM jobs WHERE run_id IS NOT NULL OR contact_id IS NOT NULL").fetchone()[0] == 0

        fks = {r[3]: (r[2], r[4]) for r in conn.execute("PRAGMA foreign_key_list(jobs)")}
        assert fks == {
            "flow_id": ("flows", "id"),
            "run_id": ("flow_runs", "id"),
            "contact_id": ("contacts", "igsid"),
        }

        # indexes recreated on jobs
        indexes = {r[0]: r[1] for r in conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type='index' AND name IN ('jobs_due','jobs_contact')")}
        assert indexes == {"jobs_due": "jobs", "jobs_contact": "jobs"}
        assert [r[2] for r in conn.execute("PRAGMA index_info('jobs_due')")] == ["status", "priority", "due_at"]
        assert [r[2] for r in conn.execute("PRAGMA index_info('jobs_contact')")] == ["contact_id", "status"]

        # foreign key check is clean after rebuild
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # a product job can omit the legacy flow FK; status CHECK and FKs still hold
        conn.execute("INSERT INTO jobs (flow_id, kind, due_at, dedupe_key, params, created_at, updated_at)"
                     " VALUES (NULL, 'run_step', 5.0, 'product:1', '{}', 1.0, 1.0)")
        row = conn.execute("SELECT id, flow_id, run_id, contact_id, status, priority FROM jobs"
                           " WHERE dedupe_key='product:1'").fetchone()
        assert row[1:5] == (None, None, None, "pending") and row[5] == 5
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO jobs (flow_id, kind, due_at, status, dedupe_key, created_at, updated_at)"
                         " VALUES (NULL, 'bad', 1.0, 'bogus', 'product:bad-status', 1.0, 1.0)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO jobs (flow_id, kind, due_at, dedupe_key, created_at, updated_at)"
                         " VALUES (999, 'orphan', 1.0, 'product:bad-fk', 1.0, 1.0)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO jobs (flow_id, contact_id, kind, due_at, dedupe_key, created_at, updated_at)"
                         " VALUES (NULL, 'missing-contact', 'orphan', 1.0, 'product:bad-contact', 1.0, 1.0)")

        # the migration is idempotent
        migrate(conn)
        assert read_version(conn) == TARGET_VERSION
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 4
    finally:
        conn.close()


def test_partial_v1_missing_repair_columns(tmp_path):
    path = tmp_path / "partial.db"
    create_v1_file(path, full_flows=False)
    conn = connect(path)
    try:
        assert "prompt_gen" not in columns(conn, "flows")
        assert "catchup_at" not in columns(conn, "flows")
        before_flow = conn.execute(
            "SELECT id, word_id, igsid, source, state, updated_at FROM flows ORDER BY id").fetchall()
        before_jobs = conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()

        migrate(conn)

        flows = columns(conn, "flows")
        assert flows["prompt_gen"][2:5] == ("INTEGER", 1, "0")
        assert flows["catchup_at"][2:5] == ("REAL", 0, None)
        rows = conn.execute("SELECT id, word_id, igsid, source, state, updated_at, prompt_gen, catchup_at"
                            " FROM flows ORDER BY id").fetchall()
        assert [r[:6] for r in rows] == before_flow
        assert [r[6:] for r in rows] == [(0, None), (0, None)]
        # default applies to new legacy rows too
        conn.execute("INSERT INTO flows (word_id, igsid, source, greeting_idx, nonce, state, created_at, updated_at)"
                     " VALUES (1, '777', 'dm', 0, 'n3', 'new', 1.0, 1.0)")
        assert conn.execute("SELECT prompt_gen, catchup_at FROM flows WHERE igsid='777'").fetchone() == (0, None)

        # jobs still rebuilt and preserved
        assert conn.execute("SELECT id, flow_id, kind, status, dedupe_key, result FROM jobs ORDER BY id").fetchall() == [
            (r[0], r[1], r[2], r[5], r[7], r[10]) for r in before_jobs
        ]
        assert conn.execute("SELECT COUNT(*) FROM jobs WHERE run_id IS NOT NULL").fetchone()[0] == 0
        assert read_version(conn) == TARGET_VERSION
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


@pytest.mark.parametrize("obstacle", [
    "CREATE TABLE api_tokens (bogus TEXT)",
    "CREATE INDEX jobs_contact ON sends (at)",
])
def test_migration_rolls_back_on_error(tmp_path, obstacle):
    path = tmp_path / "rollback.db"
    create_v1_file(path)
    conn = connect(path)
    try:
        conn.execute(obstacle)
        before = snapshot(conn)
        old_jobs_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()[0]
        with pytest.raises(sqlite3.OperationalError):
            migrate(conn)
        assert not conn.in_transaction
        assert read_version(conn) == "1"
        assert conn.execute("SELECT value FROM meta WHERE key='note'").fetchone()[0] == "keep me"
        # early ALTERs and late jobs rebuild were undone
        assert set(columns(conn, "contacts")) == {"igsid", "username", "last_user_action_at"}
        assert set(columns(conn, "jobs")) == {
            "id", "flow_id", "kind", "due_at", "deadline_at", "status", "attempts",
            "dedupe_key", "priority", "params", "result", "created_at", "updated_at",
        }
        assert columns(conn, "jobs")["flow_id"][3] == 1
        assert conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()[0] == old_jobs_sql
        assert not (V2_TABLES - {"api_tokens"}) & table_names(conn) if obstacle.startswith("CREATE TABLE") \
            else not V2_TABLES & table_names(conn)
        assert "jobs_new" not in table_names(conn)
        assert_legacy_preserved(conn, before)
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # the failed attempt did not break the connection: remove the obstacle and retry
        if obstacle.startswith("CREATE TABLE"):
            conn.execute("DROP TABLE api_tokens")
        else:
            conn.execute("DROP INDEX jobs_contact")
        migrate(conn)
        assert read_version(conn) == TARGET_VERSION
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


@pytest.mark.parametrize("bad_version", ["7", "99", "0", "2.0", "abc", ""])
def test_unknown_or_malformed_version_rejected(tmp_path, bad_version):
    path = tmp_path / "unknown.db"
    create_v1_file(path, schema=bad_version)
    conn = connect(path)
    try:
        before_tables = table_names(conn)
        before_contacts = set(columns(conn, "contacts"))
        with pytest.raises(MigrationError, match="unsupported schema version"):
            migrate(conn)
        assert not conn.in_transaction
        assert read_version(conn) == bad_version
        assert table_names(conn) == before_tables
        assert set(columns(conn, "contacts")) == before_contacts
    finally:
        conn.close()


def test_store_rejects_unknown_future_version_without_mutating(tmp_path):
    path = tmp_path / "future.db"
    create_v1_file(path, schema="7")
    with pytest.raises(MigrationError, match="unsupported schema version"):
        Store(path)
    conn = connect(path)
    try:
        assert read_version(conn) == "7"
        assert "flow_defs" not in table_names(conn)
        assert set(columns(conn, "contacts")) == {"igsid", "username", "last_user_action_at"}
        assert columns(conn, "jobs")["flow_id"][3] == 1
    finally:
        conn.close()


def test_store_upgrades_legacy_file_and_reopens(tmp_path):
    path = tmp_path / "account.db"
    create_v1_file(path)
    raw = connect(path)
    try:
        before = snapshot(raw)
    finally:
        raw.close()

    store = Store(path)
    try:
        assert store.q1("SELECT value FROM meta WHERE key='schema'")["value"] == TARGET_VERSION
        assert VERSION == TARGET_VERSION
        store.close()
    finally:
        try:
            store.close()
        except Exception:
            pass

    conn = connect(path)
    try:
        assert read_version(conn) == TARGET_VERSION
        assert_legacy_preserved(conn, before)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    # reopen is a no-op migration and Store.q/q1/tx/close keep working
    store = Store(path)
    try:
        assert store.q1("SELECT value FROM meta WHERE key='schema'")["value"] == TARGET_VERSION
        assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 3
        with store.tx() as c:
            c.execute("INSERT INTO jobs (flow_id, kind, due_at, dedupe_key, params, created_at, updated_at)"
                      " VALUES (NULL, 'send_dm', 9.0, 'product:reopen', '{}', 2.0, 2.0)")
            c.execute("INSERT INTO contacts (igsid, username, first_name, email) VALUES (?, ?, ?, ?)",
                      ("2001", "newuser", "New", "new@example.com"))
        row = store.q1("SELECT id, flow_id, run_id, contact_id, status FROM jobs WHERE dedupe_key='product:reopen'")
        assert row["id"] == 10 and row["flow_id"] is None and row["run_id"] is None
        assert row["contact_id"] is None and row["status"] == "pending"
        assert store.q1("SELECT first_name, email, deleted_at FROM contacts WHERE igsid='2001'")[:] == (
            "New", "new@example.com", None)
        assert store.q1("SELECT username FROM contacts WHERE igsid='1784'")["username"] == "ada"
    finally:
        store.close()

    store = Store(path)
    try:
        assert store.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 4
        assert store.q1("SELECT COUNT(*) AS n FROM contacts")["n"] == 3
        assert store.q1("SELECT value FROM meta WHERE key='note'")["value"] == "keep me"
    finally:
        store.close()


def test_fresh_store_has_current_schema(tmp_path):
    path = tmp_path / "fresh.db"
    store = Store(path)
    try:
        assert store.q1("SELECT value FROM meta WHERE key='schema'")["value"] == TARGET_VERSION
        names = table_names(store._con)
        assert V2_TABLES <= names and "jobs_new" not in names
        assert {"first_name", "email", "deleted_at"} <= set(columns(store._con, "contacts"))
        assert columns(store._con, "jobs")["flow_id"][3] == 0
        with store.tx() as c:
            c.execute("INSERT INTO jobs (flow_id, kind, due_at, dedupe_key, created_at, updated_at)"
                      " VALUES (NULL, 'run_step', 1.0, 'fresh:product', 1.0, 1.0)")
        assert store.q1("SELECT flow_id FROM jobs WHERE dedupe_key='fresh:product'")["flow_id"] is None
    finally:
        store.close()
    # reopening a fresh file must not attempt v1 ALTERs again
    again = Store(path)
    try:
        assert again.q1("SELECT value FROM meta WHERE key='schema'")["value"] == TARGET_VERSION
        assert again.q1("SELECT COUNT(*) AS n FROM jobs")["n"] == 1
    finally:
        again.close()


def create_v2_file(path: Path) -> None:
    create_v1_file(path)
    conn = connect(path)
    try:
        conn.execute("BEGIN")
        migrations._migrate_1_to_2(conn)
        conn.execute("UPDATE meta SET value='2' WHERE key='schema'")
        conn.execute("INSERT INTO contacts (igsid) VALUES ('31')")
        conn.execute("INSERT INTO contacts (igsid, last_user_action_at) VALUES ('32', 500.0)")
        conn.execute("INSERT INTO threads (contact_id, created_at, updated_at) VALUES ('32', 400.0, 900.0)")
        conn.execute("INSERT INTO events (at, type, contact_id) VALUES (300.0, 'message_received', '32')")
        conn.execute("COMMIT")
    finally:
        conn.close()


def test_v2_to_v3_backfills_arrivals_and_keeps_rows(tmp_path):
    path = tmp_path / "v2.db"
    create_v2_file(path)
    raw = connect(path)
    before = snapshot(raw)
    raw.close()

    store = Store(path)
    try:
        assert read_version(store._con) == TARGET_VERSION
        after = snapshot(store._con)
        for table, content in before.items():
            if table != "meta":
                columns_then = len(content[0])            # later steps only append columns
                assert after[table][0][:columns_then] == content[0], table
                assert [tuple(row)[:columns_then] for row in after[table][1]] == content[1], table
        arrivals = {row["contact_id"]: row["at"] for row in store.q("SELECT contact_id, at FROM contact_arrivals")}
        # the earliest stored trace wins; a contact without any trace has no known time
        assert arrivals == {"1784": 1700000000.25, "999": 1700000004.0, "31": None, "32": 300.0}
        indexes = {row["name"] for row in store.q("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"contact_arrivals_at", "events_flow_at", "jobs_run", "run_buttons_run", "threads_updated"} <= indexes
        assert store.q("PRAGMA foreign_key_check") == []
    finally:
        store.close()


def test_failed_v3_step_leaves_a_v2_file_untouched(tmp_path):
    path = tmp_path / "v2.db"
    create_v2_file(path)
    conn = connect(path)
    try:
        conn.execute("CREATE INDEX threads_updated ON threads(id)")
        before = snapshot(conn)
        with pytest.raises(sqlite3.OperationalError):
            migrate(conn)
        assert read_version(conn) == "2"
        assert snapshot(conn) == before
    finally:
        conn.close()


def create_v3_file(path: Path) -> None:
    create_v2_file(path)
    conn = connect(path)
    try:
        conn.execute("BEGIN")
        migrations._migrate_2_to_3(conn)
        conn.execute("UPDATE meta SET value='3' WHERE key='schema'")
        conn.execute("UPDATE contacts SET username='Masha', first_name='\u041c\u0410\u0428\u0410' WHERE igsid='32'")
        conn.execute("INSERT INTO flow_defs (id, name, draft, created_at, updated_at) VALUES ('f', 'F', '{}', 1, 1)")
        conn.execute("INSERT INTO flow_versions (flow_id, version, spec, created_at) VALUES ('f', 1, '{}', 1)")
        conn.execute("INSERT INTO flow_runs (id, flow_id, flow_version, contact_id, source_event_id, source, state, "
                     "seed, created_at, updated_at) VALUES (70, 'f', 1, '32', 'dm:taken', 'dm', 'done', 1, 1, 1)")
        conn.execute("INSERT INTO flows (id, word_id, igsid, source, greeting_idx, nonce, state, created_at, updated_at) "
                     "VALUES (80, 1, '32', 'dm', 0, 'n', 'delivered', 1000.02, 1000.02)")
        for external_id, at in (("dm:taken", 900.0), ("dm:word", 1000.0), ("dm:question", 1100.0)):
            conn.execute("INSERT INTO messages (thread_id, direction, author_type, text, external_id, status, created_at) "
                         "VALUES (1, 'in', 'contact', 'x', ?, 'received', ?)", (external_id, at))
        conn.execute("COMMIT")
    finally:
        conn.close()


def test_v3_to_v4_fills_search_keys_and_marks_messages_automation_took(tmp_path):
    path = tmp_path / "v3.db"
    create_v3_file(path)
    store = Store(path)
    try:
        assert read_version(store._con) == TARGET_VERSION
        keys = {r["igsid"]: (r["search"], r["sort_name"]) for r in store.q("SELECT igsid, search, sort_name FROM contacts")}
        assert keys == {"1784": ("1784\nada\n\n", "ada"), "999": ("999\n\n\n", None), "31": ("31\n\n\n", None),
                        "32": ("32\nmasha\n\u043c\u0430\u0448\u0430\n", "\u043c\u0430\u0448\u0430")}
        payloads = {r["external_id"]: json.loads(r["payload"]) for r in store.q("SELECT external_id, payload FROM messages")}
        assert payloads == {"dm:taken": {"run_id": 70}, "dm:word": {"flow_id": 80}, "dm:question": {}}
        with store.tx() as c:
            c.execute("UPDATE contacts SET first_name=NULL, email='A@B.C' WHERE igsid='32'")
        assert store.q1("SELECT search, sort_name FROM contacts WHERE igsid='32'")[:] == ("32\nmasha\n\na@b.c", "masha")
        assert store.q("PRAGMA foreign_key_check") == []
    finally:
        store.close()


def test_v5_to_v6_keeps_the_payments_and_knows_refunds(tmp_path):
    path = tmp_path / "v5.db"
    Store(path).close()
    conn = connect(path)
    conn.execute("DROP TABLE payments")
    migrations._add_missing(conn)                       # the table as version 5 made it
    assert "refunded" not in conn.execute("SELECT sql FROM sqlite_master WHERE name='payments'").fetchone()[0]
    conn.executemany("INSERT INTO payments (id, product_id, provider, contact_id, status, amount, payment_id, "
                     "payment_hash, created_at) VALUES (?, 'course', 'stripe', '32', ?, '19.90', ?, ?, 1)",
                     [("b", "paid", "cs_1", "h1"), ("a", "waiting", None, None)])
    before = [tuple(row) for row in conn.execute("SELECT rowid, * FROM payments ORDER BY rowid")]
    conn.execute("UPDATE meta SET value='5' WHERE key='schema'")
    conn.commit()
    conn.close()
    store = Store(path)
    try:
        assert read_version(store._con) == TARGET_VERSION
        assert [tuple(row) for row in store.q("SELECT rowid, * FROM payments ORDER BY rowid")] == [
            (*row, None) for row in before]
        store.q("UPDATE payments SET status='refunded', intent_hash='x' WHERE id='b'")
        with pytest.raises(sqlite3.IntegrityError):
            store.q("UPDATE payments SET status='nonsense'")
        indexes = {row["name"] for row in store.q("PRAGMA index_list(payments)")}
        assert {"idx_payments_step", "idx_payments_hash", "idx_payments_contact", "idx_payments_intent"} <= indexes
    finally:
        store.close()


def test_failed_v4_step_leaves_a_v3_file_untouched(tmp_path):
    path = tmp_path / "v3.db"
    create_v3_file(path)
    conn = connect(path)
    try:
        conn.execute("CREATE INDEX subscriptions_contact ON threads(id)")
        before = snapshot(conn)
        with pytest.raises(sqlite3.OperationalError):
            migrate(conn)
        assert read_version(conn) == "3"
        assert snapshot(conn) == before
    finally:
        conn.close()
