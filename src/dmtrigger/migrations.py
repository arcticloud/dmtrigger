"""SQLite schema migrations.

`meta(key='schema')` is the authoritative schema version. Migrations run in a
single transaction and write the new version last, so a failed upgrade leaves
the database exactly as it was. Functions taking a connection do not leave a
transaction open unless that is their whole job (only `migrate` here).
"""
from __future__ import annotations

import sqlite3

TARGET_VERSION = "5"

# v1 -> v2: flows, contacts, inbox and campaigns.
MIGRATION_1_TO_2 = """
ALTER TABLE contacts ADD COLUMN first_name TEXT;
ALTER TABLE contacts ADD COLUMN email TEXT;
ALTER TABLE contacts ADD COLUMN deleted_at REAL;

CREATE TABLE flow_defs (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, draft TEXT NOT NULL,
 active_version INTEGER, created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL,
 FOREIGN KEY (id,active_version) REFERENCES flow_versions(flow_id,version)
);
CREATE TABLE flow_versions (
 flow_id TEXT NOT NULL REFERENCES flow_defs(id), version INTEGER NOT NULL,
 spec TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY (flow_id,version)
);
CREATE TABLE flow_runs (
 id INTEGER PRIMARY KEY, flow_id TEXT NOT NULL, flow_version INTEGER NOT NULL,
 contact_id TEXT NOT NULL REFERENCES contacts(igsid), trigger_id TEXT, source_event_id TEXT NOT NULL,
 source TEXT NOT NULL, current_node TEXT, state TEXT NOT NULL CHECK(state IN
 ('running','waiting','delayed','paused','done','failed','cancelled')),
 data TEXT NOT NULL DEFAULT '{}', seed INTEGER NOT NULL, steps INTEGER NOT NULL DEFAULT 0,
 depth INTEGER NOT NULL DEFAULT 0, next_due_at REAL, error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 FOREIGN KEY(flow_id,flow_version) REFERENCES flow_versions(flow_id,version),
 UNIQUE(flow_id, source_event_id)
);
CREATE INDEX flow_runs_trigger ON flow_runs(contact_id,flow_id,trigger_id,created_at);
CREATE TABLE run_buttons (
 nonce TEXT PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES flow_runs(id), node_id TEXT NOT NULL,
 button_id TEXT NOT NULL, target TEXT NOT NULL, consumed_at REAL
);
CREATE TABLE tags (key TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE contact_tags (
 contact_id TEXT REFERENCES contacts(igsid) NOT NULL, tag_key TEXT REFERENCES tags(key) NOT NULL,
 added_at REAL NOT NULL, PRIMARY KEY(contact_id,tag_key)
);
CREATE TABLE custom_fields (
 key TEXT PRIMARY KEY, name TEXT NOT NULL,
 type TEXT NOT NULL CHECK(type IN ('text','number','bool','date','enum')), options TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE contact_fields (
 contact_id TEXT REFERENCES contacts(igsid) NOT NULL, field_key TEXT REFERENCES custom_fields(key) NOT NULL,
 value TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(contact_id,field_key)
);
CREATE TABLE contact_optins (
 contact_id TEXT PRIMARY KEY REFERENCES contacts(igsid), optin TEXT NOT NULL CHECK(optin IN ('in','out')),
 updated_at REAL NOT NULL
);
CREATE TABLE segments (key TEXT PRIMARY KEY, name TEXT NOT NULL, filters TEXT NOT NULL);
CREATE TABLE threads (
 id INTEGER PRIMARY KEY, contact_id TEXT UNIQUE NOT NULL REFERENCES contacts(igsid),
 status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','closed','snoozed')), assignee TEXT,
 automation_paused_until REAL, automation_paused_forever INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE messages (
 id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL REFERENCES threads(id),
 direction TEXT NOT NULL CHECK(direction IN ('in','out')), author_type TEXT NOT NULL
 CHECK(author_type IN ('contact','automation','agent')), text TEXT NOT NULL, payload TEXT NOT NULL DEFAULT '{}',
 external_id TEXT UNIQUE, job_id INTEGER UNIQUE, status TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX messages_thread ON messages(thread_id,id);
CREATE TABLE thread_notes (
 id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL REFERENCES threads(id), body TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE sequences (key TEXT PRIMARY KEY, name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE sequence_steps (
 sequence_key TEXT NOT NULL REFERENCES sequences(key), position INTEGER NOT NULL,
 delay_s INTEGER NOT NULL, spec TEXT NOT NULL, PRIMARY KEY(sequence_key,position)
);
CREATE TABLE sequence_subscriptions (
 id INTEGER PRIMARY KEY, sequence_key TEXT NOT NULL REFERENCES sequences(key),
 contact_id TEXT NOT NULL REFERENCES contacts(igsid), state TEXT NOT NULL,
 next_step INTEGER NOT NULL, next_due_at REAL, created_at REAL NOT NULL
);
CREATE UNIQUE INDEX unique_active_subscription ON sequence_subscriptions(sequence_key,contact_id) WHERE state='active';
CREATE TABLE broadcasts (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, spec TEXT NOT NULL, status TEXT NOT NULL,
 scheduled_at REAL, started_at REAL, finished_at REAL, created_at REAL NOT NULL
);
CREATE TABLE events (
 id INTEGER PRIMARY KEY, event_key TEXT UNIQUE, at REAL NOT NULL, type TEXT NOT NULL,
 contact_id TEXT, flow_id TEXT, node_id TEXT, button_id TEXT, meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX events_type_at ON events(type,at);
CREATE TABLE api_tokens (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
 scopes TEXT NOT NULL, created_at REAL NOT NULL, last_used_at REAL, revoked_at REAL
);
CREATE TABLE jobs_new (
 id INTEGER PRIMARY KEY, flow_id INTEGER REFERENCES flows(id), run_id INTEGER REFERENCES flow_runs(id),
 contact_id TEXT REFERENCES contacts(igsid), kind TEXT NOT NULL, due_at REAL NOT NULL, deadline_at REAL,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN
 ('pending','sending','done','failed','unconfirmed','cancelled','expired')),
 attempts INTEGER NOT NULL DEFAULT 0, dedupe_key TEXT NOT NULL UNIQUE, priority INTEGER NOT NULL DEFAULT 5,
 params TEXT NOT NULL DEFAULT '{}', result TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
);

INSERT INTO jobs_new (id, flow_id, run_id, contact_id, kind, due_at, deadline_at, status,
 attempts, dedupe_key, priority, params, result, created_at, updated_at)
SELECT id, flow_id, NULL, NULL, kind, due_at, deadline_at, status,
 attempts, dedupe_key, priority, params, result, created_at, updated_at FROM jobs;

DROP TABLE jobs;
ALTER TABLE jobs_new RENAME TO jobs;
CREATE INDEX jobs_due ON jobs(status,priority,due_at);
CREATE INDEX jobs_contact ON jobs(contact_id,status);
"""

