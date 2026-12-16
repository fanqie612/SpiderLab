-- SpiderLab V1.3-A schema for a new database.
-- Tested with Python sqlite3; SQLite 3.38+ recommended for JSON functions.
-- Apply to a new file. Use database.migrate for an existing v2 database.
-- Each new connection: PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;
-- WAL is enabled at database initialization, not re-run on every connection.
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

BEGIN;

CREATE TABLE IF NOT EXISTS extract_rules (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    config_json         TEXT NOT NULL DEFAULT '{}'
                        CHECK(json_valid(config_json) AND json_type(config_json)='object')
);

CREATE TABLE IF NOT EXISTS tasks (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
    seed_url            TEXT NOT NULL,
    strategy            TEXT NOT NULL DEFAULT 'BFS' CHECK(strategy IN ('BFS','DFS')),
    max_depth           INTEGER NOT NULL DEFAULT 3 CHECK(max_depth BETWEEN 0 AND 20),
    max_pages           INTEGER NOT NULL DEFAULT 50 CHECK(max_pages BETWEEN 1 AND 10000),
    request_interval_ms INTEGER NOT NULL DEFAULT 2000 CHECK(request_interval_ms BETWEEN 1000 AND 600000),
    timeout_ms          INTEGER NOT NULL DEFAULT 10000 CHECK(timeout_ms BETWEEN 1000 AND 120000),
    max_retries         INTEGER NOT NULL DEFAULT 2 CHECK(max_retries BETWEEN 0 AND 5),
    user_agent          TEXT NOT NULL DEFAULT 'SpiderLabBot/1.0 (+course project)',
    rule_id             INTEGER REFERENCES extract_rules(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS task_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'PENDING'
                       CHECK(status IN ('PENDING','RUNNING','STOPPING','STOPPED',
                                        'COMPLETED','FAILED','INTERRUPTED')),
    finish_reason  TEXT CHECK(finish_reason IN (
                       'QUEUE_EMPTY','MAX_PAGES','USER_STOP','FATAL_ERROR',
                       'STARTUP_INTERRUPTION','CANCELLED_BEFORE_START')),
    config_json    TEXT NOT NULL CHECK(json_valid(config_json) AND json_type(config_json)='object'),
    started_at     TEXT,
    ended_at       TEXT,
    last_error     TEXT,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK(
      (status IN ('PENDING','RUNNING','STOPPING') AND ended_at IS NULL AND finish_reason IS NULL)
      OR
      (status IN ('STOPPED','COMPLETED','FAILED','INTERRUPTED') AND ended_at IS NOT NULL AND finish_reason IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS crawl_urls (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id               INTEGER NOT NULL REFERENCES task_runs(id) ON DELETE CASCADE,
    parent_url_id        INTEGER,
    url                  TEXT NOT NULL,
    normalized_url       TEXT NOT NULL,
    final_url            TEXT,
    normalized_final_url TEXT,
    depth                INTEGER NOT NULL CHECK(depth BETWEEN 0 AND 20),
    discovery_order      INTEGER NOT NULL CHECK(discovery_order >= 0),
    status               TEXT NOT NULL DEFAULT 'QUEUED'
                             CHECK(status IN ('QUEUED','FETCHING','FETCHED','FAILED','SKIPPED')),
    attempt_count        INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
    http_status          INTEGER CHECK(http_status IS NULL OR http_status BETWEEN 100 AND 599),
    content_type         TEXT,
    error_code           TEXT,
    discovered_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    started_at           TEXT,
    processed_at         TEXT,
    UNIQUE(run_id, id),
    UNIQUE(run_id, normalized_url),
    UNIQUE(run_id, discovery_order),
    FOREIGN KEY(run_id, parent_url_id) REFERENCES crawl_urls(run_id, id)
        ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE IF NOT EXISTS records (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           INTEGER NOT NULL REFERENCES task_runs(id) ON DELETE CASCADE,
    url_id           INTEGER NOT NULL,
    source_url       TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK(kind IN ('article', 'custom')),
    record_index     INTEGER NOT NULL CHECK(record_index >= 0),
    data_json        TEXT NOT NULL CHECK(json_valid(data_json) AND json_type(data_json)='object'),
    extracted_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(run_id, url_id, record_index),
    CHECK(kind <> 'article' OR (record_index = 0 AND COALESCE(json_type(data_json, '$.keywords'), 'array') = 'array')),
    FOREIGN KEY(run_id, url_id) REFERENCES crawl_urls(run_id,id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pdf_links (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id             INTEGER NOT NULL REFERENCES task_runs(id) ON DELETE CASCADE,
    source_url_id      INTEGER NOT NULL,
    pdf_url            TEXT NOT NULL,
    normalized_pdf_url TEXT NOT NULL,
    discovered_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(run_id, source_url_id, normalized_pdf_url),
    FOREIGN KEY(run_id, source_url_id) REFERENCES crawl_urls(run_id,id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS run_logs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       INTEGER NOT NULL REFERENCES task_runs(id) ON DELETE CASCADE,
    url_id       INTEGER,
    level        TEXT NOT NULL CHECK(level IN ('DEBUG','INFO','WARNING','ERROR')),
    event_code   TEXT NOT NULL,
    message      TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}'
                     CHECK(json_valid(details_json) AND json_type(details_json)='object'),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    -- Keep URL-linked log records consistent with the same run.
    -- V1.2 does not allow deleting individual URL rows; only whole runs/tasks.
    FOREIGN KEY(run_id, url_id) REFERENCES crawl_urls(run_id,id)
        ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED
);

-- Single active run GLOBALLY: unique index on a constant expression.
CREATE UNIQUE INDEX IF NOT EXISTS uq_global_active_run
    ON task_runs((1)) WHERE status IN ('PENDING','RUNNING','STOPPING');

-- Optional secondary guarantee, also useful for explaining intended policy.
CREATE INDEX IF NOT EXISTS idx_task_runs_task_history
    ON task_runs(task_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_frontier
    ON crawl_urls(run_id, status, discovery_order);
CREATE INDEX IF NOT EXISTS idx_url_by_parent
    ON crawl_urls(run_id, parent_url_id);
CREATE INDEX IF NOT EXISTS idx_url_attempted
    ON crawl_urls(run_id, attempt_count);
CREATE INDEX IF NOT EXISTS idx_records_run_order
    ON records(run_id, id);
CREATE INDEX IF NOT EXISTS idx_pdf_links_run
    ON pdf_links(run_id, source_url_id);
CREATE INDEX IF NOT EXISTS idx_logs_run
    ON run_logs(run_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_logs_url
    ON run_logs(run_id, url_id);

-- Per-run counters are intentionally NOT duplicated in task_runs.
-- Derive from crawl_urls; for example:
-- SELECT COUNT(*) AS discovered,
--   SUM(CASE WHEN attempt_count>0 THEN 1 ELSE 0 END) AS attempted,
--   SUM(CASE WHEN status='FETCHED' THEN 1 ELSE 0 END) AS fetched,
--   SUM(CASE WHEN status='FAILED' THEN 1 ELSE 0 END) AS failed,
--   SUM(CASE WHEN status='SKIPPED' THEN 1 ELSE 0 END) AS skipped
-- FROM crawl_urls WHERE run_id=?;

PRAGMA user_version = 3;
COMMIT;
