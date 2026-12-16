"""Create a v3 copy of an existing v2 database without writing to the source."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from database.connection import Database, DatabaseVersionError, SCHEMA_VERSION


_MIGRATION = Path(__file__).with_name("migrate_v2_v3.sql")


def backup_v2(source: str | Path, destination: str | Path) -> Database:
    source_db, copy_db = Database(source), Database(destination)
    with closing(source_db._connect(read_only=True)) as original:
        version = original.execute("PRAGMA user_version").fetchone()[0]
        if version != 2:
            raise DatabaseVersionError(f"迁移需要版本 2，源数据库为版本 {version}")
        with copy_db.path.open("xb"):
            pass
        with closing(copy_db._connect()) as copy:
            original.backup(copy)
    return copy_db


def migrate_v2_copy(source: str | Path, destination: str | Path) -> Database:
    copy_db = backup_v2(source, destination)
    with closing(copy_db._connect()) as copy, copy:
        if copy.execute("PRAGMA user_version").fetchone()[0] != 2:
            raise DatabaseVersionError("备份后的数据库版本发生变化")
        copy.executescript(_MIGRATION.read_text(encoding="utf-8"))
        if copy.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.IntegrityError("迁移副本存在外键错误")
        if [row[0] for row in copy.execute("PRAGMA quick_check")] != ["ok"]:
            raise sqlite3.IntegrityError("迁移副本未通过 SQLite 完整性检查")
        if copy.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise DatabaseVersionError("迁移副本版本不正确")
    return copy_db


def main() -> None:
    parser = argparse.ArgumentParser(description="把 SpiderLab v2 数据库迁移到全新的 v3 文件")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        migrated = migrate_v2_copy(args.source, args.destination)
    except (OSError, ValueError, DatabaseVersionError, sqlite3.Error) as exc:
        parser.exit(1, f"迁移失败：{exc}\n")
    print(f"已生成 v3 数据库：{migrated.path}")


if __name__ == "__main__":
    main()
