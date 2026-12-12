from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from erp_web import db as erp_db
from erp_web.db import ErpDatabase
from erp_web.services.pricing_service import pricing_calculation_fingerprint

_SCHEMA_REJECTION_MESSAGE = "仅接受真正空库或结构完整的当前 schema"


def _database_files_snapshot(db_path: Path) -> dict[str, bytes | None]:
    snapshot: dict[str, bytes | None] = {}
    for suffix in ("", "-wal", "-shm"):
        path = Path(f"{db_path}{suffix}")
        snapshot[suffix] = path.read_bytes() if path.exists() else None
    return snapshot


def sample_product(
    title: str = "Imported title", source_url: str = "https://example.com/item"
) -> dict:
    return {
        "product_id": "",
        "name": title,
        "brand": "BrandX",
        "model": "ModelY",
        "weight_kg": "0.5",
        "source": {
            "source_url": source_url,
            "source_platform": "1688",
            "title": title,
            "price": "12.34",
            "currency": "CNY",
            "dimensions": {"length_cm": "10", "width_cm": "8", "height_cm": "3"},
            "weight_kg": "0.5",
            "image_pool": [
                {
                    "id": "img_1",
                    "url": "https://example.com/1.jpg",
                    "preview_url": "https://example.com/1.jpg",
                    "origin": "1688",
                    "usage": "main",
                    "platforms": ["mercadolibre"],
                    "is_main": True,
                    "selected": True,
                    "order": 0,
                    "width": 1500,
                    "height": 1500,
                    "size_label": "1500 x 1500",
                }
            ],
        },
        "drafts": {
            "mercadolibre": {
                "enabled": True,
                "title": "Global title",
                "description": "Global description",
                "category_id": "CBT123",
                "attributes": {"BRAND": "BrandX"},
                "target_sites": [
                    {
                        "platform": "mercadolibre",
                        "site": "CBT",
                        "language": "en-US",
                        "listing_currency": "USD",
                        "sites_to_sell": [
                            {"site_id": "MLM", "logistic_type": "remote"}
                        ],
                    }
                ],
                "pricing": {
                    "targets": {
                        "mercadolibre:cbt": {
                            "listing_currency": "USD",
                            "applied_price": {"amount": "19.99", "currency": "USD"},
                        }
                    }
                },
                "status": "copy_ready",
            }
        },
    }


