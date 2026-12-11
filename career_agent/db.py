"""SQLite storage. One connection per thread, WAL mode, plain SQL."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from . import config

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
  id              INTEGER PRIMARY KEY,
  filename        TEXT NOT NULL,
  source_path     TEXT,
  stored_path     TEXT,
  sha256          TEXT UNIQUE,
  ext             TEXT,
  kind            TEXT NOT NULL DEFAULT 'unknown',
  language        TEXT,
  doc_date        TEXT,
  title           TEXT,
  summary         TEXT,
  text            TEXT NOT NULL DEFAULT '',
  word_count      INTEGER NOT NULL DEFAULT 0,
  target_company  TEXT,
  target_role     TEXT,
  outcome         TEXT NOT NULL DEFAULT 'unknown',
  use_for_style   INTEGER NOT NULL DEFAULT 1,
  authored        INTEGER NOT NULL DEFAULT 1,
  status          TEXT NOT NULL DEFAULT 'new',
  error           TEXT,
  created_at      TEXT NOT NULL,
  analyzed_at     TEXT
);

CREATE TABLE IF NOT EXISTS facts (
  id            INTEGER PRIMARY KEY,
  category      TEXT NOT NULL,
  title         TEXT NOT NULL,
  organization  TEXT,
  location      TEXT,
  start_date    TEXT,
  end_date      TEXT,
  detail        TEXT,
  evidence      TEXT,
  tags          TEXT,
  document_id   INTEGER REFERENCES documents(id) ON DELETE SET NULL,
  verified      INTEGER NOT NULL DEFAULT 0,
  hidden        INTEGER NOT NULL DEFAULT 0,
  source        TEXT NOT NULL DEFAULT 'extracted',
  created_at    TEXT NOT NULL,
  updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS facts_category ON facts(category);

CREATE TABLE IF NOT EXISTS companies (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
  website      TEXT,
  industry     TEXT,
  location     TEXT,
  description  TEXT,
  notes        TEXT,
  user_rating  INTEGER,
  blocked      INTEGER NOT NULL DEFAULT 0,
  created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
  id                INTEGER PRIMARY KEY,
  name              TEXT NOT NULL,
  kind              TEXT NOT NULL,
  url               TEXT NOT NULL,
  enabled           INTEGER NOT NULL DEFAULT 1,
  interval_minutes  INTEGER NOT NULL DEFAULT 360,
  last_run_at       TEXT,
  last_status       TEXT,
  last_error        TEXT,
  jobs_found        INTEGER NOT NULL DEFAULT 0,
  created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
  id               INTEGER PRIMARY KEY,
  url              TEXT UNIQUE,
  source_id        INTEGER REFERENCES sources(id) ON DELETE SET NULL,
  company_id       INTEGER REFERENCES companies(id) ON DELETE SET NULL,
  title            TEXT,
  company_name     TEXT,
  location         TEXT,
  work_mode        TEXT,
  employment_type  TEXT,
  seniority        TEXT,
  language         TEXT,
  posted_at        TEXT,
  deadline         TEXT,
  apply_url        TEXT,
  apply_method     TEXT,
  contact_name     TEXT,
  contact_email    TEXT,
  contact_phone    TEXT,
  salary           TEXT,
  summary          TEXT,
  description      TEXT,
  details          TEXT,
  fingerprint      TEXT,
  reposted         INTEGER NOT NULL DEFAULT 0,
  status           TEXT NOT NULL DEFAULT 'new',
  parse_status     TEXT NOT NULL DEFAULT 'pending',
  parse_error      TEXT,
  fit_score        INTEGER,
  fit              TEXT,
  scored_at        TEXT,
  notes            TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS jobs_fingerprint ON jobs(fingerprint);

CREATE TABLE IF NOT EXISTS applications (
  id                 INTEGER PRIMARY KEY,
  job_id             INTEGER NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
  status             TEXT NOT NULL DEFAULT 'drafting',
  language           TEXT,
  subject            TEXT,
  letter             TEXT,
  cv                 TEXT,
  claims             TEXT,
  voice              TEXT,
  writer_notes       TEXT,
  instructions       TEXT,
  interview_prep     TEXT,   -- moved to interview_rounds (migration 25)
  followup_draft     TEXT,
  applied_at         TEXT,
  first_response_at  TEXT,
  last_event_at      TEXT,
  closed_at          TEXT,
  auto_drafted       INTEGER NOT NULL DEFAULT 0,
  created_at         TEXT NOT NULL,
  updated_at         TEXT
);

CREATE TABLE IF NOT EXISTS app_versions (
  id              INTEGER PRIMARY KEY,
  application_id  INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  label           TEXT,
  subject         TEXT,
  letter          TEXT,
  cv              TEXT,
  created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
  id              INTEGER PRIMARY KEY,
  application_id  INTEGER REFERENCES applications(id) ON DELETE CASCADE,
  company_id      INTEGER REFERENCES companies(id) ON DELETE CASCADE,
  type            TEXT NOT NULL,
  occurred_at     TEXT NOT NULL,
  summary         TEXT,
  content         TEXT,
  feedback        TEXT,
  created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_app ON events(application_id);

CREATE TABLE IF NOT EXISTS tasks (
  id           INTEGER PRIMARY KEY,
  kind         TEXT NOT NULL,
  payload      TEXT NOT NULL DEFAULT '{}',
  ref          TEXT,
  status       TEXT NOT NULL DEFAULT 'queued',
  progress     TEXT,
  error        TEXT,
  created_at   TEXT NOT NULL,
  started_at   TEXT,
  finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status);

CREATE TABLE IF NOT EXISTS llm_calls (
  id                  INTEGER PRIMARY KEY,
  purpose             TEXT,
  provider            TEXT,
  model               TEXT,
  input_tokens        INTEGER,
  output_tokens       INTEGER,
  cache_read_tokens   INTEGER,
  cache_write_tokens  INTEGER,
  cost_usd            REAL,
  duration_ms         INTEGER,
  ok                  INTEGER,
  error               TEXT,
  created_at          TEXT NOT NULL
);

-- Changes a model suggests for the career database, waiting for you to approve or refuse them (suggestions.py).
-- A new table, so it is made here on every start rather than by a numbered migration.
CREATE TABLE IF NOT EXISTS fact_suggestions (
  id           INTEGER PRIMARY KEY,
  action       TEXT NOT NULL,                    -- new | edit | merge
  status       TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | refused | applied (made before you approved changes)
                                                 -- | repeat (said what another one you decided said; closed with it)
  title        TEXT NOT NULL,                    -- the fact it is about, as you'd recognise it
  category     TEXT,
  fact_id      INTEGER,                          -- edit: the fact; merge: the fact that stays
  other_id     INTEGER,                          -- merge: the fact merged into it and removed
  data         TEXT NOT NULL,                    -- new: the fact; edit and merge: the fields as they would become
  before       TEXT,                             -- edit and merge: the same fields as they were when suggested
  adds         TEXT,                             -- an addition to the details, in words, when that is all it is
  why          TEXT,                             -- where it comes from
  origin       TEXT NOT NULL,                    -- answers | document | tidy | before
  document_id  INTEGER,
  ref          TEXT,                             -- what it came from: app:12, cv-base-check, doc:3, facts
  created_at   TEXT NOT NULL,
  decided_at   TEXT
);
CREATE INDEX IF NOT EXISTS fact_suggestions_status ON fact_suggestions(status);
"""

