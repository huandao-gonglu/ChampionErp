"""停服后将业务主库升级到 v18，备份旧库并移除选品调研表。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from erp_web.db import (
    DEFAULT_DB_NAME, ONLINE_SCHEMA_SQL, SCHEMA_VERSION, _SCHEMA_SQL,
    _current_schema_signature, _schema_signature,
)

# 与历史库逐对象核对，不能仅凭版本号或表名执行删除。
RESEARCH_SQL = """
CREATE TABLE IF NOT EXISTS research_runs (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT '',
    params_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS research_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    rank INTEGER NOT NULL DEFAULT 0,
    data_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(run_id) REFERENCES research_runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_research_runs_updated ON research_runs(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_research_candidates_run ON research_candidates(run_id, rank);
"""
V16_SCHEMA_SQL = _SCHEMA_SQL.replace(
    "WHERE status IN ('queued','running');",
    "WHERE status IN ('queued','running','submitted','waiting_confirmation','outcome_unknown');",
) + RESEARCH_SQL
V15_SCHEMA_SQL = _SCHEMA_SQL.removesuffix(ONLINE_SCHEMA_SQL) + RESEARCH_SQL
V17_SCHEMA_SQL = _SCHEMA_SQL + RESEARCH_SQL

_REBUILDABLE_DERIVED_COLUMNS: tuple[tuple[str, str, str, str], ...] = (
    (
        "platform_drafts",
        "list_summary_json",
        "    list_summary_json TEXT NOT NULL DEFAULT '',\n",
        "ALTER TABLE platform_drafts ADD COLUMN list_summary_json TEXT NOT NULL DEFAULT ''",
    ),
    (
        "products",
        "in_library",
        ",\n    in_library INTEGER NOT NULL DEFAULT 1\n",
        "ALTER TABLE products ADD COLUMN in_library INTEGER NOT NULL DEFAULT 1",
    ),
    (
        "publish_jobs",
        "platform_summary_json",
        ",\n    platform_summary_json TEXT NOT NULL DEFAULT ''\n",
        "ALTER TABLE publish_jobs ADD COLUMN platform_summary_json TEXT NOT NULL DEFAULT ''",
    ),
)


@lru_cache(maxsize=None)
def _known_schemas(version: int) -> dict:
    """历史库可能尚未补齐列表派生列。仅接受已知 DDL 的完整组合。"""
    base = {15: V15_SCHEMA_SQL, 16: V16_SCHEMA_SQL, 17: V17_SCHEMA_SQL}[version]
    known = {}
    for mask in range(1 << len(_REBUILDABLE_DERIVED_COLUMNS)):
        sql = base
        additions = []
        for i, (table, column, snippet, alter) in enumerate(_REBUILDABLE_DERIVED_COLUMNS):
            if mask & (1 << i):
                if snippet not in sql:
                    raise RuntimeError(f"未能定位派生列建表片段：{table}.{column}")
                sql = sql.replace(snippet, "\n" if snippet.startswith(",") else "", 1)
                additions.append((column, alter))
        with closing(sqlite3.connect(":memory:")) as expected:
            expected.executescript(sql)
            known[_schema_signature(expected)] = tuple(additions)
    return known


def _connect(path: Path, mode="ro"):
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=10)


def _inspect(conn: sqlite3.Connection, path: Path):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    signature = _schema_signature(conn)
    if version == 0 and not signature:
        return None
    if version == 18 and signature == _current_schema_signature():
        return None
    # 过渡版 v17 已去掉整组选品对象，仍需备份并升版本。
    if version == 17 and signature == _current_schema_signature():
        return version, (), False
    if version in (15, 16, 17):
        additions = _known_schemas(version).get(signature)
        if additions is not None:
            return version, additions, True
    raise ValueError(f"{path} 的 v{version} 结构不在迁移范围内，只接受结构完整的已知版本。")


def _check_integrity(conn, path):
    if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise RuntimeError(f"{path} 完整性检查失败。")


def _upgrade(conn, plan):
    version, additions, has_research = plan
    for column, alter in additions:
        conn.execute(alter)
        if column == "in_library":
            conn.execute("""UPDATE products SET in_library = 0
                WHERE COALESCE(json_extract(product_json, '$.in_library'), 1) = 0""")
    if version == 15:
        for sql in ONLINE_SCHEMA_SQL.split(";"):
            if sql.strip():
                conn.execute(sql)
    elif version == 16:
        conn.execute("DROP INDEX online_jobs_active_target")
        conn.execute("""CREATE UNIQUE INDEX online_jobs_active_target ON online_jobs(platform, account_id, target_id)
            WHERE status IN ('queued','running')""")
    if has_research:
        # 子表在前，SQLite 随表删除对应索引。
        conn.execute("DROP TABLE research_candidates")
        conn.execute("DROP TABLE research_runs")
    if _schema_signature(conn) != _current_schema_signature():
        raise RuntimeError("迁移后结构与 v18 不一致，已取消修改。")
    conn.execute("PRAGMA user_version = 18")


def _paths(root: Path) -> list[Path]:
    if not root.is_dir():
        raise ValueError(f"业务目录不存在：{root}")
    users = root / "users"
    if users.is_symlink():
        raise ValueError("用户空间目录不能是符号链接。")
    candidates = [root / DEFAULT_DB_NAME]
    if users.exists():
        candidates.extend(user / DEFAULT_DB_NAME for user in sorted(users.iterdir()) if user.is_dir())
    return [path for path in candidates if path.exists() or path.is_symlink()]


def _backup(path, destination, plan):
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.close(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    # 调用方持有写锁，用独立只读连接包含尚在 WAL 中的已提交内容。
    with closing(_connect(path)) as source, closing(_connect(destination, "rw")) as saved:
        source.backup(saved)
        _check_integrity(saved, destination)
        if _inspect(saved, destination) != plan:
            raise RuntimeError(f"{path} 备份结构不一致。")


def restore(root: Path, directory: Path) -> None:
    """仅供停服中的本次升级回滚，按清单恢复，不覆盖原本已是 v18 的库。"""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest["root"] != str(root):
        raise ValueError("备份与目标业务目录不一致。")
    targets = []
    for name, version in manifest["databases"].items():
        path, saved = root / name, directory / name
        if (not path.is_relative_to(root) or not saved.is_relative_to(directory)
                or path.resolve() != path or saved.resolve() != saved):
            raise ValueError("备份的数据库路径无效。")
        with closing(_connect(saved)) as source, closing(_connect(path)) as current:
            _check_integrity(source, saved)
            plan = _inspect(source, saved)
            if not plan or plan[0] != version:
                raise ValueError(f"{saved} 备份版本不匹配。")
            if _inspect(current, path) == plan:
                continue
            if current.execute("PRAGMA user_version").fetchone()[0] != 18:
                raise ValueError(f"{path} 当前版本与回滚目标不一致。")
        targets.append((path, saved, plan))
    for path, saved, plan in targets:
        with closing(_connect(saved)) as source, closing(_connect(path, "rw")) as target:
            source.backup(target)
            _check_integrity(target, path)
            if _inspect(target, path) != plan:
                raise RuntimeError(f"恢复后结构不一致：{path}")
    print(f"已恢复 {len(targets)} 个业务库。")


def migrate(root: Path, *, database: Path | None = None, backup_dir: Path | None = None,
            check=False, expected_version: int | None = None) -> Path | None:
    """先预检全部库，再锁定、备份和校验全部待升级库，最后逐库提交。"""
    if SCHEMA_VERSION != 18:
        raise RuntimeError("请使用 v18 对应版本的迁移程序。")
    root = root.resolve()
    paths = [database.parent.resolve() / database.name] if database else _paths(root)
    plans = {}
    for path in paths:
        if not path.is_file() or path.resolve() != path or not path.is_relative_to(root):
            raise ValueError(f"业务库不存在或路径无效：{path}")
        with closing(_connect(path)) as conn:
            plan = _inspect(conn, path)
            if expected_version and (not plan or plan[0] != expected_version):
                raise ValueError(f"只允许升级结构完整的 v{expected_version} 数据库。")
            if plan:
                plans[path] = plan
    print(f"检查了 {len(paths)} 个业务库，需迁移 {len(plans)} 个。", flush=True)
    if check or not plans:
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    directory = (backup_dir or root / "backups" / f"schema-v18-{stamp}").absolute()
    if directory.resolve() != directory:
        raise ValueError("备份路径不能经过符号链接。")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(f"迁移前完整备份目录：{directory}", flush=True)
    manifest = directory / "manifest.json"
    try:
        with ExitStack() as stack:
            writers = {}
            for path, plan in plans.items():
                writer = stack.enter_context(closing(_connect(path, "rw")))
                writer.execute("PRAGMA foreign_keys = ON")
                writer.execute("BEGIN IMMEDIATE")
                if _inspect(writer, path) != plan:
                    raise RuntimeError(f"预检后数据库结构发生变化：{path}")
                writers[path] = writer
                _backup(path, directory / path.relative_to(root), plan)
            record = {"root": str(root), "databases": {str(p.relative_to(root)): plan[0] for p, plan in plans.items()}}
            temporary = directory / "manifest.tmp"
            temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(manifest)
            for path, writer in writers.items():
                _upgrade(writer, plans[path])
                _check_integrity(writer, path)
            for writer in writers.values():
                writer.commit()
    except BaseException:
        if manifest.exists():
            restore(root, directory)
        raise
    print(f"已将 {len(plans)} 个业务库升级到 v18。")
    return directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("database", nargs="?", type=Path, help="单个业务数据库")
    scope.add_argument("--app-dir", type=Path, help="业务根目录，含管理员及普通用户空间")
    parser.add_argument("--backup-dir", type=Path, help="指定尚不存在的本次备份目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读检查版本及结构")
    mode.add_argument("--restore", type=Path, help="停服回滚本次迁移，参数为本次备份目录")
    args = parser.parse_args()
    if args.restore:
        if not args.app_dir or args.backup_dir:
            parser.error("回滚须指定 --app-dir 和 --restore")
        restore(args.app_dir.resolve(), args.restore.resolve())
    else:
        migrate(args.app_dir or args.database.parent, database=args.database, backup_dir=args.backup_dir, check=args.check)


if __name__ == "__main__":
    main()
