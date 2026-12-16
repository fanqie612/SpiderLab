"""Application ownership so restart recovery only touches abandoned runs."""

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path


class DatabaseInUseError(RuntimeError):
    """Another SpiderLab application process owns this database."""


def session_path(database: Path) -> Path:
    return database.with_name(database.name + "-session")


@contextmanager
def application_session(database: Path) -> Iterator[None]:
    """Hold an OS-released lock for the desktop or command-line application."""
    with session_path(database).open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise DatabaseInUseError("该数据库正在另一个 SpiderLab 窗口或命令行进程中使用。") from exc
        yield