# Read API and erasure.
# contact_arrivals: when each contact first appeared; an erased person keeps only the time.
# erased_contacts: SHA-256 of the numeric id, so old events are ignored and a STOP is remembered.
MIGRATION_2_TO_3 = """
CREATE TABLE contact_arrivals (
 id INTEGER PRIMARY KEY, contact_id TEXT UNIQUE, at REAL
);
CREATE INDEX contact_arrivals_at ON contact_arrivals(at);
CREATE TABLE erased_contacts (
 id_hash TEXT PRIMARY KEY, erased_at REAL NOT NULL, opted_out INTEGER NOT NULL
);
CREATE INDEX events_flow_at ON events(flow_id,at);
CREATE INDEX jobs_run ON jobs(run_id);
CREATE INDEX run_buttons_run ON run_buttons(run_id);
CREATE INDEX threads_updated ON threads(updated_at,id);

INSERT INTO contact_arrivals (contact_id, at)
SELECT c.igsid, MIN(s.at) FROM contacts c LEFT JOIN (
 SELECT igsid AS contact_id, created_at AS at FROM flows
 UNION ALL SELECT igsid, created_at FROM comment_claims
 UNION ALL SELECT contact_id, created_at FROM flow_runs
 UNION ALL SELECT contact_id, created_at FROM threads
 UNION ALL SELECT contact_id, at FROM events
 UNION ALL SELECT igsid, last_user_action_at FROM contacts WHERE last_user_action_at > 0
) s ON s.contact_id = c.igsid GROUP BY c.igsid;
"""

