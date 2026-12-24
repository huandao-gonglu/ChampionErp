"""个人空间的 Ozon 佣金原表、已确认的类型映射和目标店铺分档修正。"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3


class OzonCommissionStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            with conn:
                conn.execute("CREATE TABLE IF NOT EXISTS versions (sha TEXT PRIMARY KEY, workbook BLOB NOT NULL)")
                conn.execute("""CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, data TEXT NOT NULL)""")
                yield conn
        finally:
            conn.close()

    def read(self):
        if self.path.exists():
            with self._connect() as conn:
                row = conn.execute("SELECT revision, data FROM settings WHERE id=1").fetchone()
                if row:
                    return row[0], json.loads(row[1])
        return 0, {"active": {}, "mappings": [], "corrections": []}

    def workbook(self, sha: str) -> bytes:
        with self._connect() as conn:
            row = conn.execute("SELECT workbook FROM versions WHERE sha=?", (sha,)).fetchone()
        if not row:
            raise ValueError("本地佣金表版本丢失，请重新更新或导入")
        return row[0]

    def save(self, expected: int, state: dict, workbook: bytes | None = None) -> int:
        # 只在提交已校验的数据时持有短写锁，下载、工作簿解析和模型请求均在事务外进行。
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT revision FROM settings WHERE id=1").fetchone()
            if (row[0] if row else 0) != expected:
                raise ValueError("佣金资料已被其他操作修改，请重新读取后再保存")
            if workbook is not None:
                conn.execute("INSERT OR REPLACE INTO versions VALUES (?, ?)", (state["active"]["version"], workbook))
            conn.execute("INSERT OR REPLACE INTO settings VALUES (1, ?, ?)",
                         (expected + 1, json.dumps(state, ensure_ascii=False)))
        return expected + 1


__all__ = ["OzonCommissionStore"]