# Schema changes after the first release, applied in order (tracked with PRAGMA user_version).
MIGRATIONS: list[str] = [
    # 1: retrieval (chunks + embeddings) and watched folders
    """
    ALTER TABLE documents ADD COLUMN source_mtime REAL;
    ALTER TABLE documents ADD COLUMN watch_id INTEGER;
    CREATE INDEX IF NOT EXISTS documents_source ON documents(source_path);

    CREATE TABLE IF NOT EXISTS chunks (
      id           INTEGER PRIMARY KEY,
      document_id  INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
      idx          INTEGER NOT NULL,
      text         TEXT NOT NULL,
      UNIQUE (document_id, idx)
    );

    CREATE TABLE IF NOT EXISTS embeddings (
      kind    TEXT NOT NULL,
      ref_id  INTEGER NOT NULL,
      model   TEXT NOT NULL,
      hash    TEXT NOT NULL,
      vec     BLOB NOT NULL,
      PRIMARY KEY (kind, ref_id)
    );

    CREATE TABLE IF NOT EXISTS watched_folders (
      id                INTEGER PRIMARY KEY,
      kind              TEXT NOT NULL DEFAULT 'local',
      path              TEXT NOT NULL UNIQUE,
      username          TEXT,
      enabled           INTEGER NOT NULL DEFAULT 1,
      interval_minutes  INTEGER NOT NULL DEFAULT 30,
      last_scan_at      TEXT,
      last_status       TEXT,
      last_error        TEXT,
      files_seen        INTEGER NOT NULL DEFAULT 0,
      created_at        TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS remote_files (
      folder_id   INTEGER NOT NULL REFERENCES watched_folders(id) ON DELETE CASCADE,
      href        TEXT NOT NULL,
      etag        TEXT,
      local_path  TEXT NOT NULL,
      PRIMARY KEY (folder_id, href)
    );
    """,
    # 2: your to-do list and reminders
    """
    CREATE TABLE IF NOT EXISTS todos (
      id           INTEGER PRIMARY KEY,
      title        TEXT NOT NULL,
      detail       TEXT,
      href         TEXT,
      check_kind   TEXT,
      show_from    TEXT,
      position     INTEGER NOT NULL DEFAULT 0,
      done_at      TEXT,
      notified_at  TEXT,
      created_at   TEXT NOT NULL
    );
    """,
    # 3: retrying passing errors, and which item each model call was for (so you can see what made what)
    """
    ALTER TABLE tasks ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE tasks ADD COLUMN run_after TEXT;
    ALTER TABLE llm_calls ADD COLUMN ref TEXT;
    CREATE INDEX IF NOT EXISTS llm_calls_ref ON llm_calls(ref);
    """,
    # 4: the CV as data: base CVs (your own CV, transcribed) and the tailored CV of each application
    """
    CREATE TABLE IF NOT EXISTS cv_bases (
      id           INTEGER PRIMARY KEY,
      document_id  INTEGER REFERENCES documents(id) ON DELETE SET NULL,
      title        TEXT,
      language     TEXT,
      data         TEXT NOT NULL,
      model        TEXT,
      created_at   TEXT NOT NULL
    );
    ALTER TABLE applications ADD COLUMN cv_data TEXT;
    ALTER TABLE app_versions ADD COLUMN cv_data TEXT;
    """,
    # 5: what the writer decided and assumed for a draft (its angle, the gap, what it inferred), for the review screen
    """
    ALTER TABLE applications ADD COLUMN review TEXT;
    """,    # 6: job alerts read from a Mail mailbox: how far back the mailbox has been read without a problem
    """
    ALTER TABLE sources ADD COLUMN read_until TEXT;
    """,
    # 7: the same job from several places: which job a repeat belongs to, a job-alert link the app may not open,
    # and jobs you chose to keep (never set aside automatically again)
    """
    ALTER TABLE jobs ADD COLUMN duplicate_of INTEGER REFERENCES jobs(id) ON DELETE SET NULL;
    ALTER TABLE jobs ADD COLUMN link_locked INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE jobs ADD COLUMN keep INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX IF NOT EXISTS jobs_duplicate_of ON jobs(duplicate_of);
    """,
    # 8: the base CV checked against the career database, so a line the database doesn't back is settled once
    # instead of being flagged again in every application's CV
    """
    ALTER TABLE cv_bases ADD COLUMN claims TEXT;
    """,
    # 9: history, so every change can be undone (see history.py)
    """
    CREATE TABLE IF NOT EXISTS change_ops (
      id         INTEGER PRIMARY KEY,
      at         TEXT NOT NULL,
      source     TEXT NOT NULL,
      context    TEXT,
      undoes     INTEGER,
      undone_by  INTEGER
    );
    CREATE INDEX IF NOT EXISTS change_ops_at ON change_ops(at);
    CREATE TABLE IF NOT EXISTS changes (
      id       INTEGER PRIMARY KEY,
      op_id    INTEGER,
      at       TEXT NOT NULL,
      tbl      TEXT NOT NULL,
      row_key  TEXT NOT NULL,
      action   TEXT NOT NULL,
      before   TEXT,
      after    TEXT
    );
    CREATE INDEX IF NOT EXISTS changes_op ON changes(op_id);
    CREATE INDEX IF NOT EXISTS changes_row ON changes(tbl, row_key);
    """,
    # 10: the career database reorganised: a skill's area and how well you know it, and the titles of the facts
    # that were merged into a fact (so reading a document again doesn't bring them back)
    """
    ALTER TABLE facts ADD COLUMN area TEXT;
    ALTER TABLE facts ADD COLUMN depth TEXT;
    ALTER TABLE facts ADD COLUMN absorbed TEXT;
    """,
    # 11: Claude Code models saved by short name ("opus") get the exact version that name ran on until now
    """
    UPDATE settings SET value =
      replace(replace(replace(value,
        '"provider": "claude_code", "model": "opus"', '"provider": "claude_code", "model": "claude-opus-5-5"'),
        '"provider": "claude_code", "model": "sonnet"', '"provider": "claude_code", "model": "claude-sonnet-5-5"'),
        '"provider": "claude_code", "model": "haiku"', '"provider": "claude_code", "model": "claude-haiku-5-5"')
    WHERE key = 'llm';
    """,
    # 12: the OpenAI-compatible server option is gone, and with it its address
    """
    UPDATE settings SET value = json_remove(value, '$.openai_base_url') WHERE key = 'llm' AND json_valid(value);
    """,
    # 13: how big and well known an employer is (small | medium | large | very_large | unknown), who said so
    # ("model" or "you") and the model's few words on why; jobs at big employers rank a little lower
    """
    ALTER TABLE companies ADD COLUMN size TEXT;
    ALTER TABLE companies ADD COLUMN size_by TEXT;
    ALTER TABLE companies ADD COLUMN size_note TEXT;
    """,
    # 14: whether the ad is still up (adcheck.py): when it was last looked at and what was found, when it was found
    # gone, and when you said it's still open after all
    """
    ALTER TABLE jobs ADD COLUMN checked_at TEXT;
    ALTER TABLE jobs ADD COLUMN check_note TEXT;
    ALTER TABLE jobs ADD COLUMN gone_at TEXT;
    ALTER TABLE jobs ADD COLUMN open_said_at TEXT;
    """,
    # 15: the employer's own colour, read from its website (brand.py), so the CV for its job can use it
    """
    ALTER TABLE companies ADD COLUMN brand_color TEXT;
    ALTER TABLE companies ADD COLUMN brand_note TEXT;
    ALTER TABLE companies ADD COLUMN brand_checked_at TEXT;
    """,
    # 16: what was asked for when a draft was replaced (your instructions for a revision or a new draft), so the
    # review screen can show it next to what changed
    """
    ALTER TABLE app_versions ADD COLUMN asked TEXT;
    """,
    # 17: the last revision (compare.py): the draft it made, what it replaced, and whether you kept it, reverted it
    # or changed it a little, for the pop-up that shows what it changed
    """
    ALTER TABLE applications ADD COLUMN revision TEXT;
    """,
    # 18: sites the app can't read (access.py), and whether a page source's page has changed (sources.poll)
    """
    CREATE TABLE IF NOT EXISTS site_access (
      host        TEXT PRIMARY KEY,
      reason      TEXT NOT NULL,
      detail      TEXT,
      sample_url  TEXT,
      found_at    TEXT NOT NULL,
      checked_at  TEXT,
      recheck_at  TEXT
    );
    ALTER TABLE sources ADD COLUMN page_hash TEXT;
    """,
    # 19: open applications (openapps.py): per employer, hidden or drafted, and the model's fit when you asked
    """
    CREATE TABLE IF NOT EXISTS open_targets (
      company_id  INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
      status      TEXT,
      fit         TEXT,
      fit_at      TEXT,
      job_id      INTEGER REFERENCES jobs(id) ON DELETE SET NULL
    );
    """,
    # 20: an employer you added yourself to open applications (openapps.add)
    """
    ALTER TABLE open_targets ADD COLUMN added TEXT;
    """,
    # 21: the interview notes before the last change (writer.interview_prep), so you can go back to them
    """
    ALTER TABLE applications ADD COLUMN prep_before TEXT;
    """,
    # 22: a page source's links the app has accounted for, and the ones new since that weren't read as jobs
    # (sources._accounted_links), so a page that has posted nothing new isn't called quiet (health.source_checks)
    """
    ALTER TABLE sources ADD COLUMN known_links TEXT;
    ALTER TABLE sources ADD COLUMN unread_links TEXT;
    """,
    # 23: attachments (attachments.py): diplomas, certificates and references you send along, kept as uploaded
    """
    CREATE TABLE IF NOT EXISTS attachments (
      id           INTEGER PRIMARY KEY,
      title        TEXT NOT NULL,
      filename     TEXT NOT NULL,
      stored_name  TEXT NOT NULL,
      ext          TEXT NOT NULL,
      sha256       TEXT UNIQUE,
      language     TEXT NOT NULL DEFAULT '',   -- '' every letter | da | en
      position     INTEGER NOT NULL DEFAULT 0,
      created_at   TEXT NOT NULL
    );
    """,
    # 24: each attachment is its own download button, so none is picked by the letter's language any more
    """
    ALTER TABLE attachments DROP COLUMN language;
    """,
    # 25: interview rounds (tracker.rounds): each interview gets its own notes under Interview prep, and what they
    # asked you to prepare for it (a case, a test). The notes so far become each application's first round.
    """
    CREATE TABLE IF NOT EXISTS interview_rounds (
      id              INTEGER PRIMARY KEY,
      application_id  INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
      event_id        INTEGER REFERENCES events(id) ON DELETE SET NULL,  -- the invitation it came from
      name            TEXT NOT NULL,
      at              TEXT,   -- YYYY-MM-DD or YYYY-MM-DD HH:MM, Danish time
      assignment      TEXT,   -- a case, test or presentation they asked you to prepare, in their words
      prep            TEXT,
      prep_before     TEXT,   -- the notes before the last change, so you can go back to them
      made            TEXT,   -- the model that wrote the notes: {"provider", "model", "at"}
      created_at      TEXT NOT NULL,
      updated_at      TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_rounds_app ON interview_rounds(application_id);
    INSERT INTO interview_rounds (application_id, name, prep, prep_before, made, created_at, updated_at)
      SELECT a.id, 'Interview', a.interview_prep, a.prep_before,
             (SELECT json_object('provider', c.provider, 'model', c.model, 'at', c.created_at) FROM llm_calls c
               WHERE c.ref = 'app:' || a.id AND c.purpose = 'interview_prep' AND c.ok = 1 ORDER BY c.id DESC LIMIT 1),
             COALESCE(a.updated_at, a.created_at), a.updated_at
      FROM applications a WHERE a.interview_prep IS NOT NULL AND a.interview_prep != '';
    ALTER TABLE applications DROP COLUMN interview_prep;
    ALTER TABLE applications DROP COLUMN prep_before;
    """,
    # 26: what the review of 2026-12-11 found in the data.
    # - Two indexes: without them every company's numbers and every source's newest job meant reading the whole jobs
    #   table (Companies and Insights took 8 seconds each, the Jobs list 2.5).
    # - Letters saved from the browser kept its CR LF line breaks; they are LF like everything else now.
    # - A website or apply link stored without its https:// ("www.terma.com") gets it; one that is no web address
    #   at all is dropped, since it becomes a link you click (fetch.web_url does the same for new ones).
    """
    CREATE INDEX IF NOT EXISTS jobs_company ON jobs(company_id);
    CREATE INDEX IF NOT EXISTS jobs_source ON jobs(source_id, created_at);
    UPDATE applications SET letter = replace(replace(letter, char(13) || char(10), char(10)), char(13), char(10))
      WHERE instr(letter, char(13)) > 0;
    UPDATE applications SET cv = replace(replace(cv, char(13) || char(10), char(10)), char(13), char(10))
      WHERE instr(cv, char(13)) > 0;
    UPDATE applications SET subject = trim(replace(replace(subject, char(13), ''), char(10), ' '))
      WHERE instr(subject, char(13)) > 0;
    UPDATE companies SET website = 'https://' || website
      WHERE website NOT LIKE 'http://%' AND website NOT LIKE 'https://%' AND website LIKE '%_.__%'
        AND website NOT LIKE '% %' AND website NOT LIKE '%:%' AND website NOT LIKE '%@%';
    UPDATE companies SET website = NULL WHERE website NOT LIKE 'http://%' AND website NOT LIKE 'https://%';
    UPDATE jobs SET apply_url = 'https://' || apply_url
      WHERE apply_url NOT LIKE 'http://%' AND apply_url NOT LIKE 'https://%' AND apply_url LIKE '%_.__%'
        AND apply_url NOT LIKE '% %' AND apply_url NOT LIKE '%:%' AND apply_url NOT LIKE '%@%';
    UPDATE jobs SET apply_url = NULL WHERE apply_url NOT LIKE 'http://%' AND apply_url NOT LIKE 'https://%';
    """,
]


