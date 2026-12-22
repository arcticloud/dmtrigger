CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- raw signed webhook bodies, processed asynchronously
CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY,
  received_at REAL NOT NULL,
  digest TEXT NOT NULL UNIQUE,
  body BLOB NOT NULL,
  processed_at REAL,
  error TEXT
);

CREATE TABLE IF NOT EXISTS words (
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,
  spec TEXT NOT NULL,            -- validated JSON (texts, buttons, links)
  active INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS aliases (
  alias TEXT PRIMARY KEY,        -- normalized, unique across the account
  word_id INTEGER NOT NULL REFERENCES words(id)
);
CREATE TABLE IF NOT EXISTS word_media (
  word_id INTEGER NOT NULL REFERENCES words(id),
  media_id TEXT NOT NULL,
  PRIMARY KEY (word_id, media_id)
);

-- which word a reel advertises in its caption: the generous find_home rule applies only under it
CREATE TABLE IF NOT EXISTS media_home (
  media_id TEXT PRIMARY KEY,
  word_id INTEGER,                -- NULL: looked at the caption, no code word there
  checked_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
  igsid TEXT PRIMARY KEY,
  username TEXT,
  last_user_action_at REAL      -- opens the 24 h messaging window
);

CREATE TABLE IF NOT EXISTS flows (
  id INTEGER PRIMARY KEY,
  word_id INTEGER NOT NULL REFERENCES words(id),
  igsid TEXT NOT NULL,
  username TEXT,
  source TEXT NOT NULL CHECK (source IN ('comment', 'dm')),
  comment_id TEXT UNIQUE,
  media_id TEXT,
  commented_at REAL,
  greeting_idx INTEGER NOT NULL,
  nonce TEXT NOT NULL,
  state TEXT NOT NULL,
  checks INTEGER NOT NULL DEFAULT 0,
  prompt_gen INTEGER NOT NULL DEFAULT 0,
  catchup_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  pressed_at REAL,
  delivered_at REAL
);
CREATE INDEX IF NOT EXISTS flows_person ON flows (igsid, word_id, created_at);

-- one private reply per comment and per person under one post
CREATE TABLE IF NOT EXISTS comment_claims (
  comment_id TEXT PRIMARY KEY,
  igsid TEXT NOT NULL,
  media_id TEXT NOT NULL,
  flow_id INTEGER,
  created_at REAL NOT NULL,
  UNIQUE (igsid, media_id)
);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  flow_id INTEGER NOT NULL REFERENCES flows(id),
  kind TEXT NOT NULL,
  due_at REAL NOT NULL,
  deadline_at REAL,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'sending', 'done', 'failed', 'unconfirmed', 'cancelled', 'expired')),
  attempts INTEGER NOT NULL DEFAULT 0,
  dedupe_key TEXT NOT NULL UNIQUE,
  priority INTEGER NOT NULL DEFAULT 5,
  params TEXT NOT NULL DEFAULT '{}',
  result TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs (status, priority, due_at);

CREATE TABLE IF NOT EXISTS sends (
  id INTEGER PRIMARY KEY,
  job_id INTEGER,
  at REAL NOT NULL,
  kind TEXT NOT NULL,
  ok INTEGER NOT NULL,
  http_status INTEGER,
  error_code INTEGER,
  error_subcode INTEGER,
  igsid TEXT
);
CREATE INDEX IF NOT EXISTS sends_at ON sends (kind, at);

CREATE TABLE IF NOT EXISTS seen_events (key TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS account_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