class ErpDbTests(unittest.TestCase):
    def _db(self, app_dir: Path) -> ErpDatabase:
        return ErpDatabase(app_dir / erp_db.DEFAULT_DB_NAME)

    def test_legacy_draft_price_and_currency_are_read_as_stale_v2_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            product_id = db.upsert_product_model(sample_product())
            draft_id = db.list_draft_records(scope="all")[0]["draft_id"]
            with db._connect() as conn:
                row = conn.execute(
                    "SELECT draft_json FROM platform_drafts WHERE draft_id = ?",
                    (draft_id,),
                ).fetchone()
                legacy = json.loads(row[0])
                legacy["price"] = "1999.90"
                legacy["currency"] = "RUB"
                legacy["pricing"] = {
                    "targets": {
                        "mercadolibre:cbt": {
                            "applied_price": 1999.90,
                            "currency": "RUB",
                        }
                    }
                }
                conn.execute(
                    "UPDATE platform_drafts SET draft_json = ? WHERE draft_id = ?",
                    (json.dumps(legacy), draft_id),
                )
                conn.commit()

            loaded = db.load_draft_model(draft_id)

            self.assertNotIn("price", loaded)
            self.assertNotIn("currency", loaded)
            target = loaded["pricing"]["targets"]["mercadolibre:cbt"]
            self.assertNotIn("applied_price", target)
            self.assertEqual(target["stale_reason"], "legacy_pricing_contract")

    @staticmethod
    def _create_v4_draft_table(
        conn: sqlite3.Connection,
        table: str,
    ) -> None:
        if table not in {"platform_drafts", "platform_drafts_v4"}:
            raise ValueError(table)
        conn.execute(
            f"""
            CREATE TABLE "{table}" (
                draft_id TEXT PRIMARY KEY,
                product_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                site TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'claimed',
                title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                category_id TEXT NOT NULL DEFAULT '',
                category_path TEXT NOT NULL DEFAULT '',
                attributes_json TEXT NOT NULL DEFAULT '{{}}',
                price_json TEXT NOT NULL DEFAULT '{{}}',
                draft_json TEXT NOT NULL DEFAULT '{{}}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

    @staticmethod
    def _insert_v4_draft(
        conn: sqlite3.Connection,
        table: str,
        *,
        draft_id: str,
        product_id: str,
    ) -> None:
        if table not in {"platform_drafts", "platform_drafts_v4"}:
            raise ValueError(table)
        conn.execute(
            f"""
            INSERT INTO "{table}" VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                draft_id,
                product_id,
                "mercadolibre",
                "MLM",
                "copy_ready",
                "迁移草稿",
                "迁移描述",
                "MLM-LEGACY",
                "Root / Legacy",
                json.dumps({"BRAND": "Legacy"}),
                json.dumps({"price": "20"}),
                json.dumps({"bullets": ["A"]}),
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
            ),
        )

    def test_constructor_creates_required_tables_and_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)

            db = self._db(app_dir)

            self.assertTrue(db.db_path.exists())
            conn = sqlite3.connect(db.db_path)
            try:
                table_names = {
                    row[0]
                    for row in conn.execute(
                        """
                        SELECT name FROM sqlite_master
                        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                        """
                    )
                }
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(set(erp_db.REQUIRED_TABLES), table_names)
            self.assertNotIn("ai_" + "sessions", table_names)
            self.assertIn("pydantic_message_histories", table_names)
            self.assertEqual(version, erp_db.SCHEMA_VERSION)
            if os.name != "nt":
                self.assertEqual(
                    db.db_path.stat().st_mode & 0o777,
                    0o600,
                )
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(f"{db.db_path}{suffix}")
                    if sidecar.exists():
                        self.assertEqual(
                            sidecar.stat().st_mode & 0o777,
                            0o600,
                        )

    def test_complete_current_schema_reopens_successfully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            product_id = self._db(app_dir).upsert_product_model(sample_product())

            reopened = self._db(app_dir)
            self._db(app_dir)

            self.assertEqual(
                reopened.load_product_model(product_id)["product_id"],
                product_id,
            )

    def test_conversation_title_and_id_filter_before_paging(self) -> None:
        from erp_web.stores.conversation_titles import ConversationTitles
        with tempfile.TemporaryDirectory() as tmp:
            database = self._db(Path(tmp))
            titles = ConversationTitles(Path(tmp) / "titles.db")
            for i in range(105):
                key = f"conversation_global_chat_{i:03}"
                database.replace_pydantic_message_history(key, b"[]", now="2026-08-14T00:00:00Z")
            titles.rename("conversation_global_chat_000", "采购对账")
            matches = titles.matching_ids("采购")
            result = database.list_pydantic_message_histories(1, chats_only=True, query="采购", title_matches=matches)
            self.assertEqual(result[0]["conversation_id"], "conversation_global_chat_000")
            self.assertEqual(database.list_pydantic_message_histories(1, offset=100)[0]["conversation_id"], "conversation_global_chat_004")
            self.assertEqual(database.list_pydantic_message_histories(1, query="CHAT_000"), result)
            pinned = {"conversation_global_chat_000", "conversation_global_chat_002"}
            self.assertEqual(database.list_pydantic_message_histories(
                1, chats_only=True, pinned_ids=pinned, pinned_only=True, offset=1,
            ), result)
            self.assertFalse(database.list_pydantic_message_histories(
                1, chats_only=True, pinned_ids=pinned, pinned_only=True, query="CHAT_004",
            ))

    def test_pydantic_message_history_crud_preserves_created_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            database = self._db(Path(tmp))

            created = database.replace_pydantic_message_history(
                "conversation-1",
                b"[]",
                now="2026-08-14T00:00:00Z",
            )
            updated = database.replace_pydantic_message_history(
                "conversation-1",
                b"[{}]",
                now="2026-08-14T00:01:00Z",
            )

            self.assertEqual(created["messages_json"], b"[]")
            self.assertEqual(updated["messages_json"], b"[{}]")
            self.assertEqual(updated["created_at"], created["created_at"])
            self.assertEqual(
                database.get_pydantic_message_history("conversation-1"),
                updated,
            )
            self.assertEqual(
                database.list_pydantic_message_histories(),
                [
                    {
                        "conversation_id": "conversation-1",
                        "created_at": "2026-08-14T00:00:00Z",
                        "updated_at": "2026-08-14T00:01:00Z",
                    }
                ],
            )
            self.assertTrue(database.delete_pydantic_message_history("conversation-1"))
            self.assertIsNone(database.get_pydantic_message_history("conversation-1"))

    def test_current_schema_without_required_index_is_rejected(
        self,
    ) -> None:
        for index_name in (
            "idx_products_updated_at",
            "idx_publish_jobs_idempotency_key",
            "idx_pydantic_message_histories_updated",
            "idx_ai_chat_inbox_pending",
        ):
            with self.subTest(index_name=index_name):
                with tempfile.TemporaryDirectory() as tmp:
                    app_dir = Path(tmp)
                    database = self._db(app_dir)
                    with database._connect() as conn:
                        conn.execute(f'DROP INDEX "{index_name}"')
                        conn.commit()

                    with self.assertRaisesRegex(
                        RuntimeError,
                        _SCHEMA_REJECTION_MESSAGE,
                    ):
                        self._db(app_dir)

    def test_every_previous_schema_version_is_rejected_without_migration(
        self,
    ) -> None:
        for unsupported_version in range(erp_db.SCHEMA_VERSION):
            with self.subTest(version=unsupported_version):
                with tempfile.TemporaryDirectory() as tmp:
                    app_dir = Path(tmp)
                    database = self._db(app_dir)
                    product_id = database.upsert_product_model(sample_product())
                    conn = sqlite3.connect(database.db_path)
                    try:
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                        conn.execute("PRAGMA journal_mode = DELETE")
                        conn.execute(f"PRAGMA user_version = {unsupported_version}")
                        conn.commit()
                    finally:
                        conn.close()
                    before = _database_files_snapshot(database.db_path)

                    with self.assertRaisesRegex(
                        RuntimeError,
                        _SCHEMA_REJECTION_MESSAGE,
                    ):
                        self._db(app_dir)

                    self.assertEqual(
                        _database_files_snapshot(database.db_path),
                        before,
                    )
                    conn = sqlite3.connect(
                        f"{database.db_path.resolve().as_uri()}?mode=ro",
                        uri=True,
                    )
                    try:
                        version = conn.execute("PRAGMA user_version").fetchone()[0]
                        stored_id = conn.execute(
                            "SELECT product_id FROM products WHERE product_id = ?",
                            (product_id,),
                        ).fetchone()[0]
                    finally:
                        conn.close()
                    self.assertEqual(version, unsupported_version)
                    self.assertEqual(stored_id, product_id)

    def test_current_version_with_missing_column_is_rejected_without_mutation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            database = self._db(app_dir)
            conn = sqlite3.connect(database.db_path)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode = DELETE")
                conn.execute("ALTER TABLE store_auth DROP COLUMN auth_status")
                conn.commit()
            finally:
                conn.close()
            before = _database_files_snapshot(database.db_path)

            with self.assertRaisesRegex(RuntimeError, _SCHEMA_REJECTION_MESSAGE):
                self._db(app_dir)

            self.assertEqual(_database_files_snapshot(database.db_path), before)

    def test_nonempty_v0_view_database_is_not_treated_as_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            db_path = app_dir / erp_db.DEFAULT_DB_NAME
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("CREATE VIEW legacy_view AS SELECT 1 AS value")
                conn.execute("PRAGMA journal_mode = DELETE")
                conn.commit()
            finally:
                conn.close()
            before = _database_files_snapshot(db_path)

            with self.assertRaisesRegex(RuntimeError, _SCHEMA_REJECTION_MESSAGE):
                self._db(app_dir)

            self.assertEqual(_database_files_snapshot(db_path), before)
            conn = sqlite3.connect(
                f"{db_path.resolve().as_uri()}?mode=ro",
                uri=True,
            )
            try:
                objects = conn.execute(
                    "SELECT type, name FROM sqlite_master WHERE name = 'legacy_view'"
                ).fetchall()
            finally:
                conn.close()
            self.assertEqual(objects, [("view", "legacy_view")])

    def test_future_schema_is_rejected_without_any_file_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            db_path = app_dir / erp_db.DEFAULT_DB_NAME
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("CREATE TABLE future_sentinel (value TEXT NOT NULL)")
                conn.execute("INSERT INTO future_sentinel VALUES ('preserve-me')")
                conn.execute(f"PRAGMA user_version = {erp_db.SCHEMA_VERSION + 1}")
                conn.execute("PRAGMA journal_mode = DELETE")
                conn.commit()
            finally:
                conn.close()
            before = hashlib.sha256(db_path.read_bytes()).hexdigest()
            sidecars_before = {
                suffix: Path(f"{db_path}{suffix}").exists()
                for suffix in ("-wal", "-shm")
            }

            with self.assertRaisesRegex(
                RuntimeError,
                _SCHEMA_REJECTION_MESSAGE,
            ):
                self._db(app_dir)

            after = hashlib.sha256(db_path.read_bytes()).hexdigest()
            conn = sqlite3.connect(
                f"{db_path.resolve().as_uri()}?mode=ro",
                uri=True,
            )
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                value = conn.execute("SELECT value FROM future_sentinel").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(after, before)
            self.assertEqual(version, erp_db.SCHEMA_VERSION + 1)
            self.assertEqual(journal_mode, "delete")
            self.assertEqual(value, "preserve-me")
            self.assertEqual(
                {
                    suffix: Path(f"{db_path}{suffix}").exists()
                    for suffix in ("-wal", "-shm")
                },
                sidecars_before,
            )

    def test_unknown_schema_version_is_rejected_without_data_loss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            db_path = app_dir / erp_db.DEFAULT_DB_NAME
            conn = sqlite3.connect(db_path)
            try:
                # 旧世代残留：老结构表 + 已废弃表，user_version=0。
                conn.execute("CREATE TABLE products (legacy_only TEXT)")
                conn.execute("INSERT INTO products (legacy_only) VALUES ('x')")
                conn.execute("CREATE TABLE category_cache (k TEXT)")
                conn.execute("CREATE TABLE draft_id_aliases (legacy_draft_id TEXT)")
                conn.commit()
            finally:
                conn.close()

            with self.assertRaisesRegex(
                RuntimeError,
                _SCHEMA_REJECTION_MESSAGE,
            ):
                self._db(app_dir)

            conn = sqlite3.connect(db_path)
            try:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(products)")
                }
                count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
            finally:
                conn.close()
            self.assertIn("category_cache", tables)
            self.assertIn("draft_id_aliases", tables)
            self.assertEqual(version, 0)
            self.assertEqual(columns, {"legacy_only"})
            self.assertEqual(count, 1)

    def test_current_version_with_half_migration_table_is_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            database = self._db(app_dir)
            product_id = database.upsert_product_model(sample_product())
            db_path = app_dir / erp_db.DEFAULT_DB_NAME
            conn = sqlite3.connect(db_path)
            try:
                self._create_v4_draft_table(
                    conn,
                    "platform_drafts_v4",
                )
                self._insert_v4_draft(
                    conn,
                    "platform_drafts_v4",
                    draft_id="d_backup",
                    product_id=product_id,
                )
                conn.commit()
            finally:
                conn.close()

            with self.assertRaisesRegex(
                RuntimeError,
                _SCHEMA_REJECTION_MESSAGE,
            ):
                self._db(app_dir)

            conn = sqlite3.connect(
                f"{db_path.resolve().as_uri()}?mode=ro",
                uri=True,
            )
            try:
                tables = {
                    row[0]
                    for row in conn.execute(
                        """
                        SELECT name FROM sqlite_master
                        WHERE type = 'table'
                        """
                    )
                }
                backup_count = conn.execute(
                    "SELECT COUNT(*) FROM platform_drafts_v4"
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertIn("platform_drafts_v4", tables)
            self.assertEqual(backup_count, 1)

    def test_upsert_product_model_writes_product_drafts_and_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            db = self._db(app_dir)
            product = sample_product()

            product_id = db.upsert_product_model(product)

            loaded = db.load_product_model(product_id)
            self.assertEqual(loaded["name"], "Imported title")
            self.assertEqual(loaded["drafts"]["mercadolibre"]["title"], "Global title")
            records = db.list_product_records()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["product_id"], product_id)
            conn = sqlite3.connect(app_dir / erp_db.DEFAULT_DB_NAME)
            try:
                draft_count = conn.execute(
                    "SELECT COUNT(*) FROM platform_drafts"
                ).fetchone()[0]
                media_count = conn.execute(
                    "SELECT COUNT(*) FROM media_assets"
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(draft_count, 1)
            self.assertEqual(media_count, 1)

    def test_draft_publish_states_distinguish_publishing_failed_and_published(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            product_id = db.upsert_product_model(sample_product())
            unclaimed_product = sample_product()
            unclaimed_product["product_id"] = "unclaimed-product"
            unclaimed_product["name"] = "Unclaimed product"
            unclaimed_product["drafts"] = {}
            unclaimed_id = db.upsert_product_model(unclaimed_product)

            draft_id = db.list_draft_records(scope="all")[0]["draft_id"]
            sibling_id = db.upsert_draft_model(product_id, "mercadolibre", {"title": "另一份草稿"})
            yandex_draft_id = db.upsert_draft_model(product_id, "yandex", {"title": "Yandex 草稿"})
            original = db.load_draft_model(draft_id)

            # 采集箱列表应准确聚合未推草稿与已推草稿状态
            library_before = {row["product_id"]: row for row in db.list_product_records(list_only=True)}
            self.assertEqual(library_before[unclaimed_id]["library_stage"], "unclaimed")
            self.assertEqual(library_before[unclaimed_id]["draft_count"], 0)
            self.assertEqual(library_before[product_id]["library_stage"], "claimed")
            self.assertEqual(library_before[product_id]["draft_count"], 3)
            self.assertIn("mercadolibre", library_before[product_id]["platforms"])
            self.assertIn("yandex", library_before[product_id]["platforms"])
            self.assertEqual(library_before[product_id]["published_platforms"], [])

            state = {
                "job_id": "submitted-job",
                "idempotency_key": "test:submitted-job",
                "status": "queued",
                "draft_id": draft_id,
                "product": {"product_id": product_id},
                "platforms": {"mercadolibre": {"status": "queued", "draft_id": draft_id}},
            }
            self.assertEqual(db.list_draft_records(scope="published"), [])
            db.create_publish_job(state)

            # 1. 发布中（queued / running / pending_confirmation）归类为 publishing，而非 published
            for status in ("queued", "running", "pending_confirmation"):
                with self.subTest(publishing_status=status):
                    state["status"] = status
                    state["platforms"]["mercadolibre"]["status"] = status
                    db.save_publish_job(state)
                    reopened = self._db(Path(tmp))
                    self.assertEqual([row["draft_id"] for row in reopened.list_draft_rows("publishing")], [draft_id])
                    self.assertEqual(reopened.list_draft_rows("published"), [])
                    self.assertEqual(reopened.list_draft_rows("publish_failed"), [])
                    row = reopened.list_draft_rows("publishing")[0]
                    self.assertEqual(row["publish_state"], "publishing")
                    self.assertEqual(row["publish_status"], status)

            # 2. 发布失败（failed / partial / outcome_unknown / needs_attention / interrupted）归类为 publish_failed
            for status in ("failed", "partial", "outcome_unknown", "needs_attention", "interrupted"):
                with self.subTest(failed_status=status):
                    state["status"] = "completed" if status in {"failed", "partial"} else status
                    state["platforms"]["mercadolibre"]["status"] = status
                    db.save_publish_job(state)
                    reopened = self._db(Path(tmp))
                    self.assertEqual([row["draft_id"] for row in reopened.list_draft_rows("publish_failed")], [draft_id])
                    self.assertEqual(reopened.list_draft_rows("published"), [])
                    self.assertEqual(reopened.list_draft_rows("publishing"), [])
                    row = reopened.list_draft_rows("publish_failed")[0]
                    self.assertEqual(row["publish_state"], "publish_failed")
                    self.assertEqual(row["status"], status)

            # 3. 确认发布成功（success）才归类为 published，并同步更新采集箱已发布平台
            state["status"] = "completed"
            state["platforms"]["mercadolibre"]["status"] = "success"
            db.save_publish_job(state)
            reopened = self._db(Path(tmp))
            self.assertEqual([row["draft_id"] for row in reopened.list_draft_rows("published")], [draft_id])
            self.assertEqual(reopened.list_draft_rows("published")[0]["publish_state"], "published")
            self.assertEqual([row["draft_id"] for row in reopened.list_draft_rows("unpublished")], [yandex_draft_id, sibling_id])
            self.assertEqual([row["draft_id"] for row in reopened.list_draft_rows("active", 1)], [yandex_draft_id])

            # 4. 多平台合批任务（顶层 draft_id 为空，真实 draft_id 在 platforms 中）也能正确识别
            multi_state = {
                "job_id": "multi-platform-job",
                "idempotency_key": "test:multi-platform-job",
                "status": "completed",
                "draft_id": "",
                "product": {"product_id": product_id},
                "platforms": {
                    "yandex": {"status": "success", "draft_id": yandex_draft_id},
                    "ozon": {"status": "failed", "draft_id": sibling_id},
                },
            }
            db.create_publish_job(multi_state)
            reopened = self._db(Path(tmp))
            self.assertEqual(
                {row["draft_id"] for row in reopened.list_draft_rows("published")},
                {draft_id, yandex_draft_id},
            )
            self.assertEqual(
                [row["draft_id"] for row in reopened.list_draft_rows("publish_failed")],
                [sibling_id],
            )
            library_after = {row["product_id"]: row for row in reopened.list_product_records(list_only=True)}
            self.assertEqual(library_after[product_id]["library_stage"], "published")
            self.assertEqual(library_after[product_id]["published_count"], 2)
            self.assertEqual(library_after[product_id]["failed_count"], 1)
            self.assertEqual(set(library_after[product_id]["published_platforms"]), {"mercadolibre", "yandex"})

            # 5. 发布成功后编辑标题，仍保留在已发布集合
            db.upsert_draft_model(product_id, "mercadolibre", {**original, "title": "提交后修改"})
            published_by_id = {row["draft_id"]: row for row in db.list_draft_records(scope="published")}
            self.assertEqual(published_by_id[draft_id]["title"], "提交后修改")

            # 6. 发布中的草稿受删除保护，ProductStore.delete_draft_from_index 必须拦截
            from erp_web.stores.product_store import ProductStore

            store = ProductStore(db)
            publishing_draft_id = db.upsert_draft_model(product_id, "ozon", {"title": "正在发布的草稿"})
            db.create_publish_job({
                "job_id": "running-ozon-job",
                "idempotency_key": "test:running-ozon-job",
                "status": "running",
                "draft_id": publishing_draft_id,
                "product": {"product_id": product_id},
                "platforms": {"ozon": {"status": "running", "draft_id": publishing_draft_id}},
            })
            blocked = store.delete_draft_from_index(publishing_draft_id)
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["blockedIds"], [publishing_draft_id])
            self.assertTrue(bool(db.load_draft_model(publishing_draft_id)))

            # 7. 删除所有已发布草稿后，采集箱仍记住历史已发布平台；重推同平台时 SKU 自动避让历史已发布 SKU
            db.save_publish_job({**state, "terminal_results_persisted": True})
            sku_history_job = {
                "job_id": "sku-history-job",
                "idempotency_key": "test:sku-history-job",
                "status": "completed",
                "terminal_results_persisted": True,
                "draft_id": draft_id,
                "product": {
                    "product_id": product_id,
                    "drafts": {
                        "mercadolibre": {
                            "sku_items": [{"sku_id": "sku-1", "sku": "USED-SKU-001"}]
                        }
                    },
                },
                "platforms": {
                    "mercadolibre": {
                        "status": "success",
                        "draft_id": draft_id,
                        "result": {"sku_results": [{"sku": "USED-SKU-001", "status": "published"}]},
                    }
                },
            }
            _, created = db.create_publish_job(sku_history_job)
            self.assertTrue(created)
            for did in (draft_id, yandex_draft_id, sibling_id):
                db.delete_draft_model(did)
            library_after_delete = {row["product_id"]: row for row in db.list_product_records(list_only=True)}
            self.assertEqual(library_after_delete[product_id]["library_stage"], "published")
            self.assertIn("mercadolibre", library_after_delete[product_id]["published_platforms"])
            self.assertIn("yandex", library_after_delete[product_id]["published_platforms"])

            product_with_sku = db.load_product_model(product_id)
            product_with_sku["sku_items"] = [{"id": "sku-1", "master_sku": "USED-SKU-001", "active": True}]
            db.upsert_product_model(product_with_sku)
            recreated_id = db.upsert_draft_model(
                product_id,
                "mercadolibre",
                {"title": "删除后重建草稿", "sku_items": [{"sku_id": "sku-1", "selected": True}]},
            )
            recreated = db.load_draft_model(recreated_id)
            self.assertNotEqual(recreated["sku_items"][0]["sku"], "USED-SKU-001")
            self.assertTrue(recreated["sku_items"][0]["sku"].startswith("SKU-"))

    def test_iter_draft_records_reads_beyond_bounded_index_and_filters_afterward(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            product_rows: list[tuple[str, str, str, str, str]] = []
            draft_rows: list[tuple[str, str, str, str, str, str, str, str]] = []
            for index in range(520):
                product_id = f"product-{index:03d}"
                draft_id = f"draft-{index:03d}"
                timestamp = (start + timedelta(seconds=index)).isoformat()
                status = "published" if index >= 20 else "claimed"
                product_rows.append(
                    (product_id, f"Product {index:03d}", "{}", timestamp, timestamp)
                )
                draft_rows.append(
                    (
                        draft_id,
                        product_id,
                        "ozon",
                        "global",
                        status,
                        "{}",
                        timestamp,
                        timestamp,
                    )
                )
            with db._connect() as conn:
                conn.executemany(
                    """
                    INSERT INTO products (
                        product_id, title, product_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    product_rows,
                )
                conn.executemany(
                    """
                    INSERT INTO platform_drafts (
                        draft_id, product_id, platform, site, status,
                        draft_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    draft_rows,
                )
                conn.commit()

            all_records = list(db.iter_draft_records(scope="all", batch_size=73))
            active_records = list(db.iter_draft_records(scope="active", batch_size=17))

            self.assertEqual(len(all_records), 520)
            self.assertEqual(all_records[0]["draft_id"], "draft-519")
            self.assertEqual(all_records[-1]["draft_id"], "draft-000")
            self.assertEqual(len(db.list_draft_records(scope="all")), 500)
            self.assertEqual(
                [item["draft_id"] for item in active_records],
                [f"draft-{index:03d}" for index in reversed(range(20))],
            )
            self.assertEqual(
                [item["draft_id"] for item in db.list_draft_records(scope="active")],
                [item["draft_id"] for item in active_records],
            )

    def test_new_draft_ids_are_opaque_and_platform_comes_from_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            product_id = db.upsert_product_model(sample_product())

            draft_id = db.upsert_draft_model(
                product_id, "ozon", {"title": "Ozon", "status": "claimed"}
            )

            self.assertTrue(draft_id.startswith("d"))
            self.assertEqual(len(draft_id), 13)
            self.assertNotIn("ozon", draft_id)
            self.assertEqual(db.load_draft_model(draft_id)["platform"], "ozon")

    def test_new_drafts_for_same_product_receive_different_stable_skus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            product = sample_product()
            product["sku_items"] = [{"id": "single", "name": "默认规格", "active": True}]
            product_id = db.upsert_product_model(product)

            first_id = db.upsert_draft_model(
                product_id,
                "ozon",
                {"title": "First", "status": "claimed", "sku_items": [{"sku_id": "single", "selected": True}]},
            )
            second_id = db.upsert_draft_model(
                product_id,
                "ozon",
                {"title": "Second", "status": "claimed", "sku_items": [{"sku_id": "single", "selected": True}]},
            )
            first = db.load_draft_model(first_id)
            second = db.load_draft_model(second_id)

            self.assertNotEqual(first_id, second_id)
            self.assertNotEqual(first["sku_items"][0]["sku"], second["sku_items"][0]["sku"])
            self.assertTrue(first["sku_items"][0]["sku"].startswith("SKU-"))
            self.assertEqual(
                db.load_draft_model(first_id)["sku_items"][0]["sku"],
                first["sku_items"][0]["sku"],
            )

            db.upsert_draft_model(
                product_id,
                "ozon",
                {
                    "draft_id": first_id,
                    "title": "First updated",
                    "status": "claimed",
                    "sku_items": [{"sku_id": "single", "selected": True}],
                },
            )
            self.assertEqual(
                db.load_draft_model(first_id)["sku_items"][0]["sku"],
                first["sku_items"][0]["sku"],
            )

    def test_draft_persistence_rejects_non_canonical_root_fields(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            product_id = db.upsert_product_model(sample_product())

            with self.assertRaisesRegex(
                ValueError,
                "非 canonical 根字段",
            ):
                db.upsert_draft_model(
                    product_id,
                    "mercadolibre",
                    {
                        "sale_price": "29.90",
                        "future_draft_field": "drop-me",
                    },
                )
            with self.assertRaisesRegex(
                ValueError,
                "已删除的历史字段",
            ):
                db.upsert_draft_model(
                    product_id,
                    "mercadolibre",
                    {"barcode": "legacy-barcode"},
                )

            draft_id = db.upsert_draft_model(
                product_id,
                "mercadolibre",
                {
                    "pricing": {
                        "targets": {
                            "mercadolibre:cbt": {
                                "listing_currency": "USD",
                                "applied_price": {"amount": "29.90", "currency": "USD"},
                                "calculation_basis": {"listing_currency": "USD"},
                                "calculation_fingerprint": pricing_calculation_fingerprint(
                                    {"listing_currency": "USD"}
                                ),
                            }
                        }
                    },
                    "publish_status": "ready",
                    "target_sites": [
                        {
                            "platform": "mercadolibre",
                            "site": "CBT",
                            "category_id": "CBT-1",
                            "sites_to_sell": [
                                {"site_id": "MLM", "logistic_type": "remote"}
                            ],
                        }
                    ],
                },
            )

            loaded = db.load_draft_model(draft_id)
            self.assertEqual(
                loaded["pricing"]["targets"]["mercadolibre:cbt"]["applied_price"],
                {"amount": "29.90", "currency": "USD"},
            )
            self.assertEqual(loaded["publish_status"], "ready")
            target = loaded["target_sites"][0]
            self.assertEqual(target["category_id"], "CBT-1")
            with db._connect() as conn:
                stored = json.loads(
                    conn.execute(
                        """
                        SELECT draft_json FROM platform_drafts
                        WHERE draft_id = ?
                        """,
                        (draft_id,),
                    ).fetchone()["draft_json"]
                )
            self.assertNotIn("draft_id", stored)
            self.assertNotIn("product_id", stored)
            self.assertNotIn("platform", stored)
            self.assertNotIn("status", stored)

    def test_delete_product_model_cascades_drafts_and_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            db = self._db(app_dir)
            product_id = db.upsert_product_model(sample_product())

            deleted = db.delete_product_model(product_id)

            self.assertTrue(deleted)
            self.assertEqual(db.load_product_model(product_id), {})
            self.assertEqual(db.list_product_records(), [])
            conn = sqlite3.connect(app_dir / erp_db.DEFAULT_DB_NAME)
            try:
                draft_count = conn.execute(
                    "SELECT COUNT(*) FROM platform_drafts"
                ).fetchone()[0]
                media_count = conn.execute(
                    "SELECT COUNT(*) FROM media_assets"
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(draft_count, 0)
            self.assertEqual(media_count, 0)

    def test_delete_draft_model_removes_single_draft_without_product_or_media(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            db = self._db(app_dir)
            product_id = db.upsert_product_model(sample_product())
            draft_id = db.list_draft_records()[0]["draft_id"]

            deleted = db.delete_draft_model(draft_id)

            self.assertTrue(deleted)
            self.assertEqual(db.list_draft_records(), [])
            loaded = db.load_product_model(product_id)
            self.assertEqual(loaded["product_id"], product_id)
            self.assertNotIn("mercadolibre", loaded.get("drafts", {}))
            conn = sqlite3.connect(app_dir / erp_db.DEFAULT_DB_NAME)
            try:
                media_count = conn.execute(
                    "SELECT COUNT(*) FROM media_assets"
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(media_count, 1)

    def test_store_auth_roundtrip_and_preserve_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))

            db.update_store_auth(
                "mercadolibre",
                credentials={
                    "access_token": "tok-1",
                    "refresh_token": "ref-1",
                    "app_id": "app-1",
                },
                auth_status="测试成功",
                auth_detail={"shop_name": "Demo Shop", "auth_error_code": ""},
                checked_at="2026-07-26T00:00:00Z",
            )
            # 空值不得清掉已存秘密（merge 模式）。
            db.update_store_auth(
                "mercadolibre", credentials={"access_token": "", "app_id": "app-2"}
            )

            record = db.get_store_auth("mercadolibre")
            self.assertEqual(record["credentials"]["access_token"], "tok-1")
            self.assertEqual(record["credentials"]["app_id"], "app-2")
            self.assertEqual(record["auth_status"], "测试成功")
            self.assertEqual(record["auth_detail"]["shop_name"], "Demo Shop")
            self.assertEqual(record["checked_at"], "2026-07-26T00:00:00Z")

            # replace 模式：整体替换（用于成功换 token 后丢弃一次性 code_verifier）。
            db.update_store_auth(
                "mercadolibre",
                credentials={"access_token": "tok-2", "refresh_token": "ref-2"},
                replace_credentials=True,
            )
            replaced = db.get_store_auth("mercadolibre")["credentials"]
            self.assertEqual(
                replaced, {"access_token": "tok-2", "refresh_token": "ref-2"}
            )

    def test_publish_logs_insert_and_query_desc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            for index in range(3):
                db.insert_publish_log(
                    {
                        "job_id": f"job-{index}",
                        "platform": "mercadolibre",
                        "product_id": "p1",
                        "status": "published",
                        "error_message": "",
                        "response_body_path": f"/tmp/resp-{index}.json",
                    }
                )

            logs = db.list_publish_logs(limit=2)

            self.assertEqual(len(logs), 2)
            self.assertEqual(logs[0]["job_id"], "job-2")
            self.assertEqual(logs[1]["job_id"], "job-1")
            self.assertTrue(db.publish_log_exists("job-0", "mercadolibre"))
            self.assertFalse(db.publish_log_exists("job-0", "ozon"))
            self.assertFalse(db.publish_log_exists("missing", "mercadolibre"))

    def test_publish_terminal_log_insert_is_atomic_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            entry = {
                "job_id": "job-once",
                "platform": "mercadolibre",
                "product_id": "product-1",
                "draft_id": "draft-1",
                "status": "published",
            }
            results: list[int] = []
            errors: list[BaseException] = []
            barrier = threading.Barrier(2)

            def worker() -> None:
                try:
                    barrier.wait(timeout=5)
                    results.append(db.insert_publish_log_once(entry))
                except BaseException as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(
                sum(result > 0 for result in results),
                1,
            )
            logs = db.list_publish_logs()
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0]["job_id"], "job-once")

    def test_assign_upc_concurrent_threads_get_distinct_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            db.import_upcs(["725272000007", "725272000014"])
            results: list[str] = []
            errors: list[BaseException] = []
            barrier = threading.Barrier(2)

            def worker() -> None:
                try:
                    barrier.wait(timeout=5)
                    results.append(db.assign_upc("prod-1"))
                except BaseException as exc:  # noqa: BLE001 - surface in assertion
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)
            self.assertTrue(all(results))
            self.assertEqual(len(set(results)), 2, f"duplicate UPC assigned: {results}")
            self.assertEqual(db.upc_pool_stats(), {"total": 2, "free": 0, "used": 2})
            self.assertEqual(db.assign_upc("prod-2"), "")

    def test_assign_upc_and_product_save_roll_back_together(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            db.import_upcs(["725272000021"])
            product = sample_product()
            product["sku_items"] = [{"id": "single", "name": "默认规格", "active": True, "barcode": ""}]

            with mock.patch.object(
                db,
                "_upsert_product_model_in_connection",
                side_effect=RuntimeError("injected product save failure"),
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "injected product save failure",
                ):
                    db.assign_upcs_to_product_model(product)

            self.assertEqual(
                db.upc_pool_stats(),
                {"total": 1, "free": 1, "used": 0},
            )
            self.assertEqual(db.list_product_records(), [])

            assignments, product_id = db.assign_upcs_to_product_model(product)
            self.assertEqual(assignments, [{"sku_id": "single", "upc": "725272000021"}])
            saved = db.load_product_model(product_id)
            self.assertEqual(saved["sku_items"][0]["barcode"], "725272000021")
            self.assertTrue(
                all("upc" not in draft for draft in saved["drafts"].values())
            )
            self.assertEqual(
                db.upc_pool_stats(),
                {"total": 1, "free": 0, "used": 1},
            )

    def test_upc_pool_seeds_once_from_json_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            (app_dir / "upc_pool.json").write_text(
                json.dumps(
                    {
                        "values": ["100000000001", "100000000002"],
                        "used": ["100000000001"],
                    }
                ),
                encoding="utf-8",
            )

            db = self._db(app_dir)

            self.assertEqual(db.upc_pool_stats(), {"total": 2, "free": 1, "used": 1})
            self.assertEqual(db.assign_upc("prod-1"), "100000000002")
            # 已导入过则不再重复 seed。
            db._maybe_seed_upc_pool()
            self.assertEqual(db.upc_pool_stats(), {"total": 2, "free": 0, "used": 2})

    def test_publish_jobs_roundtrip_and_pending_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            running = {
                "job_id": "job-running",
                "idempotency_key": "test:job-running",
                "status": "running",
                "draft_id": "draft-running",
                "created_at": "2026-07-26 09:00:00",
                "updated_at": "2026-07-26 09:00:01",
                "product": {"product_id": "p1"},
                "platforms": {
                    "mercadolibre": {
                        "status": "running",
                        "stage": "publishing",
                        "attempts": 1,
                        "error": "",
                    }
                },
            }
            done = {
                "job_id": "job-done",
                "idempotency_key": "test:job-done",
                "status": "completed",
                "draft_id": "draft-done",
                "created_at": "2026-07-26 08:00:00",
                "updated_at": "2026-07-26 08:00:05",
                "product": {"product_id": "p2"},
                "platforms": {
                    "ozon": {
                        "status": "success",
                        "stage": "finished",
                        "attempts": 1,
                        "error": "",
                    }
                },
            }
            persisted = {
                **done,
                "job_id": "job-persisted",
                "idempotency_key": "test:job-persisted",
                "draft_id": "draft-persisted",
                "terminal_results_persisted": True,
            }
            for state in (running, done, persisted):
                stored, created = db.create_publish_job(state)
                self.assertTrue(created)
                self.assertEqual(stored["job_id"], state["job_id"])

            replay, created = db.create_publish_job(
                {
                    **running,
                    "job_id": "must-not-be-created",
                }
            )
            self.assertFalse(created)
            self.assertEqual(replay["job_id"], "job-running")

            running["updated_at"] = "2026-07-26 09:00:02"
            db.save_publish_job(running)

            self.assertEqual(db.load_publish_job("job-running")["status"], "running")
            self.assertEqual(db.load_publish_job("missing"), {})
            pending_ids = [state["job_id"] for state in db.list_pending_publish_jobs()]
            # 旧任务没有 terminal_results_persisted 字段时，按未补偿处理；
            # 只有显式持久化成功的 completed 任务才会退出恢复集合。
            self.assertEqual(pending_ids, ["job-done", "job-running"])
            # job 状态里不得再存 config/凭据。
            self.assertNotIn("config", db.load_publish_job("job-running"))

            first_page, next_cursor = db.list_publish_jobs(limit=2)
            self.assertEqual(
                [state["job_id"] for state in first_page],
                ["job-running", "job-persisted"],
            )
            self.assertEqual(next_cursor, "job-persisted")

            second_page, next_cursor = db.list_publish_jobs(
                limit=2,
                cursor=next_cursor,
            )
            self.assertEqual([state["job_id"] for state in second_page], ["job-done"])
            self.assertEqual(next_cursor, "")

            ozon_jobs, _ = db.list_publish_jobs(platform="ozon")
            self.assertEqual(
                [state["job_id"] for state in ozon_jobs],
                ["job-persisted", "job-done"],
            )
            product_jobs, _ = db.list_publish_jobs(product_id="p1")
            self.assertEqual(
                [state["job_id"] for state in product_jobs], ["job-running"]
            )

    def test_active_publish_job_reuses_draft_platform_until_terminal_persisted(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = self._db(Path(tmp))
            first = {
                "job_id": "job-first",
                "idempotency_key": "publish:first",
                "draft_id": "draft-1",
                "status": "completed",
                "created_at": "2026-07-26 09:00:00",
                "updated_at": "2026-07-26 09:00:01",
                "product": {"product_id": "product-1"},
                "platforms": {
                    "mercadolibre": {
                        "draft_id": "draft-1",
                        "status": "success",
                        "stage": "finished",
                        "attempts": 1,
                        "error": "",
                    }
                },
            }
            stored, created = db.create_publish_job(first)
            self.assertTrue(created)
            self.assertEqual(stored["job_id"], "job-first")

            second = {
                **first,
                "job_id": "job-second",
                "idempotency_key": "publish:second",
                "created_at": "2026-07-26 09:00:02",
                "updated_at": "2026-07-26 09:00:02",
            }
            reused, created = db.create_publish_job(second)
            self.assertFalse(created)
            self.assertEqual(reused["job_id"], "job-first")

            first["terminal_results_persisted"] = True
            first["updated_at"] = "2026-07-26 09:00:03"
            db.save_publish_job(first)

            stored, created = db.create_publish_job(second)
            self.assertTrue(created)
            self.assertEqual(stored["job_id"], "job-second")


if __name__ == "__main__":
    unittest.main()
