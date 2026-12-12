"""选品退役的离线升级，覆盖旧库备份、跨空间失败及版本回滚。"""
from contextlib import closing
import sqlite3

import pytest

from erp_web.db import ErpDatabase, _SCHEMA_SQL, _current_schema_signature, _schema_signature
from scripts import migrate_research_v18 as migration


def old_database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(migration.V17_SCHEMA_SQL)
        conn.execute("PRAGMA user_version = 17")
        conn.execute("INSERT INTO research_runs(run_id, status) VALUES ('run','completed')")
        conn.execute("INSERT INTO research_candidates(run_id, data_json) VALUES ('run','历史候选')")
        conn.execute("INSERT INTO products(product_id,title,created_at,updated_at) VALUES ('p','商品','a','b')")
        conn.execute("INSERT INTO platform_drafts(draft_id,product_id,platform,created_at,updated_at) VALUES ('d','p','ozon','a','b')")
        conn.commit()
    return path


def assert_old(path):
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 17
        assert conn.execute("SELECT data_json FROM research_candidates JOIN research_runs USING(run_id)").fetchall() == [('历史候选',)]
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_batch_migration_previews_backs_up_and_restores_only_changed_spaces(tmp_path):
    root = old_database(tmp_path / "erp.sqlite3")
    user = old_database(tmp_path / "users/a/erp.sqlite3")
    untouched = tmp_path / "users/b/erp.sqlite3"
    ErpDatabase(untouched)
    (tmp_path / "accounts.sqlite3").write_bytes(b"accounts")
    (tmp_path / "users/c").mkdir()
    with pytest.raises(RuntimeError, match="migrate_research_v18"):
        ErpDatabase(root)
    assert migration.migrate(tmp_path, check=True) is None
    assert not (tmp_path / "backups").exists()
    assert_old(root)
    with closing(sqlite3.connect(user)) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("INSERT INTO research_runs(run_id) VALUES ('wal')")
        live.commit()
        directory = migration.migrate(tmp_path)
    assert directory.stat().st_mode & 0o777 == 0o700
    for path in (root, user):
        saved = directory / path.relative_to(tmp_path)
        assert saved.stat().st_mode & 0o777 == 0o600
        assert_old(saved)
        database = ErpDatabase(path)
        with database._connect() as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 18
            assert _schema_signature(conn) == _current_schema_signature()
            assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE '%research%'").fetchone()[0] == 0
            assert conn.execute("SELECT title FROM products JOIN platform_drafts USING(product_id)").fetchone()[0] == "商品"
    assert migration.migrate(tmp_path) is None
    assert not (directory / "users/b/erp.sqlite3").exists()
    assert not (tmp_path / "users/c/erp.sqlite3").exists()
    assert (tmp_path / "accounts.sqlite3").read_bytes() == b"accounts"
    migration.restore(tmp_path, directory)
    assert_old(root)
    assert_old(user)
    ErpDatabase(untouched)
    with closing(sqlite3.connect(user)) as conn:
        assert conn.execute("SELECT count(*) FROM research_runs").fetchone()[0] == 2


def test_intermediate_v17_without_research_objects_gets_version_and_backup(tmp_path):
    path = tmp_path / "erp.sqlite3"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(_SCHEMA_SQL)
        conn.execute("PRAGMA user_version=17")
    directory = migration.migrate(tmp_path)
    with closing(sqlite3.connect(directory / path.name)) as saved:
        assert saved.execute("PRAGMA user_version").fetchone()[0] == 17
    ErpDatabase(path)


@pytest.mark.parametrize("change", [
    "DROP INDEX idx_research_candidates_run",
    "CREATE TABLE unexpected (id INTEGER)",
    "ALTER TABLE research_runs ADD COLUMN extra TEXT",
    "PRAGMA user_version=19",
])
def test_unknown_schema_stops_entire_batch_before_writing(tmp_path, change):
    root = old_database(tmp_path / "erp.sqlite3")
    other = old_database(tmp_path / "users/a/erp.sqlite3")
    with closing(sqlite3.connect(other)) as conn:
        conn.execute(change)
    before = [p.read_bytes() for p in (root, other)]
    with pytest.raises(ValueError, match="结构完整"):
        migration.migrate(tmp_path)
    assert before == [p.read_bytes() for p in (root, other)]
    assert not (tmp_path / "backups").exists()


def test_failed_second_commit_restores_first_database(tmp_path, monkeypatch):
    root = old_database(tmp_path / "erp.sqlite3")
    other = old_database(tmp_path / "users/a/erp.sqlite3")
    original = migration._connect

    class FailedCommit(sqlite3.Connection):
        def commit(self):
            raise sqlite3.OperationalError("模拟提交失败")

    def connect(path, mode="ro"):
        if path == other and mode == "rw":
            return sqlite3.connect(path, factory=FailedCommit)
        return original(path, mode)

    monkeypatch.setattr(migration, "_connect", connect)
    with pytest.raises(sqlite3.OperationalError, match="模拟提交失败"):
        migration.migrate(tmp_path)
    assert_old(root)
    assert_old(other)


def test_v18_rejects_missing_projection_instead_of_repairing_at_startup(tmp_path):
    path = tmp_path / "erp.sqlite3"
    ErpDatabase(path)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("ALTER TABLE products DROP COLUMN in_library")
    with pytest.raises(RuntimeError, match="定义不一致"):
        ErpDatabase(path)
    with pytest.raises(ValueError, match="结构完整"):
        migration.migrate(tmp_path)
