"""Insert already-prepared URLs in the caller's transaction and order."""

from collections.abc import Sequence
import sqlite3

from interfaces import DiscoveredUrl


def enqueue_urls(
    connection: sqlite3.Connection, run_id: int, candidates: Sequence[DiscoveredUrl], *,
    max_total: int | None = None, reverse: bool = False,
) -> int:
    if not candidates:
        return 0
    next_order, total = connection.execute(
        "SELECT COALESCE(MAX(discovery_order) + 1, 0), COUNT(*) FROM crawl_urls WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    if max_total is not None and total + len(candidates) > max_total:
        remaining = max_total - total
        if remaining <= 0:
            return 0
        existing = {row[0] for row in connection.execute(
            "SELECT normalized_url FROM crawl_urls WHERE run_id = ?", (run_id,),
        )}
        candidates = tuple(item for item in candidates if item.normalized_url not in existing)[:remaining]
    if reverse:
        candidates = tuple(reversed(candidates))
    inserted = 0
    for candidate in candidates:
        cursor = connection.execute(
            "INSERT INTO crawl_urls (run_id, parent_url_id, url, normalized_url, depth, discovery_order) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (run_id, normalized_url) DO NOTHING",
            (
                run_id, candidate.parent_url_id, candidate.url, candidate.normalized_url,
                candidate.depth, next_order + inserted,
            ),
        )
        inserted += cursor.rowcount
    return inserted
