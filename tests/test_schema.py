"""Database-design tests for SpiderLab V1.2, NOT crawler / GUI acceptance tests.

No third-party package needed: python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

SCHEMA = Path(__file__).resolve().parents[1] / "schema.sql"


class SchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dbpath = Path(self.tmp.name) / "test.db"
        self.db = sqlite3.connect(self.dbpath)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA.read_text(encoding="utf-8"))
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.row_factory = sqlite3.Row

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def task(self, name: str = "demo", rule_id: int | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO tasks(name, seed_url, rule_id) VALUES (?,?,?)",
            (name, "https://example.org", rule_id),
        )
        return int(cur.lastrowid)

    def make_run(self, task_id: int, status: str = "PENDING") -> int:
        terminal = status in {"STOPPED", "COMPLETED", "FAILED", "INTERRUPTED"}
        reason = "QUEUE_EMPTY" if status == "COMPLETED" else "FATAL_ERROR" if terminal else None
        cur = self.db.execute(
            "INSERT INTO task_runs(task_id, config_json,status,ended_at,finish_reason) "
            "VALUES (?,?,?,?,?)",
            (task_id, json.dumps({"strategy": "BFS"}), status,
             "2026-11-22T00:00:00.000Z" if terminal else None, reason),
        )
        return int(cur.lastrowid)

    def url(
        self, run_id: int, normalized: str, order: int = 0,
        status: str = "QUEUED", parent_id: int | None = None,
        final_url: str | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO crawl_urls(run_id,parent_url_id,url,normalized_url,depth,discovery_order,status,normalized_final_url) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (run_id,parent_id,normalized,normalized,0 if parent_id is None else 1,order,status,final_url),
        )
        return int(cur.lastrowid)

    def assert_invalid(self, statement: str, params: tuple) -> None:
        # Top-level savepoint: deferred FKs are checked when it is released.
        self.db.commit()
        self.db.execute("SAVEPOINT invalid_case")
        try:
            self.db.execute(statement, params)
            self.db.execute("RELEASE SAVEPOINT invalid_case")
        except sqlite3.IntegrityError:
            self.db.execute("ROLLBACK TO SAVEPOINT invalid_case")
            self.db.execute("RELEASE SAVEPOINT invalid_case")
        else:
            self.fail("Database incorrectly allowed inconsistent data")

    def test_01_schema_version_and_seven_tables(self) -> None:
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 3)
        expected = {"extract_rules", "tasks", "task_runs", "crawl_urls", "records", "pdf_links", "run_logs"}
        actual = {r[0] for r in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        self.assertEqual(actual, expected)
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_02_globally_single_active_run_across_different_tasks(self) -> None:
        t1, t2 = self.task("t1"), self.task("t2")
        r1 = self.make_run(t1)
        self.assert_invalid(
            "INSERT INTO task_runs(task_id,status,config_json) VALUES(?,?,?)",
            (t2, "RUNNING", "{}"),
        )
        self.db.execute("UPDATE task_runs SET status='STOPPED', ended_at=?, finish_reason='CANCELLED_BEFORE_START' WHERE id=?",
                        ("2026-11-22T00:00:00.000Z", r1))
        self.assertIsInstance(self.make_run(t2), int)

    def test_03_url_dedup_per_run(self) -> None:
        t = self.task()
        r1 = self.make_run(t, "COMPLETED")
        r2 = self.make_run(t)
        self.url(r1, "https://example.org/article")
        self.assert_invalid(
            "INSERT INTO crawl_urls(run_id,url,normalized_url,depth,discovery_order) VALUES (?,?,?,?,?)",
            (r1, "https://example.org/article#top", "https://example.org/article", 0, 1),
        )
        self.url(r2, "https://example.org/article")

    def test_04_cross_run_article_rejected(self) -> None:
        r1, r2 = self._two_runs()
        u1 = self.url(r1, "https://example.org/a")
        self.assert_invalid(
            "INSERT INTO records(run_id,url_id,source_url,kind,record_index,data_json) VALUES (?,?,?,'article',0,'{}')",
            (r2, u1, "https://example.org/a"),
        )

    def test_05_cross_run_pdf_rejected(self) -> None:
        r1, r2 = self._two_runs()
        u1 = self.url(r1, "https://example.org/a")
        self.assert_invalid(
            "INSERT INTO pdf_links(run_id,source_url_id,pdf_url,normalized_pdf_url) VALUES (?,?,?,?)",
            (r2, u1, "https://example.org/a.pdf", "https://example.org/a.pdf"),
        )

    def test_06_cross_run_log_rejected(self) -> None:
        r1, r2 = self._two_runs()
        u1 = self.url(r1, "https://example.org/a")
        self.assert_invalid(
            "INSERT INTO run_logs(run_id,url_id,level,event_code,message) VALUES (?,?,?,?,?)",
            (r2, u1, "INFO", "CROSS_RUN", "should fail"),
        )

    def test_07_cross_run_parent_rejected(self) -> None:
        r1, r2 = self._two_runs()
        u1 = self.url(r1, "https://example.org/a")
        self.assert_invalid(
            "INSERT INTO crawl_urls(run_id,parent_url_id,url,normalized_url,depth,discovery_order) VALUES (?,?,?,?,?,?)",
            (r2, u1, "https://example.org/b", "https://example.org/b", 1, 0),
        )

    def test_08_matching_run_children_accepted(self) -> None:
        r1, _ = self._two_runs()
        u1 = self.url(r1, "https://example.org/a")
        self.url(r1, "https://example.org/b", 1, parent_id=u1)
        self.db.execute(
            "INSERT INTO records(run_id,url_id,source_url,kind,record_index,data_json) VALUES(?,?,?,'article',0,?)",
            (r1, u1, "https://example.org/a", '{"keywords":["AI"]}'),
        )
        self.db.execute("INSERT INTO pdf_links(run_id,source_url_id,pdf_url,normalized_pdf_url) VALUES(?,?,?,?)",
                        (r1, u1, "https://example.org/a.pdf", "https://example.org/a.pdf"))
        self.db.execute("INSERT INTO run_logs(run_id,url_id,level,event_code,message) VALUES(?,?,?,?,?)",
                        (r1, u1, "INFO", "FETCHED", "ok"))
        self.db.commit()
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_09_redirect_final_url_is_trace_metadata_not_an_extra_dedup_rule(self) -> None:
        t = self.task()
        r = self.make_run(t)
        self.url(r, "https://example.org/redirectA", status="FETCHED", final_url="https://example.org/article")
        self.url(r, "https://example.org/redirectB", order=1,
                 status="FETCHED", final_url="https://example.org/article")
        self.db.commit()
        rows = self.db.execute(
            "SELECT normalized_url FROM crawl_urls WHERE run_id=? ORDER BY discovery_order", (r,)
        ).fetchall()
        self.assertEqual(len(rows), 2)

    def test_10_final_state_requires_reason_and_time(self) -> None:
        t = self.task()
        r = self.make_run(t)
        self.assert_invalid("UPDATE task_runs SET status='COMPLETED' WHERE id=?", (r,))
        self.assert_invalid(
            "UPDATE task_runs SET status='COMPLETED', finish_reason='QUEUE_EMPTY' WHERE id=?", (r,),
        )
        self.assert_invalid(
            "UPDATE task_runs SET status='COMPLETED', ended_at=? WHERE id=?",
            ("2026-11-22T00:00:00.000Z", r),
        )
        self.db.execute(
            "UPDATE task_runs SET status='COMPLETED', finish_reason='QUEUE_EMPTY', ended_at=? WHERE id=?",
            ("2026-11-22T00:00:00.000Z", r),
        )
        self.assertEqual(self.db.execute("SELECT status FROM task_runs WHERE id=?", (r,)).fetchone()[0], "COMPLETED")

    def test_11_invalid_json_rejected(self) -> None:
        t = self.task()
        self.assert_invalid("INSERT INTO task_runs(task_id,config_json) VALUES(?,?)", (t, "[1,2]"))
        r = self.make_run(t)
        u = self.url(r, "https://example.org")
        self.assert_invalid("INSERT INTO extract_rules(name,config_json) VALUES(?,?)", ("sample", "[]"))
        for invalid in ('[]', '{"keywords":{}}'):
            self.assert_invalid(
                "INSERT INTO records(run_id,url_id,source_url,kind,record_index,data_json) VALUES(?,?,?,'article',0,?)",
                (r, u, "https://example.org", invalid),
            )

    def test_12_rule_delete_sets_null_and_snapshot_remains(self) -> None:
        rule = self.db.execute("INSERT INTO extract_rules(name,config_json) VALUES(?,?)",
                               ("sample", '{"title_selector":"h1"}')).lastrowid
        t = self.task(rule_id=rule)
        r = self.make_run(t)
        original = self.db.execute("SELECT config_json FROM task_runs WHERE id=?", (r,)).fetchone()[0]
        self.db.execute("DELETE FROM extract_rules WHERE id=?", (rule,))
        self.assertIsNone(self.db.execute("SELECT rule_id FROM tasks WHERE id=?", (t,)).fetchone()[0])
        self.assertEqual(self.db.execute("SELECT config_json FROM task_runs WHERE id=?", (r,)).fetchone()[0], original)

    def test_13_delete_task_cascades_all_descendants(self) -> None:
        t = self.task()
        r = self.make_run(t)
        parent = self.url(r, "https://example.org/a")
        self.url(r, "https://example.org/b", order=1, parent_id=parent)
        self.db.execute(
            "INSERT INTO records(run_id,url_id,source_url,kind,record_index,data_json) VALUES(?,?,?,'article',0,'{}')",
            (r, parent, "https://example.org/a"),
        )
        self.db.execute("INSERT INTO pdf_links(run_id,source_url_id,pdf_url,normalized_pdf_url) VALUES(?,?,?,?)",
                        (r, parent, "https://example.org/a.pdf", "https://example.org/a.pdf"))
        self.db.execute("INSERT INTO run_logs(run_id,url_id,level,event_code,message) VALUES(?,?,?,?,?)",
                        (r, parent, "INFO", "FETCH", "done"))
        self.db.execute("DELETE FROM tasks WHERE id=?", (t,))
        self.db.commit()
        for tab in ("task_runs", "crawl_urls", "records", "pdf_links", "run_logs"):
            self.assertEqual(self.db.execute(f"SELECT COUNT(*) FROM {tab}").fetchone()[0], 0, tab)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_14_derived_stats_no_stale_cached_counters(self) -> None:
        t = self.task()
        r = self.make_run(t)
        self.url(r, "https://example.org/a", 0, "FETCHED")
        self.url(r, "https://example.org/b", 1, "FAILED")
        self.url(r, "https://example.org/c", 2, "SKIPPED")
        self.db.execute("UPDATE crawl_urls SET attempt_count=1 WHERE run_id=? AND status IN('FETCHED','FAILED')", (r,))
        row = self.db.execute(
            "SELECT COUNT(*) AS discovered, "
            "SUM(CASE WHEN attempt_count>0 THEN 1 ELSE 0 END) AS attempted, "
            "SUM(CASE WHEN status='FETCHED' THEN 1 ELSE 0 END) AS fetched, "
            "SUM(CASE WHEN status='SKIPPED' THEN 1 ELSE 0 END) AS skipped "
            "FROM crawl_urls WHERE run_id=?", (r,),
        ).fetchone()
        self.assertEqual(tuple(row), (3, 2, 1, 1))

    def test_15_indexes_exist(self) -> None:
        names = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("uq_global_active_run", names)
        self.assertIn("idx_frontier", names)
        unique_url_indexes = self.db.execute(
            """SELECT name FROM pragma_index_list('crawl_urls') WHERE "unique" = 1"""
        ).fetchall()
        unique_columns = {
            tuple(
                column[0] for column in self.db.execute(
                    "SELECT name FROM pragma_index_info(?) ORDER BY seqno", (index["name"],)
                )
            )
            for index in unique_url_indexes
        }
        self.assertIn(("run_id", "normalized_url"), unique_columns)

    def _two_runs(self) -> tuple[int, int]:
        r1 = self.make_run(self.task("run A"), "COMPLETED")
        r2 = self.make_run(self.task("run B"), "COMPLETED")
        return r1, r2


if __name__ == "__main__":
    unittest.main()