# Contact list and inbox.
# contacts.search and contacts.sort_name are derived by triggers with the casefold() function of
# dmtrigger.store: SQLite itself folds ASCII only. A connection without it cannot write names.
# A message that automation took names the run or the code-word flow in its payload, so an inbound
# message with an empty payload still waits for a person (index messages_untaken).
MIGRATION_3_TO_4 = """
ALTER TABLE contacts ADD COLUMN search TEXT;
ALTER TABLE contacts ADD COLUMN sort_name TEXT;
CREATE TRIGGER contacts_search_insert AFTER INSERT ON contacts BEGIN
 UPDATE contacts SET
  search = casefold(igsid || char(10) || COALESCE(username, '') || char(10) ||
   COALESCE(first_name, '') || char(10) || COALESCE(email, '')),
  sort_name = casefold(COALESCE(NULLIF(TRIM(first_name), ''), NULLIF(username, '')))
 WHERE igsid = NEW.igsid;
END;
CREATE TRIGGER contacts_search_update AFTER UPDATE OF username, first_name, email ON contacts BEGIN
 UPDATE contacts SET
  search = casefold(igsid || char(10) || COALESCE(username, '') || char(10) ||
   COALESCE(first_name, '') || char(10) || COALESCE(email, '')),
  sort_name = casefold(COALESCE(NULLIF(TRIM(first_name), ''), NULLIF(username, '')))
 WHERE igsid = NEW.igsid;
END;
UPDATE contacts SET username = username;
CREATE INDEX contacts_activity ON contacts(last_user_action_at,igsid) WHERE deleted_at IS NULL;
CREATE INDEX contacts_name ON contacts(sort_name,igsid) WHERE deleted_at IS NULL;
CREATE INDEX subscriptions_contact ON sequence_subscriptions(contact_id,id);
CREATE INDEX messages_untaken ON messages(thread_id,id) WHERE direction = 'in' AND payload = '{}';
CREATE INDEX messages_agent ON messages(thread_id,id) WHERE author_type = 'agent';

UPDATE messages SET payload = json_set(payload, '$.run_id', (
 SELECT MAX(r.id) FROM flow_runs r JOIN threads t ON t.contact_id = r.contact_id
 WHERE t.id = messages.thread_id AND r.source_event_id = messages.external_id))
WHERE direction = 'in' AND EXISTS (
 SELECT 1 FROM flow_runs r JOIN threads t ON t.contact_id = r.contact_id
 WHERE t.id = messages.thread_id AND r.source_event_id = messages.external_id);
UPDATE messages SET payload = json_set(payload, '$.flow_id', (
 SELECT MIN(f.id) FROM flows f JOIN threads t ON t.contact_id = f.igsid
 WHERE t.id = messages.thread_id AND f.source = 'dm'
  AND f.created_at BETWEEN messages.created_at AND messages.created_at + 1))
WHERE direction = 'in' AND EXISTS (
 SELECT 1 FROM flows f JOIN threads t ON t.contact_id = f.igsid
 WHERE t.id = messages.thread_id AND f.source = 'dm'
  AND f.created_at BETWEEN messages.created_at AND messages.created_at + 1);
"""


# Conversation starters and the menu in the chat (messaging_profile.py).
MIGRATION_4_TO_5 = """
CREATE TABLE IF NOT EXISTS messaging_profile_items (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('starter','menu')), position INTEGER NOT NULL,
 title TEXT NOT NULL, flow_id TEXT, url TEXT,
 CHECK((flow_id IS NULL) <> (url IS NULL)), UNIQUE(kind,position)
);
"""


