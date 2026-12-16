"""Open a separate SQLite connection for each operation."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


SCHEMA_VERSION = 3
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schema.sql"


class DatabaseVersionError(RuntimeError):
    """An existing file requires a separate backup and migration decision."""

    def __init__(self, message: str, *, version: int | None = None) -> None:
        super().__init__(message)
        self.version = version


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()

    def initialize(self) -> None:
        """Apply the frozen schema only to a newly created file."""
        try:
            with self.path.open("xb"):
                pass
        except FileExistsError:
            with closing(self._connect(read_only=True)) as connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION:
                raise DatabaseVersionError(
                    f"数据库版本为 {version}，需要版本 {SCHEMA_VERSION}。"
                    "请先备份。版本 2 可使用 python -m database.migrate 迁移到新文件。",
                    version=version,
                )
        else:
            with closing(self._connect()) as connection:
                connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        mode = "ro" if read_only else "rw"
        connection = sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
