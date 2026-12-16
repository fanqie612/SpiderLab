"""V1.3-A record extraction, atomic persistence and v2 migration checks."""

from contextlib import closing
import csv
from dataclasses import asdict
from datetime import date
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core.extraction import HtmlExtractor, InvalidSelector
from database.connection import Database, DatabaseVersionError
from database.migrate import migrate_v2_copy
from database.rules import RuleRepository
from database.runs import RunRepository
from http_fixture import html, robots, site
from interfaces import ExtractionRules, FieldRule, TaskDraft
from services.crawling import CrawlService
from services.results import ResultService
from services.tasks import TaskService, TaskValidationError


_V2_SCHEMA = Path(__file__).with_name("schema_v2.sql")
_DETAILS = """
<main class="detail">
  <div class="entry" data-id="one"><span class="name"> =1+1 </span><a class="ref" href="/a">A</a></div>
  <div class="entry" data-id="two"><span class="name">第二条</span></div>
  <div class="entry"></div>
</main>
<a class="next" href="/paper.pdf">PDF</a>
"""
_RULES = ExtractionRules.from_config({
    "fields": [
        {"name": "名称", "selector": ".name"},
        {"name": "编号", "selector": ":scope", "attribute": "data-id"},
        {"name": "链接", "selector": "a.ref", "attribute": "href"},
    ],
    "record_selector": ".entry",
    "page_selector": "main.detail",
    "link_selector": "a.next",
})


class GenericCrawlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = Database(self.folder / "crawl.db")
        self.db.initialize()
        self.tasks = TaskService(self.db)
        self.results = ResultService(self.db)

    def test_excluded_index_still_traverses_and_saves_multiple_configured_records(self) -> None:
        routes = {
            "/robots.txt": robots("User-agent: *\nDisallow: /blocked"),
            "/index": html('<title>目录</title><a class="next" href="/detail">详情</a>'
                           '<a class="next" href="/blocked">禁止</a><a href="/noise">忽略</a>'),
            "/detail": html(_DETAILS),
        }
        with site(routes) as server:
            task = self.tasks.create_task(
                TaskDraft("多条数据", server.origin + "/index", request_interval_ms=1000), rules=_RULES,
            )
            run = self.tasks.start_task(task)
            rule_id = self.tasks.get_task(task).draft.rule_id
            RuleRepository(self.db).update_rule(rule_id, "修改规则", ExtractionRules())
            self.assertEqual(RunRepository(self.db).get_snapshot(run).rules, _RULES)
            report = CrawlService(self.db, "LOCAL_DEMO").execute(run)
            self.assertEqual((report.status, report.finish_reason), ("COMPLETED", "QUEUE_EMPTY"))
            self.assertEqual((report.stats.fetched, report.stats.failed, report.stats.skipped, report.stats.record_rows),
                             (2, 0, 1, 2))
            self.assertEqual(server.paths, ["/robots.txt", "/index", "/detail"])
            self.assertEqual(self.results.list_pdf_links(run).items[0].pdf_url, server.origin + "/paper.pdf")
        page = self.results.list_records(run)
        self.assertEqual(page.total, 2)
        self.assertEqual([row.record_index for row in page.items], [0, 1])
        self.assertEqual(page.items[0].data.fields, {"名称": "=1+1", "编号": "one", "链接": "/a"})
        self.assertEqual(page.items[1].data.fields, {"名称": "第二条", "编号": "two", "链接": None})
        self.assertTrue(all(row.data.source_url == server.origin + "/detail" for row in page.items))
        self.assertEqual(self.results.list_records(run, limit=1, offset=1).items, page.items[1:])
        self.assertEqual(self.results.list_records(run, "one").items, page.items[:1])
        self.assertEqual(self.results.list_articles(run).total, 0)
        target = self.folder / "records.csv"
        self.assertEqual(self.results.export_records_csv(run, target, "one"), 1)
        with target.open(encoding="utf-8-sig", newline="") as file:
            self.assertEqual(list(csv.reader(file)), [
                ["名称", "编号", "链接", "source_url"], ["'=1+1", "one", "/a", server.origin + "/detail"],
            ])
        self.assertEqual(self.results.export_records_csv(run, target, "missing"), 0)
        self.assertEqual(target.read_text(encoding="utf-8-sig").splitlines(), ["名称,编号,链接,source_url"])

    def test_cli_uses_json_and_single_page_config(self) -> None:
        config = self.folder / "rules.json"
        config.write_text(json.dumps({"fields": [{"name": "=quote", "selector": "blockquote"}]}), encoding="utf-8")
        output = self.folder / "quotes.csv"
        with site({"/quotes": html("<blockquote> Trim  this quote </blockquote><p>Noise</p>")}) as server:
            result = subprocess.run([
                sys.executable, "-X", "utf8", "spiderlab.py", server.origin + "/quotes",
                "--db", str(self.db.path), "--rules-json", str(config), "--csv", str(output),
                "--local-demo", "--max-depth", "0", "--interval-ms", "1000",
            ], cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8", timeout=12)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertIn("RECORD", result.stdout)
            self.assertEqual(output.read_text(encoding="utf-8-sig").splitlines(), [
                "'=quote,source_url", f"Trim this quote,{server.origin}/quotes",
            ])

    def test_shared_validation_and_offline_preview(self) -> None:
        extractor = HtmlExtractor()
        preview = extractor.extract_on_html(_DETAILS, "https://example.org/detail", _RULES)
        self.assertEqual(len(preview.records), 2)
        quick = ExtractionRules(page_selector=".allowed", title_selector="h1")
        excluded = extractor.extract_on_html('<h1>标题</h1><a href="/next">下页</a>', "https://example.org/", quick)
        self.assertEqual(excluded.records, ())
        self.assertEqual(excluded.html_links, ("https://example.org/next",))
        for rules, problem in (
            (ExtractionRules(fields=(FieldRule("text", "["),)), "text"),
            (ExtractionRules(link_selector="["), "链接发现选择器"),
            (ExtractionRules(fields=(FieldRule("name", "a"), FieldRule("Name", "b"))), "字段名重复"),
            (ExtractionRules(fields=(FieldRule("href", "a", "not an attr"),)), "属性名"),
            (ExtractionRules(record_selector=".entry"), "至少一个自定义字段"),
        ):
            with self.subTest(problem=problem):
                with self.assertRaisesRegex(ValueError, problem):
                    extractor.extract_on_html("", "https://example.org/", rules)
                with self.assertRaisesRegex(ValueError, problem):
                    RuleRepository(self.db).create_rule("无效规则", rules)
        with self.assertRaises(InvalidSelector):
            extractor.extract_on_html("", "https://example.org/", ExtractionRules(page_selector="["))
        with self.assertRaises(TaskValidationError):
            self.tasks.create_task(TaskDraft("无效", "https://example.org/"), rules=ExtractionRules(link_selector="["))
        self.assertEqual(RuleRepository(self.db).list_rules().total, 0)
        self.assertEqual(self.tasks.list_tasks().total, 0)

    def test_link_selector_matches_from_the_document_scope(self) -> None:
        source = "https://example.org/"
        page = '<html><body><a href="/next">Next</a><div href="/noise">Noise</div></body></html>'
        extractor = HtmlExtractor()
        scoped = extractor.extract_on_html(page, source, ExtractionRules(link_selector=":scope > body > *"))
        self.assertEqual(scoped.html_links, (source + "next",))
        mismatched = extractor.extract_on_html(page, source, ExtractionRules(link_selector="a:scope"))
        self.assertEqual(mismatched.html_links, ())

    def test_late_failure_rolls_back_all_records_links_and_page_commit(self) -> None:
        with self.db.transaction(write=True) as connection:
            connection.execute("""
                CREATE TRIGGER reject_many BEFORE INSERT ON run_logs
                WHEN NEW.event_code = 'PAGE_FETCHED' AND json_extract(NEW.details_json, '$.records') = 2
                BEGIN SELECT RAISE(ABORT, 'fixture commit failure'); END
            """)
        good = '<main class="detail"><div class="entry"><span class="name">已提交</span></div></main>'
        routes = {"/first": html(good + '<a class="next" href="/second">next</a>'),
                  "/second": html(_DETAILS + '<a class="next" href="/later">later</a>')}
        with site(routes) as server:
            task = self.tasks.create_task(
                TaskDraft("回滚检查", server.origin + "/first", request_interval_ms=1000), rules=_RULES,
            )
            run = self.tasks.start_task(task)
            report = CrawlService(self.db, "LOCAL_DEMO").execute(run)
            self.assertEqual(server.paths, ["/robots.txt", "/first", "/second"])
        self.assertEqual((report.status, report.finish_reason), ("FAILED", "FATAL_ERROR"))
        self.assertEqual((report.stats.record_rows, report.stats.pdf_links, report.stats.discovered), (1, 0, 2))
        self.assertEqual(self.results.list_records(run).items[0].data.fields["名称"], "已提交")
        with self.db.transaction() as connection:
            self.assertEqual([row[0] for row in connection.execute("SELECT status FROM crawl_urls ORDER BY id")],
                             ["FETCHED", "FAILED"])


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.folder / "original-v2.db"
        self.backup = self.folder / "backup-v2.db"
        self.destination = self.folder / "copy-v3.db"
        config = asdict(TaskDraft("历史任务", "https://example.org/", rule_id=1))
        del config["name"]
        self.config = json.dumps(dict(config, task_id=1, rules={"title_selector": "h1"}), ensure_ascii=False)
        with closing(sqlite3.connect(self.source)) as original, original:
            original.executescript(_V2_SCHEMA.read_text(encoding="utf-8-sig"))
            original.executescript("""
                INSERT INTO extract_rules(name,title_selector) VALUES ('旧规则','h1');
                INSERT INTO tasks(name,seed_url,rule_id) VALUES ('历史任务','https://example.org/',1);
            """)
            original.execute(
                "INSERT INTO task_runs(task_id,status,finish_reason,config_json,ended_at) "
                "VALUES (1,'COMPLETED','QUEUE_EMPTY',?,'2026-12-01T00:00:00Z')", (self.config,),
            )
            original.executescript("""
                INSERT INTO crawl_urls(run_id,url,normalized_url,depth,discovery_order,status,attempt_count)
                VALUES (1,'https://example.org/','https://example.org/',0,0,'FETCHED',1);
                INSERT INTO articles(id,run_id,url_id,source_url,title,author,summary,keywords_json,
                                     published_at,published_raw,extracted_at)
                VALUES (7,1,1,'https://example.org/','历史标题','旧作者','旧摘要','["一","二"]',
                        '2026-12-01','2026-12-01','2026-12-02T00:00:00Z');
                UPDATE sqlite_sequence SET seq=42 WHERE name='articles';
                INSERT INTO pdf_links(run_id,source_url_id,pdf_url,normalized_pdf_url)
                VALUES (1,1,'https://example.org/p.pdf','https://example.org/p.pdf');
                INSERT INTO run_logs(run_id,url_id,level,event_code,message)
                VALUES (1,1,'INFO','PAGE_FETCHED','历史日志');
            """)
            with closing(sqlite3.connect(self.backup)) as backup:
                original.backup(backup)

    def test_migrated_copy_keeps_history_and_original_stays_at_v2(self) -> None:
        source_before, backup_before = self.source.read_bytes(), self.backup.read_bytes()
        with self.assertRaises(DatabaseVersionError):
            Database(self.source).initialize()
        with self.assertRaises(FileExistsError):
            migrate_v2_copy(self.source, self.backup)
        migrated = migrate_v2_copy(self.backup, self.destination)
        migrated.initialize()
        self.assertEqual(self.source.read_bytes(), source_before)
        self.assertEqual(self.backup.read_bytes(), backup_before)
        fresh = Database(self.folder / "fresh-v3.db")
        fresh.initialize()
        with migrated.transaction() as connection, fresh.transaction() as reference:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            for table in ("extract_rules", "records"):
                for pragma in ("table_info", "foreign_key_list", "index_list"):
                    self.assertEqual(connection.execute(f"PRAGMA {pragma}({table})").fetchall(),
                                     reference.execute(f"PRAGMA {pragma}({table})").fetchall())
            self.assertEqual(connection.execute("SELECT config_json FROM task_runs").fetchone()[0], self.config)
            self.assertEqual(connection.execute("SELECT extracted_at FROM records").fetchone()[0],
                             "2026-12-02T00:00:00Z")
            self.assertEqual(connection.execute("SELECT seq FROM sqlite_sequence WHERE name='records'").fetchone()[0], 42)
        self.assertEqual(TaskService(migrated).get_task_with_rules(1)[1], ExtractionRules(title_selector="h1"))
        self.assertEqual(RunRepository(migrated).get_snapshot(1).rules, ExtractionRules(title_selector="h1"))
        results = ResultService(migrated)
        article = results.list_articles(1, "历史", published_from=date(2026, 12, 1), sort="published").items[0]
        self.assertEqual((article.id, article.data.author, article.data.keywords), (7, "旧作者", ("一", "二")))
        self.assertEqual(results.list_records(1).items[0].id, article.id)
        self.assertEqual(results.list_pdf_links(1).total, 1)
        self.assertEqual(results.list_logs(1).items[0].message, "历史日志")
        self.assertEqual(TaskService(migrated).get_run(1).stats.record_rows, 1)
        tasks = TaskService(migrated)
        tasks.update_task(1, tasks.get_task(1).draft, rules=ExtractionRules(fields=(FieldRule("新列", "h2"),)))
        self.assertEqual(RunRepository(migrated).get_snapshot(1).rules, ExtractionRules(title_selector="h1"))
        csv_path = self.folder / "legacy.csv"
        self.assertEqual(results.export_csv(1, csv_path, "历史", published_from=date(2026, 12, 1)), 1)
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual((row["title"], row["keywords"], row["source_url"]),
                         ("历史标题", "一；二", "https://example.org/"))

    def test_failed_migration_rolls_back_schema_and_retains_v2_copy(self) -> None:
        broken = self.folder / "broken.sql"
        broken.write_text("BEGIN; ALTER TABLE articles ADD COLUMN interrupted; SELECT missing;", encoding="utf-8")
        with patch("database.migrate._MIGRATION", broken), self.assertRaises(sqlite3.OperationalError):
            migrate_v2_copy(self.backup, self.destination)
        with closing(sqlite3.connect(self.destination)) as failed_copy:
            self.assertEqual(failed_copy.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(failed_copy.execute("SELECT title FROM articles WHERE id=7").fetchone()[0], "历史标题")
            self.assertNotIn("interrupted", [row[1] for row in failed_copy.execute("PRAGMA table_info(articles)")])