def connect() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == str(config.DB_PATH):
        return conn
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    from . import history  # late import: history uses this module

    history.attach(conn)  # record every change this connection makes, so it can be undone
    _local.conn = conn
    _local.path = str(config.DB_PATH)
    return conn


def init() -> None:
    from . import history

    conn = connect()
    conn.executescript(SCHEMA)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    pending = [(n, script) for n, script in enumerate(MIGRATIONS, start=1) if version < n]
    if pending:
        history.detach(conn)  # SQLite won't drop or rename a column that the recording triggers name
    for n, script in pending:
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {n};\nCOMMIT;")
    history.attach(conn)  # again, now that every table and column exists


def now() -> str:
    """UTC timestamp, ISO 8601 without timezone suffix (SQLite convention)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def days_ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def q(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    return [dict(r) for r in connect().execute(sql, tuple(params)).fetchall()]


def q1(sql: str, params: Iterable[Any] = ()) -> dict | None:
    row = connect().execute(sql, tuple(params)).fetchone()
    return dict(row) if row else None


def scalar(sql: str, params: Iterable[Any] = ()) -> Any:
    row = connect().execute(sql, tuple(params)).fetchone()
    return row[0] if row else None


def ex(sql: str, params: Iterable[Any] = ()) -> int:
    cur = connect().execute(sql, tuple(params))
    return cur.lastrowid


def insert(table: str, data: dict) -> int:
    cols = ", ".join(data)
    marks = ", ".join("?" for _ in data)
    return ex(f"INSERT INTO {table} ({cols}) VALUES ({marks})", data.values())


def update(table: str, row_id: int, data: dict) -> None:
    if not data:
        return
    sets = ", ".join(f"{k} = ?" for k in data)
    ex(f"UPDATE {table} SET {sets} WHERE id = ?", [*data.values(), row_id])


@contextlib.contextmanager
def transaction():
    conn = connect()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def jload(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def jdump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
