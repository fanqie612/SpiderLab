"""End-to-end engine, SQLite and CSV checks using the M2 loopback HTTP site."""

from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from database.connection import Database
from database.frontier import FrontierStore
from database.rules import RuleRepository
from database.runs import RunRepository
from http_fixture import Reply, article_site, html, redirect, site
from interfaces import ExtractionRules, RunStats, TaskDraft
from services.crawling import CrawlService
from services.results import ResultService
from services.tasks import TaskService


ROOT = Path(__file__).resolve().parents[1]


class CrawlIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.db = Database(self.path / "test.sqlite3")
        self.db.initialize()
        self.tasks = TaskService(self.db)
        self.runs = RunRepository(self.db)
        self.results = ResultService(self.db)
        self.crawler = CrawlService(self.db, "LOCAL_DEMO")

    def new_task(self, url: str, **options) -> int:
        return self.tasks.create_task(TaskDraft(
            "M3 集成验证", url, request_interval_ms=1000, timeout_ms=1000, **options,
        ))

    def rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self.db.transaction() as connection:
            return [tuple(row) for row in connection.execute(sql, params)]

    def test_full_bfs_dfs_snapshots_robots_stats_and_reopened_history(self) -> None:
        routes = article_site()
        routes["/A"] = html('<a href="B">B</a><a href="./B#top">B</a><a href="C">C</a>'
                            '<a href="/secret/page">Forbidden</a>')
        rule_repo = RuleRepository(self.db)
        rule = rule_repo.create_rule("CSS", ExtractionRules(author_selector=".display-author"))
        with site(routes) as server:
            task = self.new_task(server.origin + "/A", rule_id=rule)
            bfs = self.tasks.start_task(task)
            rule_repo.update_rule(rule, "Default", ExtractionRules())
            emitted = []
            persisted = []

            def observe(event) -> None:
                emitted.append(event)
                if event.type == "URL_FINISHED":
                    persisted.append((event.stats, self.runs.stats(bfs)))

            first = self.crawler.execute(bfs, emit=observe)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/B", "/C", "/D", "/E", "/F"])
            self.assertEqual(first.stats, RunStats(7, 6, 6, 0, 1, 0, 0, 2, 1))
            self.assertEqual((first.status, first.finish_reason), ("COMPLETED", "QUEUE_EMPTY"))
            self.assertTrue(all(actual == stored for actual, stored in persisted))
            self.assertEqual(len(persisted), 7)
            self.assertEqual(emitted[-1].type, "RUN_FINISHED")
            self.assertEqual(emitted[-1].stats, first.stats)
            self.assertEqual(emitted[-1].extra["status"], "COMPLETED")
            self.assertEqual(
                self.rows("SELECT status, attempt_count FROM crawl_urls WHERE url LIKE '%/secret/page'"),
                [("SKIPPED", 0)],
            )
            self.assertIn("ROBOTS_DENIED", [row.event_code for row in self.results.list_logs(bfs, "WARNING").items])
            server.visits.clear()
            self.tasks.update_task(task, replace(self.tasks.get_task(task).draft, strategy="DFS"))
            dfs = self.tasks.start_task(task)
            second = self.crawler.execute(dfs)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/B", "/D", "/E", "/C", "/F"])
            self.assertEqual(second.stats, first.stats)
            self.assertEqual(second.finish_reason, "QUEUE_EMPTY")

        reopened = Database(self.db.path)
        reopened.initialize()
        history = TaskService(reopened).list_runs(task)
        self.assertEqual(tuple(row.run_id for row in history.items), (dfs, bfs))
        results = ResultService(reopened)
        old = results.list_articles(bfs, "城市").items[0]
        new = results.list_articles(dfs, "城市").items[0]
        self.assertEqual((old.data.author, new.data.author), ("课程编辑组", "林清"))
        self.assertNotEqual(old.url_id, new.url_id)
        self.assertEqual(old.data.keywords, ("城市", "观测", "教学"))
        missing = results.list_articles(dfs, "缺失").items[0].data
        self.assertIsNone(missing.author)
        self.assertIsNone(missing.published_at)
        self.assertEqual(missing.published_raw, "去年秋季")
        self.assertEqual(results.list_pdf_links(dfs).total, 1)
        self.assertEqual(results.list_pdf_links(bfs).items[0].source_url_id, old.url_id)

    def test_max_pages_excludes_robots_denials_and_retries(self) -> None:
        routes = article_site()
        routes.update({
            "/A": html('<a href="/secret/page">x</a><a href="/retry">y</a>'
                       '<a href="/later">z</a><a href="/last">w</a>'),
            "/retry": (Reply(503), html("<title>Recovered</title>")),
        })
        with site(routes) as server:
            run = self.tasks.start_task(self.new_task(server.origin + "/A", max_pages=2, max_retries=1))
            report = self.crawler.execute(run)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/retry", "/retry"])
        self.assertEqual(report.finish_reason, "MAX_PAGES")
        self.assertEqual(report.stats, RunStats(5, 2, 2, 0, 1, 2, 0, 1, 0))
        self.assertEqual(self.rows(
            "SELECT attempt_count FROM crawl_urls WHERE normalized_url LIKE '%/retry'",
        ), [(2,)])

    def test_depth_zero_and_one_keep_metadata_at_boundary(self) -> None:
        with site(article_site()) as server:
            for depth, visited, pdf_rows in ((0, ["/A"], 0), (1, ["/A", "/B", "/C"], 1)):
                with self.subTest(depth=depth):
                    server.visits.clear()
                    run = self.tasks.start_task(self.new_task(server.origin + "/A", max_depth=depth))
                    report = self.crawler.execute(run)
                    self.assertEqual(report.finish_reason, "QUEUE_EMPTY")
                    self.assertEqual(report.stats.discovered, len(visited))
                    self.assertEqual(report.stats.pdf_links, pdf_rows)
                    self.assertEqual(server.paths, ["/robots.txt", *visited])

    def test_cancelled_before_start_never_requests_robots_or_seed(self) -> None:
        with site(article_site()) as server:
            run = self.tasks.start_task(self.new_task(server.origin + "/A"))
            self.tasks.request_stop(run)
            report = self.crawler.execute(run)
            self.assertEqual(server.paths, [])
        self.assertEqual((report.status, report.finish_reason), ("STOPPED", "CANCELLED_BEFORE_START"))
        self.assertEqual(report.stats.attempted, 0)
        self.assertIsNone(report.started_at)

    def test_attempt_write_latency_does_not_shorten_request_interval(self) -> None:
        note_attempt_start = FrontierStore.note_attempt_start

        def delayed_write(frontier, item) -> None:
            if item.depth == 0:
                sleep(0.4)
            note_attempt_start(frontier, item)

        routes = {"/A": html('<a href="/B">B</a>'), "/B": html("<title>B</title>")}
        with site(routes) as server, patch.object(FrontierStore, "note_attempt_start", delayed_write):
            run = self.tasks.start_task(self.new_task(server.origin + "/A"))
            self.assertEqual(self.crawler.execute(run).finish_reason, "QUEUE_EMPTY")
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/B"])
            self.assertGreaterEqual(server.visits[2].time - server.visits[1].time, 0.95)

    def test_discovery_cap_keeps_leftmost_new_siblings_in_dfs(self) -> None:
        routes = {
            "/A": html('<a href="A#loop">A</a><a href="B">B</a><a href="B#dup">B</a>'
                       '<a href="C">C</a><a href="D">D</a>'),
            "/B": html("<title>B</title>"),
            "/C": html("<title>C</title>"),
        }
        with site(routes) as server, patch("database.frontier._MAX_DISCOVERED", 3):
            run = self.tasks.start_task(self.new_task(server.origin + "/A", strategy="DFS"))
            report = self.crawler.execute(run)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/B", "/C"])
        self.assertEqual(report.stats.discovered, 3)
        self.assertEqual(report.finish_reason, "QUEUE_EMPTY")

    def test_stop_while_http_in_flight_preserves_committed_page(self) -> None:
        routes = {
            "/A": html('<title>Saved</title><a href="/slow">Slow</a><a href="/later">Later</a>'),
            "/slow": Reply(body=b"<title>Discarded</title>", delay=0.7),
            "/later": html("<title>Not requested</title>"),
        }
        with site(routes) as server, ThreadPoolExecutor(max_workers=1) as worker:
            run = self.tasks.start_task(self.new_task(server.origin + "/A"))
            pending = worker.submit(self.crawler.execute, run)
            deadline = monotonic() + 8
            while "/slow" not in server.paths and not pending.done() and monotonic() < deadline:
                sleep(0.01)
            self.assertIn("/slow", server.paths)
            self.tasks.request_stop(run)
            report = pending.result(timeout=10)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/slow"])
        self.assertEqual((report.status, report.finish_reason), ("STOPPED", "USER_STOP"))
        self.assertEqual(report.stats, RunStats(3, 2, 1, 0, 1, 1, 0, 1, 0))
        self.assertEqual(self.results.list_articles(run).items[0].data.title, "Saved")
        codes = [row.event_code for row in self.results.list_logs(run).items]
        self.assertEqual(codes.count("STOP_REQUESTED"), 2)
        self.assertEqual(codes[0], "USER_STOP")

    def test_page_errors_logged_and_later_page_still_saved(self) -> None:
        routes = {
            "/A": html('<a href="missing">A</a><a href="slow">B</a>'
                       '<a href="pdf-redirect">C</a><a href="ok">D</a>'),
            "/slow": Reply(delay=1.2),
            "/pdf-redirect": redirect("/file.pdf"),
            "/ok": html("<title>Saved after failures</title>"),
        }
        with site(routes) as server:
            run = self.tasks.start_task(self.new_task(server.origin + "/A", max_retries=0))
            report = self.crawler.execute(run)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/missing", "/slow", "/pdf-redirect", "/ok"])
        self.assertEqual(report.finish_reason, "QUEUE_EMPTY")
        self.assertEqual(report.stats, RunStats(5, 5, 2, 2, 1, 0, 0, 1, 0))
        errors = [row.event_code for row in self.results.list_logs(run, "ERROR").items]
        self.assertEqual(errors, ["REQUEST_TIMEOUT", "HTTP_CLIENT_ERROR"])
        self.assertEqual(self.results.list_articles(run).items[0].data.title, "Saved after failures")

    def test_failed_commit_rolls_back_url_article_pdf_children_and_success_log(self) -> None:
        with self.db.transaction(write=True) as connection:
            connection.execute(
                "CREATE TRIGGER reject_child_log BEFORE INSERT ON run_logs "
                "WHEN NEW.event_code = 'PAGE_FETCHED' AND (SELECT depth FROM crawl_urls WHERE id=NEW.url_id)=1 "
                "BEGIN SELECT RAISE(ABORT, 'injected page log failure'); END;"
            )
        routes = {
            "/A": html('<title>Committed</title><a href="/B">B</a>'),
            "/B": html('<title>Rolled back</title><a href="/child">Child</a><a href="/file.pdf">PDF</a>'),
        }
        events = []
        with site(routes) as server:
            run = self.tasks.start_task(self.new_task(server.origin + "/A"))
            report = self.crawler.execute(run, emit=events.append)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/B"])
        self.assertEqual((report.status, report.finish_reason), ("FAILED", "FATAL_ERROR"))
        self.assertIn("SQLITE_CONSTRAINT_TRIGGER", report.error_message)
        self.assertEqual(report.stats, RunStats(2, 2, 1, 1, 0, 0, 0, 1, 0))
        self.assertEqual([r.data.title for r in self.results.list_articles(run).items], ["Committed"])
        self.assertEqual(self.rows(
            "SELECT status, http_status, final_url, error_code FROM crawl_urls WHERE depth=1",
        ), [("FAILED", None, None, "FATAL_ERROR")])
        self.assertEqual([e.event_code for e in events if e.type == "URL_FINISHED"], ["PAGE_FETCHED"])
        self.assertEqual([r.event_code for r in self.results.list_logs(run).items].count("PAGE_FETCHED"), 1)

    def test_filtered_csv_uses_same_query_and_protects_formulas_and_previous_file(self) -> None:
        routes = {
            "/A": html('<title>=1+1 示例</title><meta name="author" content="+作者">'
                       '<meta name="description" content="@内容">'
                       '<meta name="citation_publication_date" content="2026-11-22">'
                       '<a href="/B">B</a>'),
            "/B": html('<title>另一个示例</title><meta name="citation_publication_date" content="2026-11-25">'),
        }
        with site(routes) as server:
            run = self.tasks.start_task(self.new_task(server.origin + "/A"))
            self.crawler.execute(run)
        filters = {"published_to": date(2026, 11, 22), "sort": "published"}
        expected = self.results.list_articles(run, "示例", **filters)
        self.assertEqual(self.results.list_articles(run, "示例", limit=1, offset=1).total, 2)
        self.assertEqual(expected.total, 1)
        target = self.path / "filtered.csv"
        self.assertEqual(self.results.export_csv(run, target, "示例", **filters), expected.total)
        self.assertTrue(target.read_bytes().startswith(b"\xef\xbb\xbf"))
        with target.open(encoding="utf-8-sig", newline="") as handle:
            exported = list(csv.DictReader(handle))
        self.assertEqual(exported[0]["source_url"], expected.items[0].data.source_url)
        self.assertEqual(exported[0]["title"], "'=1+1 示例")
        self.assertEqual(exported[0]["author"], "'+作者")
        self.assertEqual(exported[0]["summary"], "'@内容")
        self.assertEqual(expected.items[0].data.title, "=1+1 示例")
        original = target.read_bytes()
        with patch("pathlib.Path.replace", side_effect=PermissionError("destination locked")):
            with self.assertRaises(PermissionError):
                self.results.export_csv(run, target)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(self.path.glob(".spiderlab-*.tmp")), [])
        with self.assertRaises(ValueError):
            self.results.list_articles(run, sort="title; DROP TABLE articles")
        with self.assertRaises(ValueError):
            self.results.export_csv(run, self.db.path)

    def test_cli_runs_queries_and_exports_using_real_files(self) -> None:
        with site(article_site()) as server:
            db = self.path / "cli.sqlite3"
            target = self.path / "cli.csv"
            result = subprocess.run([
                sys.executable, "-X", "utf8", str(ROOT / "spiderlab.py"), server.origin + "/B",
                "--db", str(db), "--csv", str(target), "--max-pages", "1",
                "--max-depth", "0", "--interval-ms", "1000", "--local-demo",
            ], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(server.paths, ["/robots.txt", "/B"])
        self.assertIn("PAGE_FETCHED", result.stdout)
        self.assertIn("ARTICLE", result.stdout)
        self.assertIn("CSV 1", result.stdout)
        payload = next(line.partition(" ")[2] for line in result.stdout.splitlines() if line.startswith("REPORT "))
        self.assertEqual(json.loads(payload)["finish_reason"], "MAX_PAGES")
        self.assertEqual(ResultService(Database(db)).list_articles(1).total, 1)
        self.assertIn("城市观测笔记", target.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
