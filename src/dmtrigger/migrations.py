"""SQLite schema migrations.

`meta(key='schema')` is the authoritative schema version. Migrations run in a
single transaction and write the new version last, so a failed upgrade leaves
the database exactly as it was. Functions taking a connection do not leave a
transaction open unless that is their whole job (only `migrate` here).
"""
from __future__ import annotations

import sqlite3

TARGET_VERSION = "6"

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

# v5 -> v6: a payment can be given back. SQLite cannot change a CHECK, so the table is written anew; its older indexes
# come from ADDED_TABLES again.
_PAYMENT_COLUMNS = ("id, product_id, provider, contact_id, run_id, flow_id, node_id, button_id, status, amount, "
                    "currency, payment_id, created_at, paid_at, order_id, payment_hash")
MIGRATION_5_TO_6 = f"""
ALTER TABLE payments RENAME TO payments_v5;
CREATE TABLE payments (
 id TEXT PRIMARY KEY, product_id TEXT NOT NULL, provider TEXT NOT NULL, contact_id TEXT,
 run_id INTEGER, flow_id TEXT, node_id TEXT, button_id TEXT,
 status TEXT NOT NULL DEFAULT 'waiting' CHECK(status IN ('waiting','paid','review','again','sorted','refunded')),
 amount TEXT, currency TEXT, payment_id TEXT, created_at REAL NOT NULL, paid_at REAL, order_id TEXT,
 payment_hash TEXT, intent_hash TEXT
);
INSERT INTO payments (rowid, {_PAYMENT_COLUMNS}) SELECT rowid, {_PAYMENT_COLUMNS} FROM payments_v5;
DROP TABLE payments_v5;
CREATE INDEX idx_payments_intent ON payments(intent_hash) WHERE intent_hash IS NOT NULL;
"""


# Nullable columns that need no data step: checked on every start, independent of the schema version.
ADDED_COLUMNS = (
    ("sequence_subscriptions", "reason", "TEXT"),        # why a failed subscription ended
    ("broadcasts", "deleted_at", "REAL"),                # hidden; the id and its send marks stay taken
    ("broadcasts", "reason", "TEXT"),                    # why the program itself cancelled a broadcast
    ("sequences", "deleted_at", "REAL"),                 # hidden; ended subscriptions still refer to the key
    ("flow_runs", "run_group", "TEXT"),                  # random name given at a random split (variants.py)
    ("events", "run_group", "TEXT"),                     # the same name; it stays when the person is forgotten
    ("contacts", "bot_stopped_at", "REAL"),              # the person switched the bot off in the messenger
    ("held_comments", "state", "TEXT"),                  # NULL waits; ended or failed: only a mark, never waits again
    ("held_comments", "attempts", "INTEGER"),            # how often answering it failed
    ("api_tokens", "shared", "INTEGER"),                 # 1: the key also opens the other panels of account.toml
    ("api_tokens", "expires_at", "REAL"),                # NULL: until it is closed
    ("api_tokens", "issuer", "TEXT"),                    # the account a sign-in came from (api_accounts.py)
    ("api_tokens", "issuer_url", "TEXT"),                # the address of its panel
    ("api_tokens", "issuer_key", "INTEGER"),             # the id of the key there; closing that one ends the sign-in
    ("api_tokens", "only_accounts", "TEXT"),             # JSON list of panel addresses the key is limited to; NULL: all
    ("messages", "media", "TEXT"),                       # JSON list: kinds of the files a person sent
    ("bookings", "cancelled_at", "REAL"),                # NULL: not cancelled, or by a version that did not store it
    ("flow_defs", "agent_name", "TEXT"),                 # the key of the AI agent that prepared the draft
    ("flow_defs", "agent_at", "REAL"),                   # NULL: nothing of an agent waits for review
)

# Indexes on those columns.
ADDED_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_events_run_group ON events(flow_id, type, node_id, button_id, run_group)
 WHERE run_group IS NOT NULL;