# Nullable columns that need no data step: checked on every start, independent of the schema version.
ADDED_COLUMNS = (
    ("sequence_subscriptions", "reason", "TEXT"),        # why a failed subscription ended
    ("broadcasts", "deleted_at", "REAL"),                # hidden; the id and its send marks stay taken
    ("sequences", "deleted_at", "REAL"),                 # hidden; ended subscriptions still refer to the key
)


class MigrationError(RuntimeError):
    """Unsupported, unknown or malformed schema version."""


def casefold(value: object) -> str | None:
    """The SQL function casefold() every connection to the database needs."""
    return None if value is None else str(value).casefold()


def read_version(conn: sqlite3.Connection) -> str | None:
    """Return meta.schema, or None when meta table/key is absent."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    if row is None:
        return None
    row = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    return None if row is None else str(row[0])


def _repair_legacy_flows(conn: sqlite3.Connection) -> None:
    """Original v1 repairs: older v1 files may lack prompt_gen/catchup_at."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(flows)")}
    if not cols:
        raise MigrationError("flows table is missing")
    if "prompt_gen" not in cols:
        conn.execute("ALTER TABLE flows ADD COLUMN prompt_gen INTEGER NOT NULL DEFAULT 0")
    if "catchup_at" not in cols:
        conn.execute("ALTER TABLE flows ADD COLUMN catchup_at REAL")


def _migrate_1_to_2(conn: sqlite3.Connection) -> None:
    _repair_legacy_flows(conn)
    for statement in _split_sql(MIGRATION_1_TO_2):
        conn.execute(statement)


def _migrate_2_to_3(conn: sqlite3.Connection) -> None:
    for statement in _split_sql(MIGRATION_2_TO_3):
        conn.execute(statement)


def _add_columns(conn: sqlite3.Connection) -> None:
    for table, column, kind in ADDED_COLUMNS:
        if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def _migrate_3_to_4(conn: sqlite3.Connection) -> None:
    conn.create_function("casefold", 1, casefold, deterministic=True)
    for statement in _split_sql(MIGRATION_3_TO_4):
        conn.execute(statement)


def _migrate_4_to_5(conn: sqlite3.Connection) -> None:
    for statement in _split_sql(MIGRATION_4_TO_5):
        conn.execute(statement)


def _split_sql(script: str) -> list[str]:
    """Split SQL text into complete statements (handles CHECK(...) semicolons safely)."""
    statements: list[str] = []
    current: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        current.append(line)
        if sqlite3.complete_statement("\n".join(current)):
            sql = "\n".join(current).strip()
            statements.append(sql[:-1] if sql.endswith(";") else sql)
            current = []
    if any(part.strip() for part in current):
        raise MigrationError("incomplete migration statement")
    return statements


# version -> (next version, step); add a step here and raise TARGET_VERSION.
STEPS = {
    "1": ("2", _migrate_1_to_2),
    "2": ("3", _migrate_2_to_3),
    "3": ("4", _migrate_3_to_4),
    "4": ("5", _migrate_4_to_5),
}
SUPPORTED_VERSIONS = frozenset((*STEPS, TARGET_VERSION))


def migrate(conn: sqlite3.Connection) -> None:
    """Upgrade the database to the current schema version.

    Takes its own BEGIN IMMEDIATE transaction. Rejects unknown future or
    malformed versions without touching the database. On the target version only a missing
    entry of ADDED_COLUMNS is added.
    """
    if conn.in_transaction:
        raise MigrationError("migrate() must not be called inside a transaction")
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = read_version(conn)
        if version is None:
            version = "1"          # pre-versioned legacy file; meta table must exist
        if version == TARGET_VERSION:
            _add_columns(conn)
            conn.execute("COMMIT")
            return
        if version not in SUPPORTED_VERSIONS:
            raise MigrationError(f"unsupported schema version: {version!r}")
        while version != TARGET_VERSION:
            version, step = STEPS[version]
            step(conn)
        _add_columns(conn)
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('schema', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (TARGET_VERSION,),
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
