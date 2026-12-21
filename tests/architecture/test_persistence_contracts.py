from __future__ import annotations

from erp_web.db import REQUIRED_TABLES, SCHEMA_VERSION, ErpDatabase
from erp_web.runtime_units.publishing_bus_core import PublishingBus

from .support import ROOT, sensitive_paths


def test_database_owns_schema_and_connection_policy(tmp_path) -> None:
    database = ErpDatabase(tmp_path / "erp.sqlite3")
    with database._connect() as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        user_version = connection.execute("PRAGMA user_version").fetchone()[0]
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
        publish_job_indexes = connection.execute(
            'PRAGMA index_list("publish_jobs")'
        ).fetchall()
        unique_publish_job_columns = {
            tuple(
                str(column["name"])
                for column in connection.execute(
                    f'PRAGMA index_info("{index["name"]}")'
                ).fetchall()
            )
            for index in publish_job_indexes
            if int(index["unique"] or 0) == 1
        }
        message_history_columns = connection.execute(
            'PRAGMA table_info("pydantic_message_histories")'
        ).fetchall()
        message_history_indexes = connection.execute(
            'PRAGMA index_list("pydantic_message_histories")'
        ).fetchall()
        message_history_index_columns = {
            tuple(
                str(column["name"])
                for column in connection.execute(
                    f'PRAGMA index_info("{index["name"]}")'
                ).fetchall()
            )
            for index in message_history_indexes
        }
    assert set(REQUIRED_TABLES).issubset(tables)
    assert {"research_runs", "research_candidates"}.isdisjoint(tables)
    assert user_version == SCHEMA_VERSION
    assert str(journal_mode).lower() == "wal"
    assert foreign_keys == 1
    assert busy_timeout >= 5_000
    assert ("idempotency_key",) in unique_publish_job_columns
    assert {
        str(column["name"]): (
            str(column["type"]).upper(),
            int(column["notnull"] or 0),
            int(column["pk"] or 0),
        )
        for column in message_history_columns
    } == {
        "conversation_id": ("TEXT", 0, 1),
        "messages_json": ("BLOB", 1, 0),
        "history_version": ("INTEGER", 1, 0),
        "created_at": ("TEXT", 1, 0),
        "updated_at": ("TEXT", 1, 0),
    }
    assert ("updated_at",) in message_history_index_columns
    assert {"ai_deferred_requests", "ai_tool_receipts", "ai_chat_inbox"} <= tables
    assert (
        not {"global_tasks", "pydantic_deferred_task_links", "pydantic_ai_event_outbox"}
        & tables
    )
    assert "ai_" + "sessions" not in tables


def test_database_has_only_current_schema_initialization_path() -> None:
    source = (ROOT / "erp_web/db.py").read_text(encoding="utf-8")
    assert "def _current_schema_signature(" in source
    assert "仅接受真正空库或结构完整的当前 schema" in source
    for retired_symbol in (
        "_legacy_derived_column_upgrade_map",
        "DROP TABLE research_",
        "is_upgradable_",
        "_execute_upgrade_sql",
        "_cancel_legacy_unfinished_global_tasks",
        "_retire_persisted_category_rules",
        "_V10_TO_V12_UPGRADE_SQL",
        "_V11_TO_V12_UPGRADE_STATEMENTS",
        "_V12_TO_V13_UPGRADE_SQL",
    ):
        assert retired_symbol not in source, (
            f"数据库不得重建旧版本运行时升级路径：{retired_symbol}"
        )


def test_publish_jobs_never_persist_credentials(tmp_path) -> None:
    access_token = "architecture-access-token"
    app_secret = "architecture-app-secret"

    class SuccessfulAdapter:
        @staticmethod
        def resolve_category(
            product: dict,
            config: dict,
        ) -> dict:
            return product

        @staticmethod
        def required_attributes_missing(
            product: dict,
            config: dict,
        ) -> list[str]:
            return []

        @staticmethod
        def publish(
            product: dict,
            platform: str,
            config: dict,
        ) -> dict:
            assert config["mercadolibre"]["access_token"] == access_token
            return {"ok": True, "status": "published"}

    database = ErpDatabase(tmp_path / "erp.sqlite3")
    bus = PublishingBus(
        database,
        {"mercadolibre": SuccessfulAdapter()},
        config_provider=lambda: {
            "mercadolibre": {
                "access_token": access_token,
                "app_secret": app_secret,
            }
        },
    )
    try:
        queued = bus.enqueue(
            {
                "product_id": "architecture-product",
                "name": "安全发布任务",
            },
            ["mercadolibre"],
            idempotency_key="architecture:publish-credentials",
            targets={
                "mercadolibre": {
                    "draft_id": "architecture-draft",
                    "site": "mlm",
                    "product_id": "architecture-product",
                }
            },
        )
        bus.wait(queued["job_id"], timeout=2)
        persisted = database.load_publish_job(queued["job_id"])
        with database._connect() as connection:
            raw_payload = connection.execute(
                ("SELECT payload_json FROM publish_jobs WHERE job_id = ?"),
                (queued["job_id"],),
            ).fetchone()[0]
    finally:
        bus.executor.shutdown(wait=True)

    assert persisted["status"] == "completed"
    assert "config" not in persisted
    assert not sensitive_paths(persisted)
    assert access_token not in raw_payload
    assert app_secret not in raw_payload


def test_message_compression_is_confined_to_history_blobs(tmp_path) -> None:
    """同一份页面操作写入历史和收件箱，压缩仅限历史列，对外均为完整原生 JSON。"""
    from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelRequest, UserPromptPart
    from erp_web.stores.agent_call_store import AgentCallStore

    db = ErpDatabase(tmp_path / "erp.sqlite3")
    request = ModelRequest(parts=[UserPromptPart("请核对商品")], instructions="规则" * 3000)
    expected = ModelMessagesTypeAdapter.dump_json([request])
    AgentCallStore(db).start_manual_action(
        "manual", request, {}, profile_id="profile", actor_id="user", tenant_id="tenant",
    )
    with db._connect() as conn:
        row = conn.execute(
            """SELECT h.messages_json, i.messages_json FROM pydantic_message_histories h
               JOIN ai_chat_inbox i USING (conversation_id) WHERE h.conversation_id = ?""", ("manual",),
        ).fetchone()
    assert len(row[0]) < len(expected)
    assert row[1] == expected == db.get_pydantic_message_history("manual")["messages_json"]