"""


# New tables that need no data step either.
ADDED_TABLES = """
-- sign-ins from other panels that were used already (api_accounts.py)
CREATE TABLE IF NOT EXISTS used_tickets (nonce TEXT PRIMARY KEY, expires_at REAL NOT NULL);
-- keys of other accounts that were closed there, for as long as a ticket of theirs may still be on its way
CREATE TABLE IF NOT EXISTS closed_elsewhere (
 issuer_url TEXT NOT NULL, issuer_key INTEGER NOT NULL, at REAL NOT NULL, PRIMARY KEY (issuer_url, issuer_key)
);
-- people and button payloads whose own form does not fit the core (channels/refs.py)
CREATE TABLE IF NOT EXISTS channel_contacts (
 contact_id TEXT PRIMARY KEY, stable_id TEXT NOT NULL, address TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_aliases (alias TEXT PRIMARY KEY, contact_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_channel_aliases_contact ON channel_aliases(contact_id);
CREATE TABLE IF NOT EXISTS channel_payloads (token TEXT PRIMARY KEY, payload TEXT NOT NULL, at REAL NOT NULL);
-- comment triggers that wait for the next post (next_media.py)
CREATE TABLE IF NOT EXISTS trigger_media (
 flow_id TEXT NOT NULL, trigger_id TEXT NOT NULL, since REAL NOT NULL, media_id TEXT, bound_at REAL,
 counts_from REAL,              -- comments written before this do not count, by Meta's clock
 PRIMARY KEY (flow_id, trigger_id)
);
-- comments that wait until it is known whether their post is the next one (flow.release_held)
CREATE TABLE IF NOT EXISTS held_comments (
 comment_id TEXT PRIMARY KEY, contact_id TEXT NOT NULL, event TEXT NOT NULL,
 next_at REAL NOT NULL, created_at REAL NOT NULL
);
-- texts an operator picks in the inbox (saved_replies.py)
CREATE TABLE IF NOT EXISTS saved_replies (
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, updated_at REAL NOT NULL
);
-- events sent to the owner's own services (event_hooks.py). Ids are never reused: a request in flight remembers them.
-- generation grows with every new address and every off and on: what was tried before says nothing about the hook now
CREATE TABLE IF NOT EXISTS event_hooks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, events TEXT NOT NULL, fields TEXT NOT NULL,
 secret TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, off_reason TEXT, generation INTEGER NOT NULL DEFAULT 1,
 cursor INTEGER NOT NULL,
 created_at REAL NOT NULL, last_ok_at REAL, last_error TEXT, last_status INTEGER, last_error_at REAL,
 failures INTEGER NOT NULL DEFAULT 0, dropped INTEGER NOT NULL DEFAULT 0,
 trouble INTEGER NOT NULL DEFAULT 0, rest_until REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS event_hook_deliveries (
 id INTEGER PRIMARY KEY AUTOINCREMENT, hook_id INTEGER NOT NULL, event_id INTEGER, public_id TEXT NOT NULL,
 type TEXT NOT NULL, contact_id TEXT, status TEXT NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','delivered','failed')), attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL,
 error TEXT, error_status INTEGER, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS event_hook_deliveries_test ON event_hook_deliveries(next_at)
 WHERE type='test' AND status='pending';
CREATE INDEX IF NOT EXISTS event_hook_deliveries_due ON event_hook_deliveries(hook_id,status,next_at,id);
CREATE INDEX IF NOT EXISTS event_hook_deliveries_contact ON event_hook_deliveries(contact_id);
-- winners of giveaways (draws.py); an erased person leaves an entry without contact_id
CREATE TABLE IF NOT EXISTS draws (
 id INTEGER PRIMARY KEY, tag_key TEXT NOT NULL, title TEXT, created_at REAL NOT NULL, winners_wanted INTEGER NOT NULL,
 participants INTEGER NOT NULL, excluded INTEGER NOT NULL, list_hash TEXT NOT NULL, exclude_tag TEXT,
 exclude_previous INTEGER NOT NULL, request_id TEXT, fingerprint TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_draws_request ON draws(request_id);
CREATE TABLE IF NOT EXISTS draw_entries (
 id INTEGER PRIMARY KEY, draw_id INTEGER NOT NULL, contact_id TEXT, place INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_draw_entries_person ON draw_entries(draw_id, contact_id);
CREATE INDEX IF NOT EXISTS idx_draw_entries_contact ON draw_entries(contact_id);
-- link buttons of flow messages that lead through our own address (links.py); run_group is a random name shared by the
-- links of one run: it still tells people apart in the statistics when contact_id and run_id are forgotten
CREATE TABLE IF NOT EXISTS tracked_links (
 token TEXT PRIMARY KEY, run_id INTEGER, node_id TEXT, button_id TEXT, url TEXT NOT NULL, contact_id TEXT,
 flow_id TEXT, run_group TEXT, run_started_at REAL,
 created_at REAL NOT NULL, first_click_at REAL, clicks INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tracked_links_contact ON tracked_links(contact_id);
CREATE INDEX IF NOT EXISTS idx_tracked_links_run ON tracked_links(run_id);
-- spam under posts (moderation.py); without its text a row only keeps the comment from being found again
CREATE TABLE IF NOT EXISTS hidden_comments (
 id INTEGER PRIMARY KEY, comment_id TEXT NOT NULL UNIQUE, contact_id TEXT, media_id TEXT NOT NULL, text TEXT NOT NULL,
 reason TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN
 ('would_hide','queued','hidden','failed','restored','ignored')),
 job_id INTEGER, created_at REAL NOT NULL, decided_at REAL
);
CREATE INDEX IF NOT EXISTS idx_hidden_comments_contact ON hidden_comments(contact_id);
CREATE INDEX IF NOT EXISTS idx_hidden_comments_job ON hidden_comments(job_id);
-- what is sold inside a conversation and the orders behind the buttons (payments.py). An order is created when the
-- link is sent; amount, currency, payment_id and paid_at come from the signed notification of the payment service.
-- One more payment through the same link is a row of its own: order_id names the order, run_id is empty
CREATE TABLE IF NOT EXISTS payment_products (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, provider TEXT NOT NULL, link TEXT NOT NULL, tag TEXT NOT NULL,
 amount TEXT, currency TEXT, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
 id TEXT PRIMARY KEY, product_id TEXT NOT NULL, provider TEXT NOT NULL, contact_id TEXT,
 run_id INTEGER, flow_id TEXT, node_id TEXT, button_id TEXT,
 status TEXT NOT NULL DEFAULT 'waiting' CHECK(status IN ('waiting','paid','review','again','sorted')),
 amount TEXT, currency TEXT, payment_id TEXT, created_at REAL NOT NULL, paid_at REAL, order_id TEXT,
 payment_hash TEXT              -- of provider and payment_id: tells a repetition after the retention took payment_id
);
CREATE INDEX IF NOT EXISTS idx_payments_step ON payments(run_id, node_id, button_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_hash ON payments(payment_hash);
CREATE INDEX IF NOT EXISTS idx_payments_contact ON payments(contact_id, product_id);
-- the chat on the owner's site (webchat.py): visitor is the contact id, the key itself is only in the browser
CREATE TABLE IF NOT EXISTS web_sessions (
 visitor TEXT PRIMARY KEY, key_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL,
 last_at REAL                   -- the last message of the visitor; NULL: opened the chat and wrote nothing
);
CREATE INDEX IF NOT EXISTS idx_web_sessions_created ON web_sessions(created_at);
-- browsers remember the last id they have seen, so an id is never given twice
CREATE TABLE IF NOT EXISTS web_messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, visitor TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
 client_id TEXT, created_at REAL NOT NULL, UNIQUE (visitor, client_id)
);
CREATE INDEX IF NOT EXISTS idx_web_messages_visitor ON web_messages(visitor, id);
-- the owner's texts AI answers are taken from (knowledge.py)
CREATE TABLE IF NOT EXISTS knowledge (
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, updated_at REAL NOT NULL
);
-- booking a time (booking.py); an erased person leaves the time taken, `block` is a time the owner has closed
CREATE TABLE IF NOT EXISTS booking_services (
 id TEXT PRIMARY KEY, spec TEXT NOT NULL, created_at REAL NOT NULL, deleted_at REAL
);
CREATE TABLE IF NOT EXISTS bookings (
 id INTEGER PRIMARY KEY, service_id TEXT NOT NULL REFERENCES booking_services(id), contact_id TEXT,
 block INTEGER NOT NULL DEFAULT 0, starts_at INTEGER NOT NULL, ends_at INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('pending','confirmed','cancelled','done')),
 run_id INTEGER, created_at REAL NOT NULL, note TEXT
);
CREATE INDEX IF NOT EXISTS idx_bookings_service ON bookings(service_id, ends_at);
CREATE INDEX IF NOT EXISTS idx_bookings_contact ON bookings(contact_id);
-- drafts of code words (words.py); base is the revision of the published word the draft started from, NULL for a new one
CREATE TABLE IF NOT EXISTS word_drafts (
 key TEXT PRIMARY KEY, spec TEXT NOT NULL, base TEXT, agent_name TEXT, agent_at REAL, updated_at REAL NOT NULL
);
-- who changed what (audit.py); no contacts and no texts, rows go with the retention
CREATE TABLE IF NOT EXISTS audit (
 id INTEGER PRIMARY KEY, at REAL, first_at REAL, times INTEGER, key_id INTEGER, name TEXT, role TEXT, issuer TEXT,
 action TEXT, object TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit(at);
"""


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


def _add_missing(conn: sqlite3.Connection) -> None:
    for statement in _split_sql(ADDED_TABLES):
        conn.execute(statement)
    for table, column, kind in ADDED_COLUMNS:
        if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    for statement in _split_sql(ADDED_INDEXES):
        conn.execute(statement)


def _migrate_3_to_4(conn: sqlite3.Connection) -> None:
    conn.create_function("casefold", 1, casefold, deterministic=True)
    for statement in _split_sql(MIGRATION_3_TO_4):
        conn.execute(statement)


def _migrate_4_to_5(conn: sqlite3.Connection) -> None:
    for statement in _split_sql(MIGRATION_4_TO_5):
        conn.execute(statement)


def _migrate_5_to_6(conn: sqlite3.Connection) -> None:
    _add_missing(conn)                                      # payments came without a version of its own
    for statement in _split_sql(MIGRATION_5_TO_6):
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
    "5": ("6", _migrate_5_to_6),
}
SUPPORTED_VERSIONS = frozenset((*STEPS, TARGET_VERSION))


def migrate(conn: sqlite3.Connection) -> None:
    """Upgrade the database to the current schema version.

    Takes its own BEGIN IMMEDIATE transaction. Rejects unknown future or
    malformed versions without touching the database. On the target version only a missing
    table or column of ADDED_TABLES and ADDED_COLUMNS is added.
    """
    if conn.in_transaction:
        raise MigrationError("migrate() must not be called inside a transaction")
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = read_version(conn)
        if version is None:
            version = "1"          # pre-versioned legacy file; meta table must exist
        if version == TARGET_VERSION:
            _add_missing(conn)
            conn.execute("COMMIT")
            return
        if version not in SUPPORTED_VERSIONS:
            raise MigrationError(f"unsupported schema version: {version!r}")
        while version != TARGET_VERSION:
            version, step = STEPS[version]
            step(conn)
        _add_missing(conn)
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
