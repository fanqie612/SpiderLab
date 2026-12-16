"""Run one crawl from a URL and print the saved results."""

import argparse
from contextlib import ExitStack
from dataclasses import asdict, replace
import json
from pathlib import Path
import signal
import sqlite3
import sys
from threading import Event

from database.connection import Database, DatabaseVersionError
from database.runs import RunRepository
from database.session import DatabaseInUseError, application_session
from database.tasks import ActiveRunError
from interfaces import CrawlEvent, ExtractionRules, TaskDraft
from services.crawling import CrawlService
from services.results import ResultService
from services.tasks import TaskService


class _ConsoleStop(Event):
    def is_stop_requested(self) -> bool:
        return self.is_set()


def _print_event(event: CrawlEvent) -> None:
    if event.type == "URL_FINISHED":
        print(f"{event.event_code} {event.url}", flush=True)


def main() -> int:
    defaults = TaskDraft("命令行采集", "")
    parser = argparse.ArgumentParser(description="SpiderLab 公开网页采集演示")
    parser.add_argument("url", help="HTTP(S) 起始网址")
    parser.add_argument("--db", type=Path, default=Path("spiderlab.sqlite3"))
    parser.add_argument("--csv", type=Path, help="导出路径")
    parser.add_argument("--keyword", default="", help="查询和导出的关键字")
    parser.add_argument("--rules-json", type=Path, help="UTF-8 JSON 采集规则")
    parser.add_argument("--strategy", choices=("BFS", "DFS"), default=defaults.strategy)
    parser.add_argument("--max-pages", type=int, default=defaults.max_pages)
    parser.add_argument("--max-depth", type=int, default=defaults.max_depth)
    parser.add_argument("--interval-ms", type=int, default=defaults.request_interval_ms)
    parser.add_argument("--timeout-ms", type=int, default=defaults.timeout_ms)
    parser.add_argument("--max-retries", type=int, default=defaults.max_retries)
    parser.add_argument("--local-demo", action="store_true", help="显式允许访问本机回环测试站")
    parser.add_argument(
        "--recover-interrupted", action="store_true", help="确认旧进程已退出后恢复遗留的活动运行",
    )
    args = parser.parse_args()

    stop = _ConsoleStop()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    session = ExitStack()
    try:
        rules = None
        if args.rules_json is not None:
            rules = ExtractionRules.from_config(json.loads(args.rules_json.read_text(encoding="utf-8-sig")))
        database = Database(args.db)
        session.enter_context(application_session(database.path))
        database.initialize()
        if args.recover_interrupted:
            print(f"RECOVERED {RunRepository(database).recover_interrupted()}")
        tasks, results = TaskService(database), ResultService(database)
        draft = replace(
            defaults, seed_url=args.url, strategy=args.strategy, max_pages=args.max_pages,
            max_depth=args.max_depth, request_interval_ms=args.interval_ms,
            timeout_ms=args.timeout_ms, max_retries=args.max_retries,
        )
        run_id = tasks.start_task(tasks.create_task(draft, rules=rules))
        print(f"RUN {run_id}", flush=True)
        mode = "LOCAL_DEMO" if args.local_demo else "NORMAL"
        report = CrawlService(database, mode).execute(run_id, emit=_print_event, stop=stop)
        for log in reversed(results.list_logs(run_id, limit=20).items):
            print(f"{log.created_at} {log.level} {log.event_code} {log.message}")
        print("REPORT", json.dumps(asdict(report), ensure_ascii=False))
        custom = bool(rules and rules.fields)
        if custom:
            for record in results.list_records(run_id, args.keyword, limit=5).items:
                print("RECORD", json.dumps(asdict(record.data), ensure_ascii=False))
        else:
            for article in results.list_articles(run_id, args.keyword, limit=5).items:
                print("ARTICLE", json.dumps(asdict(article.data), ensure_ascii=False))
        for pdf in results.list_pdf_links(run_id, limit=5).items:
            print(f"PDF {pdf.pdf_url}")
        if args.csv is not None:
            export = results.export_records_csv if custom else results.export_csv
            print(f"CSV {export(run_id, args.csv, args.keyword)} {args.csv}")
        if report.status == "STOPPED":
            return 130
        return 0 if report.status == "COMPLETED" else 1
    except (ActiveRunError, DatabaseInUseError, DatabaseVersionError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"运行失败：{exc}", file=sys.stderr)
        return 1
    finally:
        session.close()
        signal.signal(signal.SIGINT, previous)


if __name__ == "__main__":
    raise SystemExit(main())
