"""Per-run record, PDF and log persistence."""

from collections.abc import Iterator
from datetime import date
import json
import sqlite3

from database.connection import Database
from database.queries import select_page
from interfaces import ArticleRecord, DataRecord, LogLevel, LogRecord, Page, PdfRecord, RecordData


_PUBLISHED = "json_extract(data_json, '$.published_at')"
_ARTICLE_ORDER = {
    "newest": "id DESC",
    "published": f"julianday({_PUBLISHED}) DESC, id DESC",
}


def _article_query(
    run_id: int, keyword: str, published_from: date | None, published_to: date | None, sort: str,
) -> tuple[str, tuple, str]:
    if sort not in _ARTICLE_ORDER:
        raise ValueError("未知的文章排序方式")
    if published_from and published_to and published_from > published_to:
        raise ValueError("开始日期不能晚于结束日期")
    where = (
        "FROM records WHERE run_id = ? AND kind = 'article' "
        "AND instr(COALESCE(json_extract(data_json, '$.title'), ''), ?) > 0"
    )
    params: list[int | str] = [run_id, keyword]
    if published_from is not None:
        where += f" AND substr({_PUBLISHED}, 1, 10) >= ?"
        params.append(published_from.isoformat())
    if published_to is not None:
        where += f" AND substr({_PUBLISHED}, 1, 10) <= ?"
        params.append(published_to.isoformat())
    return where, tuple(params), _ARTICLE_ORDER[sort]


def _record_query(run_id: int, keyword: str) -> tuple[str, tuple]:
    where = "FROM records WHERE run_id = ?"
    if not keyword:
        return where, (run_id,)
    return where + (
        " AND EXISTS (SELECT 1 FROM json_each(data_json) WHERE instr(CAST(value AS TEXT), ?) > 0)"
    ), (run_id, keyword)


def insert_records(
    connection: sqlite3.Connection, run_id: int, url_id: int, records: tuple[RecordData, ...],
) -> None:
    connection.executemany(
        "INSERT INTO records (run_id, url_id, source_url, kind, record_index, data_json) VALUES (?, ?, ?, ?, ?, ?)",
        (
            (run_id, url_id, record.source_url, record.kind, index, json.dumps(record.fields, ensure_ascii=False))
            for index, record in enumerate(records)
        ),
    )


def insert_pdf_link(
    connection: sqlite3.Connection, run_id: int, source_url_id: int,
    pdf_url: str, normalized_pdf_url: str,
) -> None:
    connection.execute(
        "INSERT INTO pdf_links (run_id, source_url_id, pdf_url, normalized_pdf_url) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (run_id, source_url_id, normalized_pdf_url) DO NOTHING",
        (run_id, source_url_id, pdf_url, normalized_pdf_url),
    )


def _to_record(row: sqlite3.Row) -> DataRecord:
    return DataRecord(
        row["id"], row["run_id"], row["url_id"], row["record_index"],
        RecordData(row["source_url"], row["kind"], json.loads(row["data_json"])),
    )


def _to_article(row: sqlite3.Row) -> ArticleRecord:
    record = _to_record(row)
    return ArticleRecord(record.id, record.run_id, record.url_id, record.data.as_article())


def _to_pdf(row: sqlite3.Row) -> PdfRecord:
    return PdfRecord(row["id"], row["run_id"], row["source_url_id"], row["pdf_url"])


def _to_log(row: sqlite3.Row) -> LogRecord:
    return LogRecord(
        row["id"], row["run_id"], row["level"], row["event_code"], row["message"],
        row["created_at"], row["url_id"],
    )


class ResultRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def list_records(self, run_id: int, keyword: str, limit: int, offset: int) -> Page[DataRecord]:
        where, params = _record_query(run_id, keyword)
        with self._database.transaction() as connection:
            return select_page(connection, where, params, order_by="id", limit=limit, offset=offset, to_item=_to_record)

    def iter_records(self, run_id: int, keyword: str) -> Iterator[DataRecord]:
        where, params = _record_query(run_id, keyword)
        with self._database.transaction() as connection:
            for row in connection.execute(f"SELECT * {where} ORDER BY id", params):
                yield _to_record(row)

    def list_articles(
        self, run_id: int, keyword: str = "", limit: int = 50, offset: int = 0, *,
        published_from: date | None = None, published_to: date | None = None, sort: str = "newest",
    ) -> Page[ArticleRecord]:
        where, params, order = _article_query(run_id, keyword, published_from, published_to, sort)
        with self._database.transaction() as connection:
            return select_page(
                connection, where, params, order_by=order, limit=limit, offset=offset, to_item=_to_article,
            )

    def iter_articles(
        self, run_id: int, keyword: str, *,
        published_from: date | None = None, published_to: date | None = None, sort: str = "newest",
    ) -> Iterator[ArticleRecord]:
        where, params, order = _article_query(run_id, keyword, published_from, published_to, sort)
        with self._database.transaction() as connection:
            for row in connection.execute(f"SELECT * {where} ORDER BY {order}", params):
                yield _to_article(row)

    def list_pdf_links(self, run_id: int, limit: int = 50, offset: int = 0) -> Page[PdfRecord]:
        with self._database.transaction() as connection:
            return select_page(
                connection, "FROM pdf_links WHERE run_id = ?", (run_id,),
                order_by="id DESC", limit=limit, offset=offset, to_item=_to_pdf,
            )

    def list_logs(
        self, run_id: int, level: LogLevel | None = None, limit: int = 100, offset: int = 0
    ) -> Page[LogRecord]:
        where = "FROM run_logs WHERE run_id = ?"
        params = (run_id,)
        if level is not None:
            where += " AND level = ?"
            params = (run_id, level)
        with self._database.transaction() as connection:
            return select_page(
                connection, where, params,
                order_by="id DESC", limit=limit, offset=offset, to_item=_to_log,
            )
