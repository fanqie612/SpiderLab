# SpiderLab V1.2 — Repo instructions for Codex

Project design baseline is the V1.2 files located in this repository. Read DESIGN.md, UI_FLOW.md, ACCEPTANCE.md, schema.sql and interfaces.py before coding.

- Deliver milestones M1→M2→M3→M4→M5 in order; do not implement all at once.
- Python 3.11, PySide6, requests, BeautifulSoup, SQLite. Core has no Qt imports.
- Database version is PRAGMA user_version=3. Apply the schema to a new database. Back up a v2 database before migrating to a separate file.
- Exactly one globally active run; task config is snapshotted before a run; terminal runs need finish_reason and ended_at.
- Cross-run URL / article / PDF / log relationships are forbidden by composite foreign keys.
- Do not duplicate task_run counters: derive them from crawl_urls and result tables.
- Never disable robots; public targets only in production; local loopback fixture is allowed only via explicit LOCAL_DEMO startup mode or automated tests (same central guard; no other bypass).
- No bypass of logins/captchas, no scraping credentials, no uncontrolled external traffic.
- Need verifiable tests and human-readable logs for each milestone. Don't claim unexecuted features or tests.
- When a bug occurs: reproduce it, locate the owning module, fix the root cause, add a regression test, remove temporary workarounds. Never stack flags, special cases or repeated validation in multiple modules.
- One source of truth for each rule: URL policy in URL modules, lifecycle in task service/repository, extraction in parser, UI as presentation only.
- Keep code readable, typed where useful, and make minimal, documented design changes.
