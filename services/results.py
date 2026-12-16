"""Filtered query and atomic UTF-8 CSV export for a run."""

from collections.abc import Iterator, Sequence
from contextlib import closing
import csv
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from database.connection import Database
from database.results import ResultRepository
from database.runs import RunRepository
from database.session import session_path
from interfaces import ArticleRecord, DataRecord, LogLevel, LogRecord, Page, PdfRecord, RecordValue


_CSV_COLUMNS = ("title", "author", "summary", "keywords", "published_at", "published_raw", "source_url")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "＝", "＋", "－", "＠")


def _csv_text(value: RecordValue) -> str:
    if isinstance(value, list):
        value = "；".join(value)
    if not value:
        return ""
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


class ResultService:
    def __init__(self, database: Database) -> None:
        self._database = database
        self._results = ResultRepository(database)

    def list_records(
        self, run_id: int, keyword: str = "", limit: int = 50, offset: int = 0,
    ) -> Page[DataRecord]:
        return self._results.list_records(run_id, keyword, limit, offset)

    def list_articles(
        self, run_id: int, keyword: str = "", limit: int = 50, offset: int = 0, *,
        published_from: date | None = None, published_to: date | None = None, sort: str = "newest",
    ) -> Page[ArticleRecord]:
        return self._results.list_articles(
            run_id, keyword, limit, offset, published_from=published_from, published_to=published_to, sort=sort,
        )

    def list_pdf_links(self, run_id: int, limit: int = 50, offset: int = 0) -> Page[PdfRecord]:
        return self._results.list_pdf_links(run_id, limit, offset)

    def list_logs(
        self, run_id: int, level: LogLevel | None = None, limit: int = 100, offset: int = 0,
    ) -> Page[LogRecord]:
        return self._results.list_logs(run_id, level, limit, offset)

    def export_csv(
        self, run_id: int, target_file: Path, keyword: str = "", *,
        published_from: date | None = None, published_to: date | None = None, sort: str = "newest",
    ) -> int:
        records = self._results.iter_articles(
            run_id, keyword, published_from=published_from, published_to=published_to, sort=sort,
        )
        with closing(records):
            def rows():
                for record in records:
                    article = record.data
                    yield (
                        article.title, article.author, article.summary, list(article.keywords),
                        article.published_at, article.published_raw, article.source_url,
                    )
            return self._write_csv(target_file, _CSV_COLUMNS, rows())

    def export_records_csv(self, run_id: int, target_file: Path, keyword: str = "") -> int:
        names = self.record_field_names(run_id) or _CSV_COLUMNS[:-1]
        records = self._results.iter_records(run_id, keyword)
        with closing(records):
            rows = (
                tuple(record.data.fields.get(name) for name in names) + (record.data.source_url,)
                for record in records
            )
            return self._write_csv(target_file, (*names, "source_url"), rows)

    def record_field_names(self, run_id: int) -> tuple[str, ...]:
        rules = RunRepository(self._database).get_snapshot(run_id).rules
        return tuple(field.name for field in rules.fields)

    def _write_csv(
        self, target_file: Path, columns: Sequence[str], rows: Iterator[Sequence[RecordValue]],
    ) -> int:
        target_file = Path(target_file)
        protected_paths = {Path(str(self._database.path) + suffix) for suffix in ("", "-shm", "-wal", "-journal")}
        protected_paths.add(session_path(self._database.path))
        if target_file.resolve() in protected_paths:
            raise ValueError("CSV 路径不能覆盖数据库或其日志文件")
        temporary_path = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8-sig", newline="", dir=target_file.parent,
                prefix=".spiderlab-", suffix=".tmp", delete=False,
            ) as output:
                temporary_path = Path(output.name)
                writer = csv.writer(output)
                writer.writerow(map(_csv_text, columns))
                count = 0
                for count, row in enumerate(rows, 1):
                    writer.writerow(map(_csv_text, row))
            temporary_path.replace(target_file)
            return count
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
