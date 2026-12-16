-- Run on a copy. The caller verifies integrity and commits the transaction.
BEGIN IMMEDIATE;

ALTER TABLE extract_rules ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'
    CHECK(json_valid(config_json) AND json_type(config_json)='object');
UPDATE extract_rules SET config_json = json_object(
    'title_selector', title_selector, 'author_selector', author_selector,
    'summary_selector', summary_selector, 'keywords_selector', keywords_selector,
    'published_selector', published_selector
);
ALTER TABLE extract_rules DROP COLUMN title_selector;
ALTER TABLE extract_rules DROP COLUMN author_selector;
ALTER TABLE extract_rules DROP COLUMN summary_selector;
ALTER TABLE extract_rules DROP COLUMN keywords_selector;
ALTER TABLE extract_rules DROP COLUMN published_selector;

CREATE TABLE records (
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
    FOREIGN KEY(run_id, url_id) REFERENCES crawl_urls(run_id,id) ON DELETE CASCADE
);

INSERT INTO records (id, run_id, url_id, source_url, kind, record_index, data_json, extracted_at)
SELECT id, run_id, url_id, source_url, 'article', 0,
       json_object('title', title, 'author', author, 'summary', summary, 'keywords', json(keywords_json),
                   'published_at', published_at, 'published_raw', published_raw),
       extracted_at
FROM articles;

INSERT INTO sqlite_sequence(name, seq)
SELECT 'records', seq FROM sqlite_sequence
WHERE name = 'articles' AND NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'records');
UPDATE sqlite_sequence SET seq = MAX(seq, COALESCE(
    (SELECT seq FROM sqlite_sequence WHERE name = 'articles'), 0
)) WHERE name = 'records';

DROP TABLE articles;
CREATE INDEX idx_records_run_order ON records(run_id, id);
PRAGMA user_version = 3;
