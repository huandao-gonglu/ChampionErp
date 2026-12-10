from __future__ import annotations

"""SQLite 持久化边界。

``ErpDatabase`` 统一拥有 schema、连接设置和读写路径。数据库通过
``PRAGMA user_version`` 版本化；运行时只接受真正空库或结构完整的当前版本。
其他版本和残缺结构会在任何写入前失败，不迁移、不修复，也不自动删除。
唯一 seed 路径是 UPC 池：表为空时，从数据库旁的 ``upc_pool.json`` 一次性
导入已购买的 UPC。
"""

import hashlib
from datetime import datetime, timezone
import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Iterator

from erp_web.stores.product_description_migration import migrate_draft_description, migrate_product_description
from erp_web.product_model.sku_model import (
    compact_persisted_exchange_rates,
    retain_sku_publications,
    sku_fingerprint,
)
from erp_web.product_model.source_facts import migrate_source_facts, invalidate_source_changes
from erp_web.marketplace_registry import PLATFORMS, marketplace_site
from erp_web.product_model.merge_model import (
    normalize_platform_draft,
    normalize_product_model,
    validate_platform_draft_root_fields,
    validate_product_root_fields,
)

DEFAULT_DB_NAME = "erp.sqlite3"
SCHEMA_VERSION = 17

REQUIRED_TABLES = (
    "online_listings",
    "online_jobs",
    "store_auth",
    "runtime_secrets",
    "products",
    "platform_drafts",
    "media_assets",
    "publish_logs",
    "upc_pool",
    "order_notifications",
    "publish_jobs",
    "research_runs",
    "research_candidates",
    "exchange_rates",
    "draft_query_snapshots",
    "ai_deferred_requests",
    "ai_tool_receipts",
    "ai_chat_inbox",
    "pydantic_message_histories",
    "ai_chat_turn_claims",
)

# Research run statuses that never change again (mirrors product_research_service).
_TERMINAL_RESEARCH_STATUSES = ("completed", "failed")

ONLINE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS online_listings (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    account_id TEXT NOT NULL,
    remote_id TEXT NOT NULL,
    version TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    synced_at TEXT NOT NULL,
    desired_sale_state TEXT NOT NULL DEFAULT '',
    UNIQUE(platform, account_id, remote_id)
);
CREATE INDEX IF NOT EXISTS online_listings_account ON online_listings(platform, account_id);
CREATE TABLE IF NOT EXISTS online_jobs (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    account_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    target_id TEXT NOT NULL,
    status TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    request_json TEXT NOT NULL,
    result_json TEXT NOT NULL DEFAULT '{}',
    owner TEXT NOT NULL DEFAULT '',
    lease_until REAL NOT NULL DEFAULT 0,
    dispatched INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS online_jobs_active_target ON online_jobs(platform, account_id, target_id)
    WHERE status IN ('queued','running');
"""

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS store_auth (
    platform TEXT PRIMARY KEY,
    credentials_json TEXT NOT NULL DEFAULT '{}',
    auth_status TEXT NOT NULL DEFAULT '',
    auth_detail_json TEXT NOT NULL DEFAULT '{}',
    checked_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS runtime_secrets (
    namespace TEXT NOT NULL,
    secret_path TEXT NOT NULL,
    secret_json TEXT NOT NULL DEFAULT '""',
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(namespace, secret_path)
);

CREATE TABLE IF NOT EXISTS products (
    product_id TEXT PRIMARY KEY,
    source_platform TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    brand TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    collect_status TEXT NOT NULL DEFAULT '',
    purchase_price TEXT NOT NULL DEFAULT '',
    purchase_currency TEXT NOT NULL DEFAULT '',
    dimensions_json TEXT NOT NULL DEFAULT '{}',
    weight_kg TEXT NOT NULL DEFAULT '',
    source_json TEXT NOT NULL DEFAULT '{}',
    product_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    in_library INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS platform_drafts (
    draft_id TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    site TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'claimed',
    draft_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    list_summary_json TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(product_id) REFERENCES products(product_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS media_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    preview_url TEXT NOT NULL DEFAULT '',
    width INTEGER,
    height INTEGER,
    size_label TEXT NOT NULL DEFAULT '',
    asset_type TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT '',
    platforms_json TEXT NOT NULL DEFAULT '[]',
    is_main INTEGER NOT NULL DEFAULT 0,
    selected INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(product_id) REFERENCES products(product_id) ON DELETE CASCADE,
    UNIQUE(product_id, asset_id)
);

CREATE TABLE IF NOT EXISTS publish_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    product_id TEXT NOT NULL DEFAULT '',
    draft_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    artifacts_path TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS upc_pool (
    upc TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'free',
    product_id TEXT,
    assigned_at TEXT
);

-- 历史持久化通知仅供单次导入；运行时新写入由 OrderNotificationStore 持有。
CREATE TABLE IF NOT EXISTS order_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL DEFAULT '',
    resource TEXT NOT NULL DEFAULT '',
    order_id TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '{}',
    received_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS publish_jobs (
    job_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL,
    product_id TEXT NOT NULL DEFAULT '',
    draft_id TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    platform_summary_json TEXT NOT NULL DEFAULT ''
);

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

CREATE TABLE IF NOT EXISTS exchange_rates (
    pair TEXT PRIMARY KEY,
    rate REAL NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS draft_query_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    ordered_draft_ids_json TEXT NOT NULL DEFAULT '[]',
    query_json TEXT NOT NULL DEFAULT '{}',
    aggregates_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pydantic_message_histories (
    conversation_id TEXT PRIMARY KEY,
    messages_json BLOB NOT NULL,
    history_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ai_chat_turn_claims (
    claim_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    client_message_id TEXT NOT NULL,
    profile_id TEXT NOT NULL DEFAULT '',
    actor_id TEXT NOT NULL DEFAULT '',
    tenant_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'claimed',
    claimed_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    trace_id TEXT NOT NULL DEFAULT '',
    last_tool_name TEXT NOT NULL DEFAULT '',
    UNIQUE(conversation_id, client_message_id)
);

CREATE INDEX IF NOT EXISTS idx_products_updated_at ON products(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_products_source_url ON products(source_url);
CREATE INDEX IF NOT EXISTS idx_platform_drafts_product ON platform_drafts(product_id);
CREATE INDEX IF NOT EXISTS idx_media_assets_product ON media_assets(product_id);
CREATE INDEX IF NOT EXISTS idx_publish_logs_product ON publish_logs(product_id, platform);
CREATE INDEX IF NOT EXISTS idx_upc_pool_status ON upc_pool(status);
CREATE INDEX IF NOT EXISTS idx_publish_jobs_status ON publish_jobs(status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_publish_jobs_idempotency_key
ON publish_jobs(idempotency_key);
CREATE INDEX IF NOT EXISTS idx_research_runs_updated ON research_runs(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_research_candidates_run ON research_candidates(run_id, rank);
CREATE INDEX IF NOT EXISTS idx_pydantic_message_histories_updated
ON pydantic_message_histories(updated_at DESC);
;

CREATE TABLE IF NOT EXISTS ai_deferred_requests (
 conversation_id TEXT PRIMARY KEY,
 requests_json BLOB NOT NULL,
 results_json BLOB NOT NULL,
 usage_json BLOB NOT NULL,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_tool_receipts (
 conversation_id TEXT NOT NULL,
 tool_call_id TEXT NOT NULL,
 tool_name TEXT NOT NULL,
 arguments_json TEXT NOT NULL,
 execution_json TEXT NOT NULL DEFAULT '{}',
 status TEXT NOT NULL,
 output_json TEXT,
 job_json TEXT,
 updated_at TEXT NOT NULL,
 PRIMARY KEY(conversation_id, tool_call_id)
);
CREATE TABLE IF NOT EXISTS ai_chat_inbox (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT,
 conversation_id TEXT NOT NULL,
 message_id TEXT NOT NULL,
 messages_json BLOB NOT NULL,
 target_draft_ids TEXT NOT NULL DEFAULT '[]',
 status TEXT NOT NULL DEFAULT 'received',
 created_at TEXT NOT NULL,
 UNIQUE(conversation_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_chat_inbox_pending ON ai_chat_inbox(conversation_id,status,sequence);
""" + ONLINE_SCHEMA_SQL

# ---------------------------------------------------------------------------
# Schema helpers
# ---------------------------------------------------------------------------


def _execute_schema_statements(conn: sqlite3.Connection) -> None:
    """在调用方事务中逐条执行 schema DDL。"""
    if not conn.in_transaction:
        raise RuntimeError("schema DDL 必须在显式事务内执行")
    for statement in _SCHEMA_SQL.split(";"):
        sql = statement.strip()
        if sql:
            conn.execute(sql)


def _normalize_schema_sql(sql: str) -> str:
    """归一化 SQLite DDL 标点周边空白，消除 ALTER TABLE ADD COLUMN 的空格格式差异，同时严格保留全部列与约束。"""
    collapsed = " ".join(str(sql or "").split())
    collapsed = re.sub(r"\s*,\s*", ", ", collapsed)
    collapsed = re.sub(r"\(\s+", "(", collapsed)
    collapsed = re.sub(r"\s+\)", ")", collapsed)
    return collapsed


def _schema_signature(
    conn: sqlite3.Connection,
) -> tuple[tuple[str, str, str, str], ...]:
    """返回全部用户 schema object 的稳定签名。

    表定义中的列、约束与外键，以及显式 index/view/trigger 都来自
    ``sqlite_master.sql``。排除 SQLite 自有的 ``sqlite_*`` object；任何额外
    或缺失的用户 object 都会使当前 schema 校验失败。
    """

    rows = conn.execute(
        """
        SELECT type, name, tbl_name, sql
        FROM sqlite_master
        WHERE name NOT LIKE 'sqlite_%'
        ORDER BY type, name
        """
    ).fetchall()
    return tuple(
        (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            _normalize_schema_sql(str(row[3] or "")),
        )
        for row in rows
    )


@lru_cache(maxsize=1)
def _current_schema_signature() -> tuple[tuple[str, str, str, str], ...]:
    """从唯一建库 SQL 生成当前 schema 的完整结构签名。"""

    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("BEGIN")
        _execute_schema_statements(conn)
        return _schema_signature(conn)
    finally:
        conn.close()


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


@lru_cache(maxsize=1)
def _legacy_derived_column_upgrade_map() -> dict[
    tuple[tuple[str, str, str, str], ...],
    tuple[tuple[str, str, str], ...],
]:
    """仅识别同版本缺少一个或多个可重建派生列的已有库，映射至需补齐的 ALTER 语句。"""
    upgrades: dict[
        tuple[tuple[str, str, str, str], ...],
        tuple[tuple[str, str, str], ...],
    ] = {}
    total = len(_REBUILDABLE_DERIVED_COLUMNS)
    for mask in range(1, 1 << total):
        legacy_sql = _SCHEMA_SQL
        missing: list[tuple[str, str, str]] = []
        for idx, (table_name, col_name, snippet, alter_sql) in enumerate(_REBUILDABLE_DERIVED_COLUMNS):
            if mask & (1 << idx):
                replacement = "\n" if snippet.startswith(",\n") else ""
                if snippet not in legacy_sql:
                    raise RuntimeError(f"未能定位派生列建表片段：{table_name}.{col_name}")
                legacy_sql = legacy_sql.replace(snippet, replacement, 1)
                missing.append((table_name, col_name, alter_sql))
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("BEGIN")
            for statement in legacy_sql.split(";"):
                sql = statement.strip()
                if sql:
                    conn.execute(sql)
            sig = _schema_signature(conn)
        finally:
            conn.close()
        upgrades[sig] = tuple(missing)
    return upgrades


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def json_dumps(value: Any) -> str:
    return json.dumps(
        value if value is not None else {}, ensure_ascii=False, sort_keys=True
    )


def json_loads(value: str, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except Exception:
        return default


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _slug(value: str) -> str:
    chars = []
    for ch in str(value):
        chars.append(ch if ch.isalnum() or ch in "._-" else "_")
    slug = "".join(chars).strip("._-")
    return slug[:80] or "product"


def product_identity(product: dict[str, Any]) -> str:
    product = _dict(product)
    source = _source(product)
    existing = str(product.get("product_id") or "").strip()
    if existing:
        return _slug(existing)
    seed = "|".join(
        [
            str(source.get("source_url") or "").strip(),
            str(source.get("title") or "").strip(),
            str(source.get("created_at") or product.get("created_at") or "").strip(),
        ]
    )
    digest = hashlib.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return digest or "product"


def new_draft_id() -> str:
    """草稿 ID 无语义：平台信息只存 platform_drafts.platform 列。"""
    return "d" + uuid.uuid4().hex[:12]


def draft_identity(draft: dict[str, Any] | None = None) -> str:
    draft = _dict(draft)
    existing = str(draft.get("draft_id") or draft.get("draftId") or "").strip()
    if existing:
        return _slug(existing)
    return new_draft_id()


def _platform_values(value: Any) -> list[str]:
    raw_items: list[Any]
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str):
        parsed = json_loads(value, [])
        if isinstance(parsed, list):
            raw_items = parsed
        else:
            raw_items = [
                part.strip()
                for part in value.replace("；", "\n")
                .replace(";", "\n")
                .replace(",", "\n")
                .splitlines()
                if part.strip()
            ]
    else:
        raw_items = []
    platforms: list[str] = []
    for item in raw_items:
        platform = str(item or "").strip().lower()
        if platform in PLATFORMS and platform not in platforms:
            platforms.append(platform)
    return platforms


def _draft_platforms(draft: dict[str, Any], primary_platform: Any) -> list[str]:
    platforms: list[str] = []
    target_sites = draft.get("target_sites")
    if isinstance(target_sites, list):
        for target in target_sites:
            target = _dict(target)
            platform = str(target.get("platform") or "").strip().lower()
            if platform in PLATFORMS and platform not in platforms:
                platforms.append(platform)
    if not platforms:
        platforms = _platform_values(
            draft.get("platforms") or draft.get("platforms_json")
        )
    primary = str(primary_platform or "").strip().lower()
    if primary in PLATFORMS and primary not in platforms:
        platforms.insert(0, primary)
    return platforms


_PUBLISH_SUCCESS_STATUSES = frozenset(
    {"success", "published", "real_publish_success", "imported"}
)
_PUBLISH_ACTIVE_STATUSES = frozenset(
    {"pending", "queued", "running", "retrying", "pending_confirmation"}
)
_PUBLISH_FAILED_STATUSES = frozenset(
    {
        "failed",
        "real_publish_failed",
        "interrupted",
        "outcome_unknown",
        "needs_attention",
        "partial",
    }
)


def _draft_status(draft: dict[str, Any]) -> str:
    return str(draft.get("status") or draft.get("publish_status") or "claimed")


def _normalize_platform_job_status(platform_status: str, job_status: str) -> str:
    value = str(platform_status or "").strip().lower()
    if value:
        return value
    fallback = str(job_status or "").strip().lower()
    if fallback == "completed":
        return "success"
    return fallback


def _resolve_draft_publish_state(
    *,
    draft_status: str,
    draft_publish_status: str,
    primary_platform: str,
    targets: list[dict[str, Any]],
    job_entries: list[tuple[str, str]],
) -> tuple[str, str, str]:
    """统一推导草稿的 (publish_state, display_status, effective_publish_status)。

    publish_state 仅取四个语义明确的值：
    - publishing: 存在排队/执行中/待平台确认的发布任务
    - publish_failed: 最新发布任务失败/部分失败/中断/结果未知/需人工处理
    - published: 全部目标市场已确认发布成功（或单目标已确认发布成功）
    - unpublished: 尚未发布（或部分市场待发布且无失败任务）
    """
    raw_draft_status = str(draft_status or "").strip().lower()
    raw_publish_status = str(draft_publish_status or "").strip().lower()
    latest_by_platform: dict[str, str] = {}
    for platform_key, job_platform_status in job_entries:
        key = str(platform_key or primary_platform or "").strip().lower()
        status_val = str(job_platform_status or "").strip().lower()
        if key and status_val and key not in latest_by_platform:
            latest_by_platform[key] = status_val

    # 1. 优先识别进行中的发布任务
    for status_val in latest_by_platform.values():
        if status_val in _PUBLISH_ACTIVE_STATUSES:
            display = "pending_confirmation" if status_val == "pending_confirmation" else "publishing"
            return "publishing", display, status_val

    # 2. 检查是否存在最新失败/异常终态的任务
    failed_job_status = next(
        (status_val for status_val in latest_by_platform.values() if status_val in _PUBLISH_FAILED_STATUSES),
        "",
    )
    if failed_job_status:
        return "publish_failed", failed_job_status, failed_job_status

    # 3. 聚合目标市场与草稿持久发布事实
    target_platforms: list[str] = []
    target_published_flags: list[bool] = []
    target_failed_status = ""
    for target in targets:
        if not isinstance(target, dict):
            continue
        t_platform = str(target.get("platform") or primary_platform or "").strip().lower()
        t_status = str(target.get("status") or "").strip().lower()
        t_pub = str(target.get("publish_status") or "").strip().lower()
        job_status = latest_by_platform.get(t_platform, "")
        is_pub = (
            t_status in _PUBLISH_SUCCESS_STATUSES
            or t_pub in _PUBLISH_SUCCESS_STATUSES
            or job_status in _PUBLISH_SUCCESS_STATUSES
        )
        target_platforms.append(t_platform)
        target_published_flags.append(is_pub)
        if not is_pub and not target_failed_status:
            if t_pub in _PUBLISH_FAILED_STATUSES:
                target_failed_status = t_pub
            elif t_status in _PUBLISH_FAILED_STATUSES:
                target_failed_status = t_status

    if target_published_flags and all(target_published_flags):
        return "published", "published", "published"
    if not target_published_flags and (
        raw_draft_status in _PUBLISH_SUCCESS_STATUSES
        or raw_publish_status in _PUBLISH_SUCCESS_STATUSES
        or any(val in _PUBLISH_SUCCESS_STATUSES for val in latest_by_platform.values())
    ):
        return "published", "published", "published"
    # 单市场草稿或目标均属于同一平台时，若根状态或最新任务已成功，视为已发布
    unique_target_platforms = {p for p in target_platforms if p}
    if len(unique_target_platforms) <= 1 and (
        raw_draft_status in _PUBLISH_SUCCESS_STATUSES
        or raw_publish_status in _PUBLISH_SUCCESS_STATUSES
        or any(val in _PUBLISH_SUCCESS_STATUSES for val in latest_by_platform.values())
    ):
        return "published", "published", "published"

    if target_failed_status:
        return "publish_failed", target_failed_status, target_failed_status
    if raw_publish_status in _PUBLISH_FAILED_STATUSES:
        return "publish_failed", raw_publish_status, raw_publish_status
    if raw_draft_status in _PUBLISH_FAILED_STATUSES:
        return "publish_failed", raw_draft_status, raw_draft_status

    if any(target_published_flags):
        return "unpublished", raw_draft_status or "claimed", "partial"
    return "unpublished", raw_draft_status or "claimed", raw_publish_status


def _draft_matches_scope(publish_state: str, scope: str) -> bool:
    normalized = str(scope or "active").strip().lower()
    if normalized == "all":
        return True
    if normalized in {"published", "archived"}:
        return publish_state == "published"
    if normalized in {"unpublished", "publishing", "publish_failed"}:
        return publish_state == normalized
    # active 默认包含未发布、发布中、发布失败（即全部非已发布草稿）
    return publish_state != "published"


def _without_publish_logs(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_publish_logs(item)
            for key, item in value.items()
            if key != "publish_logs"
        }
    if isinstance(value, list):
        return [_without_publish_logs(item) for item in value]
    return value


def _product_storage_payload(product: dict[str, Any]) -> dict[str, Any]:
    """Product JSON owns product fields; drafts are owned by platform_drafts."""
    payload = dict(_dict(_without_publish_logs(product)))
    payload.pop("drafts", None)
    return payload


_DRAFT_COLUMN_FIELDS = {
    "draft_id",
    "product_id",
    "platform",
    "site",
    "status",
    "created_at",
    "updated_at",
    "list_summary_json",
}

_DRAFT_LIST_SUMMARY_VERSION = 1
_PROCESSED_IMAGE_ORIGINS = (
    "ai_translated",
    "ai_generated",
    "local_upload",
    "chatgpt_import",
)


def _summary_non_empty_attr_count(attributes: Any) -> int:
    if not isinstance(attributes, dict):
        return 0
    count = 0
    for value in attributes.values():
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip():
                count += 1
        elif isinstance(value, (list, tuple, dict, set)):
            if len(value) > 0:
                count += 1
        else:
            count += 1
    return count


def _summary_review_attr_count(validation_errors: Any) -> int:
    if not isinstance(validation_errors, list):
        return 0
    count = 0
    for item in validation_errors:
        if (
            isinstance(item, dict)
            and str(item.get("code") or "").strip().upper() == "NEED_REVIEW_ATTRIBUTES"
        ):
            count += 1
    return count


def _extract_precheck_summary(raw_precheck: Any) -> dict[str, Any]:
    lp = raw_precheck if isinstance(raw_precheck, dict) else {}
    lp_errors = lp.get("errors") if isinstance(lp.get("errors"), list) else []
    error_codes = [
        str(err.get("code") or "").strip().upper()
        for err in lp_errors
        if isinstance(err, dict) and str(err.get("code") or "").strip()
    ]
    error_messages = [
        str(err.get("message") if isinstance(err, dict) else err or "").strip()
        for err in lp_errors
        if str(err.get("message") if isinstance(err, dict) else err or "").strip()
    ][:3]
    return {
        "precheck_has": bool(lp),
        "precheck_ok": lp.get("ok") is True,
        "precheck_error_count": len(lp_errors),
        "precheck_error_codes": error_codes,
        "precheck_error_messages": error_messages,
    }


def _extract_image_asset_ids(images: Any) -> list[str]:
    if not isinstance(images, list):
        return []
    result: list[str] = []
    for item in images:
        if isinstance(item, dict):
            asset_id = str(item.get("asset_id") or item.get("assetId") or "").strip()
        elif isinstance(item, str):
            asset_id = item.strip()
        else:
            asset_id = ""
        if asset_id:
            result.append(asset_id)
    return result


def build_draft_list_summary(
    draft: dict[str, Any],
    *,
    primary_platform: str = "",
    primary_site: str = "",
    raw_status: str = "",
) -> dict[str, Any]:
    """从草稿内容构建轻量列表投影摘要（~0.5–1 KB，不含完整 sku_items 核价/属性明细）。"""
    data = _dict(draft)
    platform_default = str(primary_platform or data.get("platform") or "").strip().lower()
    site_default = str(primary_site or data.get("site") or data.get("site_id") or "").strip()
    status_default = str(raw_status or data.get("status") or "").strip()
    publish_status = str(data.get("publish_status") or data.get("publishStatus") or "").strip()
    images = data.get("images") if isinstance(data.get("images"), list) else []
    image_prep = data.get("image_preparation") if isinstance(data.get("image_preparation"), dict) else {}

    sku_items = data.get("sku_items") if isinstance(data.get("sku_items"), list) else []
    sku_attr_targets: set[str] = set()
    selected_sku_pricing: list[dict[str, Any]] = []
    for sku in sku_items:
        if not isinstance(sku, dict) or not sku.get("selected"):
            continue
        attrs_by_target = sku.get("attributes_by_target")
        if isinstance(attrs_by_target, dict):
            for key, attr_map in attrs_by_target.items():
                norm_key = str(key or "").strip().lower()
                if norm_key and _summary_non_empty_attr_count(attr_map) > 0:
                    sku_attr_targets.add(norm_key)
        pricing = sku.get("pricing") if isinstance(sku.get("pricing"), dict) else {}
        pricing_targets = pricing.get("targets") if isinstance(pricing.get("targets"), dict) else {}
        selected_sku_pricing.append({
            "applied": pricing.get("applied") is True,
            "targets": [
                str(k).strip().lower()
                for k in pricing_targets.keys()
                if str(k or "").strip()
            ],
        })

    raw_targets = data.get("target_sites") if isinstance(data.get("target_sites"), list) else (
        data.get("targetSites") if isinstance(data.get("targetSites"), list) else []
    )
    target_dicts = [t for t in raw_targets if isinstance(t, dict)]
    if not target_dicts:
        target_dicts = [{
            "platform": platform_default,
            "site": site_default,
            "category_id": data.get("category_id") or data.get("categoryId") or "",
            "description_category_id": data.get("description_category_id") or data.get("descriptionCategoryId") or "",
            "category_path": data.get("category_path") or data.get("categoryPath") or "",
            "category_block": data.get("category_block") or data.get("categoryBlock") or {},
            "attributes": data.get("attributes") if isinstance(data.get("attributes"), dict) else {},
            "validation_errors": data.get("validation_errors") if isinstance(data.get("validation_errors"), list) else [],
            "last_precheck": data.get("last_precheck") or data.get("lastPrecheck") or {},
            "status": status_default,
            "publish_status": publish_status,
        }]

    precheck_timestamps: list[str] = []
    targets: list[dict[str, Any]] = []
    for raw_target in target_dicts:
        t_platform = str(raw_target.get("platform") or platform_default).strip().lower()
        site_spec = marketplace_site(t_platform, raw_target.get("site") or raw_target.get("site_id") or "")
        t_site = site_spec["code"]
        t_language = str(raw_target.get("language") or "").strip() or site_spec["language"]
        t_key = f"{t_platform}:{t_site}".lower()
        attr_count = _summary_non_empty_attr_count(raw_target.get("attributes"))
        if attr_count == 0 and t_key in sku_attr_targets:
            attr_count = 1
        cat_block = raw_target.get("category_block") if isinstance(raw_target.get("category_block"), dict) else (
            raw_target.get("categoryBlock") if isinstance(raw_target.get("categoryBlock"), dict) else {}
        )
        raw_precheck = raw_target.get("last_precheck") or raw_target.get("lastPrecheck")
        if isinstance(raw_precheck, dict):
            ts = str(raw_precheck.get("persisted_at") or raw_precheck.get("checked_at") or "").strip()
            if ts:
                precheck_timestamps.append(ts)
        entry: dict[str, Any] = {
            "platform": t_platform,
            "site": t_site,
            "language": t_language,
            "status": str(raw_target.get("status") or "").strip(),
            "publish_status": str(raw_target.get("publish_status") or raw_target.get("publishStatus") or "").strip(),
            "category_id": str(raw_target.get("category_id") or raw_target.get("categoryId") or "").strip(),
            "description_category_id": str(raw_target.get("description_category_id") or raw_target.get("descriptionCategoryId") or "").strip(),
            "category_path": str(raw_target.get("category_path") or raw_target.get("categoryPath") or "").strip(),
            "category_block": cat_block,
            "attribute_count": attr_count,
            "review_attribute_count": _summary_review_attr_count(raw_target.get("validation_errors")),
            **_extract_precheck_summary(raw_precheck),
        }
        raw_sts = raw_target.get("sites_to_sell") if isinstance(raw_target.get("sites_to_sell"), list) else (
            raw_target.get("sitesToSell") if isinstance(raw_target.get("sitesToSell"), list) else None
        )
        if raw_sts is not None:
            entry["sites_to_sell"] = [
                {
                    "site_id": item.get("site_id") if item.get("site_id") is not None else item.get("siteId"),
                    "logistic_type": item.get("logistic_type") if item.get("logistic_type") is not None else item.get("logisticType"),
                }
                for item in raw_sts
                if isinstance(item, dict)
            ]
        targets.append(entry)

    top_precheck = data.get("last_precheck") or data.get("lastPrecheck")
    if isinstance(top_precheck, dict):
        top_ts = str(top_precheck.get("persisted_at") or top_precheck.get("checked_at") or "").strip()
        if top_ts:
            precheck_timestamps.append(top_ts)
    precheck_checked_at = max(precheck_timestamps) if precheck_timestamps else ""

    return {
        "v": _DRAFT_LIST_SUMMARY_VERSION,
        "source_product_id": str(data.get("source_product_id") or "").strip(),
        "title": str(data.get("title") or ""),
        "has_description": bool(str(data.get("description") or "").strip()),
        "copy_generated_at": str(data.get("copy_generated_at") or data.get("copyGeneratedAt") or "").strip(),
        "copy_source": str(data.get("copy_source") or data.get("copySource") or "").strip(),
        "image_count": len(images),
        "image_asset_ids": _extract_image_asset_ids(images),
        "image_preparation_mode": str(image_prep.get("mode") or "").strip(),
        "images_manually_modified_at": str(data.get("images_manually_modified_at") or "").strip(),
        "publish_status": publish_status,
        "precheck_checked_at": precheck_checked_at,
        "selected_sku_pricing": selected_sku_pricing,
        "targets": targets,
    }


def _draft_list_summary_json(
    draft: dict[str, Any],
    *,
    primary_platform: str = "",
    primary_site: str = "",
    raw_status: str = "",
) -> str:
    return json_dumps(
        build_draft_list_summary(
            draft,
            primary_platform=primary_platform,
            primary_site=primary_site,
            raw_status=raw_status,
        )
    )


_PUBLISH_JOB_SUMMARY_VERSION = 1


def build_publish_job_platform_summary(
    state: dict[str, Any],
    *,
    fallback_draft_id: str = "",
    fallback_platform: str = "",
) -> dict[str, Any]:
    """构建发布任务的轻量平台状态投影，避免列表查询扫描数 MB 的 payload_json。"""
    data = _dict(state)
    raw_platforms = data.get("platforms")
    default_draft_id = str(fallback_draft_id or data.get("draft_id") or "").strip()
    default_platform = str(fallback_platform or "").strip().lower()
    entries: list[dict[str, str]] = []
    has_platforms = isinstance(raw_platforms, dict)
    if has_platforms:
        for plat_key, item in raw_platforms.items():
            if not isinstance(item, dict):
                continue
            entry_draft_id = str(item.get("draft_id") or "").strip() or default_draft_id
            entry_platform = (str(plat_key or "").strip() or default_platform).lower()
            entry_status = str(item.get("status") or "").strip()
            entries.append(
                {
                    "draft_id": entry_draft_id,
                    "platform": entry_platform,
                    "status": entry_status,
                }
            )
    return {
        "v": _PUBLISH_JOB_SUMMARY_VERSION,
        "has_platforms": has_platforms,
        "entries": entries,
    }


def _publish_job_platform_summary_json(
    state: dict[str, Any],
    *,
    fallback_draft_id: str = "",
    fallback_platform: str = "",
) -> str:
    return json_dumps(
        build_publish_job_platform_summary(
            state,
            fallback_draft_id=fallback_draft_id,
            fallback_platform=fallback_platform,
        )
    )


def _draft_storage_payload(draft: dict[str, Any]) -> dict[str, Any]:
    """Persist only fields not canonically represented by draft table columns."""
    payload = {
        key: value
        for key, value in _dict(_without_publish_logs(draft)).items()
        if key not in _DRAFT_COLUMN_FIELDS
    }
    raw_pricing = payload.get("pricing")
    if isinstance(raw_pricing, dict) and isinstance(raw_pricing.get("exchange_rates"), dict):
        payload["pricing"] = {
            **raw_pricing,
            "exchange_rates": compact_persisted_exchange_rates(
                raw_pricing["exchange_rates"], raw_pricing.get("targets")
            ),
        }
    raw_skus = payload.get("sku_items")
    if isinstance(raw_skus, list):
        compacted_skus = []
        for row in raw_skus:
            if isinstance(row, dict):
                sku_pricing = row.get("pricing")
                if isinstance(sku_pricing, dict) and isinstance(sku_pricing.get("exchange_rates"), dict):
                    row = {
                        **row,
                        "pricing": {
                            **sku_pricing,
                            "exchange_rates": compact_persisted_exchange_rates(
                                sku_pricing["exchange_rates"], sku_pricing.get("targets")
                            ),
                        },
                    }
            compacted_skus.append(row)
        payload["sku_items"] = compacted_skus
    return payload


def _load_current_draft_json(value: Any) -> dict[str, Any]:
    try:
        draft = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("platform_drafts.draft_json 不是有效的当前 JSON") from exc
    if not isinstance(draft, dict):
        raise RuntimeError("platform_drafts.draft_json 必须是 JSON object")
    return migrate_draft_description(draft, copy_input=False)


def _validate_product_write_shape(product: dict[str, Any]) -> None:
    validate_product_root_fields(product)
    raw_drafts = product.get("drafts")
    if not isinstance(raw_drafts, dict):
        return
    for draft in raw_drafts.values():
        if isinstance(draft, dict):
            validate_platform_draft_root_fields(draft)


def _draft_should_persist(draft: dict[str, Any]) -> bool:
    if str(draft.get("draft_id") or draft.get("draftId") or "").strip():
        return True
    status = (
        str(draft.get("status") or draft.get("publish_status") or "").strip().lower()
    )
    if status in {
        "copy_ready",
        "images_ready",
        "ready_to_publish",
        "published",
        "failed",
        "not_ready",
    }:
        return True
    for key in ("title", "description", "category_id", "copy_generated_at"):
        if str(draft.get(key) or "").strip():
            return True
    # 商品规范化会把商品级 attributes 映射到每个平台的默认草稿模板。
    # attributes 本身不能证明用户已经创建了平台草稿，否则保存一个带来源
    # 属性的商品就会为所有平台各落一条草稿记录。真实草稿应由 draft_id、
    # 文案、类目、图片或明确的工作流状态来标识。
    for key in ("validation_errors", "images"):
        value = draft.get(key)
        if isinstance(value, (dict, list)) and bool(value):
            return True
    return False


def _source(product: dict[str, Any]) -> dict[str, Any]:
    source = product.get("source")
    if not isinstance(source, dict):
        raise ValueError("产品缺少 canonical source object")
    return source


def _image_pool(product: dict[str, Any]) -> list[dict[str, Any]]:
    source = _source(product)
    pool = [item for item in _list(source.get("image_pool")) if isinstance(item, dict)]
    if pool:
        return pool
    images = _list(source.get("images"))
    return [
        {
            "id": f"source_{index + 1}",
            "url": str(url),
            "preview_url": str(url),
            "origin": str(source.get("source_platform") or "source"),
            "usage": "main" if index == 0 else "detail",
            "platforms": [],
            "is_main": index == 0,
            "selected": index == 0,
            "order": index,
        }
        for index, url in enumerate(images)
        if str(url).strip()
    ]


def _int_or_none(value: Any) -> int | None:
    try:
        if value in (None, ""):
            return None
        return int(float(str(value).strip()))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# ErpDatabase
# ---------------------------------------------------------------------------


class ErpDatabase:
    """Single owner of the SQLite store (schema, connections, all queries)."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._write_lock = threading.Lock()
        self._storage_initialized = False
        self._initialize_schema()

    # -- connection & schema ------------------------------------------------

    def _restrict_database_file_permissions(self) -> None:
        """Keep the credential-bearing SQLite database and sidecars private."""
        if os.name == "nt":
            return
        for path in (
            self.db_path,
            Path(f"{self.db_path}-wal"),
            Path(f"{self.db_path}-shm"),
        ):
            try:
                path.chmod(0o600)
            except FileNotFoundError:
                continue

    def _create_private_database_file(self) -> None:
        if os.name == "nt":
            return
        descriptor = os.open(
            self.db_path,
            os.O_CREAT | os.O_RDWR,
            0o600,
        )
        os.close(descriptor)
        self._restrict_database_file_permissions()

    def _ensure_storage_initialized(self) -> None:
        """在首次建库或打开时完成私有文件创建、WAL 启用与权限收敛。"""
        with self._write_lock:
            if self._storage_initialized and self.db_path.exists():
                return
            self._create_private_database_file()
            conn = sqlite3.connect(self.db_path, timeout=10)
            try:
                conn.execute("PRAGMA busy_timeout = 5000")
                conn.execute("PRAGMA journal_mode = WAL")
            finally:
                conn.close()
            self._restrict_database_file_permissions()
            self._storage_initialized = True

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # timeout + busy_timeout + WAL: the ThreadingHTTPServer request threads
        # and the publishing bus worker pool write concurrently; without these
        # settings SQLite raises "database is locked" under load.
        if not self._storage_initialized or not self.db_path.exists():
            self._ensure_storage_initialized()
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
        finally:
            conn.close()

    def _inspect_schema_without_mutation(
        self,
    ) -> tuple[int, tuple[tuple[str, str, str, str], ...]]:
        """Read an existing database through SQLite's read-only URI mode."""
        if not self.db_path.exists():
            return 0, ()
        uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            return version, _schema_signature(conn)
        finally:
            conn.close()

    def _initialize_schema(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        (
            inspected_version,
            inspected_schema,
        ) = self._inspect_schema_without_mutation()
        is_empty_database = inspected_version == 0 and not inspected_schema
        is_current_database = (
            inspected_version == SCHEMA_VERSION
            and inspected_schema == _current_schema_signature()
        )
        pending_derived_columns = (
            _legacy_derived_column_upgrade_map().get(inspected_schema)
            if inspected_version == SCHEMA_VERSION and not is_current_database
            else None
        )
        if pending_derived_columns:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    added_in_library = False
                    for table_name, col_name, alter_sql in pending_derived_columns:
                        conn.execute(alter_sql)
                        if table_name == "products" and col_name == "in_library":
                            added_in_library = True
                    if added_in_library:
                        conn.execute(
                            """
                            UPDATE products
                            SET in_library = 0
                            WHERE COALESCE(json_extract(product_json, '$.in_library'), 1) = 0
                            """
                        )
                    if _schema_signature(conn) != _current_schema_signature():
                        raise RuntimeError("补齐可重建派生列后 schema 签名不一致")
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
            is_current_database = True
        if not is_empty_database and not is_current_database:
            actual = {(row[0], row[1]): row for row in inspected_schema}
            expected = {(row[0], row[1]): row for row in _current_schema_signature()}
            differences = []
            for label, objects in (
                ("多余对象", actual.keys() - expected.keys()),
                ("缺失对象", expected.keys() - actual.keys()),
                ("定义不一致", {key for key in actual.keys() & expected.keys() if actual[key] != expected[key]}),
            ):
                if objects:
                    differences.append(label + "：" + "、".join(name for _, name in sorted(objects)[:20]))
            detail = "；".join(differences) or "数据库版本标记不匹配"
            raise RuntimeError(
                f"数据库 schema 校验失败（数据库版本 {inspected_version}，当前版本 {SCHEMA_VERSION}）；"
                f"{detail}；仅接受真正空库或结构完整的当前 schema。"
                "请先备份并核对结构，不要删除含业务数据的数据库。"
                "完整 v15 数据库使用 scripts/migrate_online_products.py；"
                "完整 v16 数据库使用 scripts/migrate_online_operations.py；"
                "v16 主库遗留 external_* 审计表使用 scripts/migrate_external_request_audit.py；"
                "运行时不会迁移、修复或删除数据库。"
            )
        if is_empty_database:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    _execute_schema_statements(conn)
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
            self._restrict_database_file_permissions()
        else:
            self._ensure_storage_initialized()
        self._maybe_seed_upc_pool()

    def _maybe_seed_upc_pool(self) -> None:
        """One-time import of purchased UPC codes from ``upc_pool.json``.

        The file holds paid-for UPC codes (a real asset).  When the table is
        empty and the file exists next to the database, import values and
        their used/free state once. This is an explicit import feature, not
        persisted-schema compatibility.
        """
        seed_path = self.db_path.parent / "upc_pool.json"
        if not seed_path.exists():
            return
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM upc_pool").fetchone()[0]
            if count:
                return
            try:
                pool = json.loads(seed_path.read_text(encoding="utf-8"))
            except Exception:
                return
            values = [
                str(item or "").strip()
                for item in _list(_dict(pool).get("values"))
                if str(item or "").strip()
            ]
            used = {
                str(item or "").strip()
                for item in _list(_dict(pool).get("used"))
                if str(item or "").strip()
            }
            now = utc_now()
            for value in values:
                status = "used" if value in used else "free"
                conn.execute(
                    "INSERT OR IGNORE INTO upc_pool (upc, status, product_id, assigned_at) VALUES (?, ?, '', ?)",
                    (value, status, now if status == "used" else ""),
                )
            for value in sorted(used - set(values)):
                conn.execute(
                    "INSERT OR IGNORE INTO upc_pool (upc, status, product_id, assigned_at) VALUES (?, 'used', '', ?)",
                    (value, now),
                )
            conn.commit()

    # -- products / drafts / media ------------------------------------------

    def _upsert_product_model_in_connection(
        self,
        conn: sqlite3.Connection,
        product: dict[str, Any],
    ) -> str:
        now = utc_now()
        product_input = dict(_dict(product))
        _validate_product_write_shape(product_input)
        product = normalize_product_model(product_input)
        source = _source(product)
        stored_product = _product_storage_payload(product)
        product_id = product_identity(product)
        previous_row = conn.execute("SELECT product_json FROM products WHERE product_id = ?", (product_id,)).fetchone()
        previous = json_loads(previous_row[0], {}) if previous_row else None
        if previous is not None and previous.get("in_library") is False and "in_library" not in product_input:
            # 已移出采集箱的商品主档在草稿侧补录 SKU 资料时保持移出状态，不重新塞回采集箱。
            stored_product["in_library"] = False
            product["in_library"] = False
        product["product_id"] = product_id
        stored_product["product_id"] = product_id
        in_library_flag = 0 if stored_product.get("in_library") is False else 1
        conn.execute(
            """
            INSERT INTO products (
                product_id, source_platform, source_url, title, brand, model,
                collect_status, purchase_price, purchase_currency,
                dimensions_json, weight_kg, source_json, product_json,
                created_at, updated_at, in_library
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(product_id) DO UPDATE SET
                source_platform=excluded.source_platform,
                source_url=excluded.source_url,
                title=excluded.title,
                brand=excluded.brand,
                model=excluded.model,
                collect_status=excluded.collect_status,
                purchase_price=excluded.purchase_price,
                purchase_currency=excluded.purchase_currency,
                dimensions_json=excluded.dimensions_json,
                weight_kg=excluded.weight_kg,
                source_json=excluded.source_json,
                product_json=excluded.product_json,
                updated_at=excluded.updated_at,
                in_library=excluded.in_library
            """,
            (
                product_id,
                str(source.get("source_platform") or ""),
                str(source.get("source_url") or ""),
                str(source.get("title") or product.get("name") or ""),
                str(source.get("brand") or product.get("brand") or ""),
                str(source.get("model") or product.get("model") or ""),
                str(
                    source.get("collect_status") or product.get("collect_status") or ""
                ),
                str(source.get("price") or ""),
                str(source.get("currency") or ""),
                json_dumps(source.get("dimensions") or {}),
                str(source.get("weight_kg") or product.get("weight_kg") or ""),
                json_dumps(_without_publish_logs(source)),
                json_dumps(stored_product),
                str(product.get("created_at") or source.get("created_at") or now),
                now,
                in_library_flag,
            ),
        )
        self._upsert_drafts(conn, product_id, product, now)
        self._upsert_media(conn, product_id, product, now)
        if previous is not None:
            for record in conn.execute(
                "SELECT draft_id, platform, site, status, draft_json FROM platform_drafts WHERE product_id = ?",
                (product_id,),
            ).fetchall():
                before = json_loads(record["draft_json"], {})
                after = invalidate_source_changes(
                    previous,
                    stored_product,
                    before,
                    copy_if_unchanged=False,
                )
                if after is not before and after != before:
                    summary_json = _draft_list_summary_json(
                        after,
                        primary_platform=str(record["platform"] or ""),
                        primary_site=str(record["site"] or ""),
                        raw_status=str(record["status"] or ""),
                    )
                    conn.execute(
                        "UPDATE platform_drafts SET draft_json = ?, list_summary_json = ?, updated_at = ? WHERE draft_id = ?",
                        (json_dumps(after), summary_json, now, record["draft_id"]),
                    )
        return product_id

    def upsert_product_model(self, product: dict[str, Any]) -> str:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                product_id = self._upsert_product_model_in_connection(
                    conn,
                    product,
                )
                conn.commit()
        return product_id

    def _upsert_drafts(
        self,
        conn: sqlite3.Connection,
        product_id: str,
        product: dict[str, Any],
        now: str,
    ) -> None:
        drafts = _dict(product.get("drafts"))
        for platform, draft_raw in drafts.items():
            draft = _dict(draft_raw)
            if platform not in PLATFORMS or not draft:
                continue
            if not _draft_should_persist(draft):
                continue
            draft_id = draft_identity(draft)
            draft["draft_id"] = draft_id
            draft["platform"] = platform
            draft["platforms"] = _draft_platforms(draft, platform)
            draft = normalize_platform_draft(
                draft,
                platform,
                {"product_id": product_id},
            )
            declared_product_id = str(
                draft.get("source_product_id") or draft.get("product_id") or ""
            ).strip()
            if declared_product_id and declared_product_id != product_id:
                raise ValueError(
                    f"草稿 {draft_id} 声明商品 {declared_product_id}，不能保存到商品 {product_id}。"
                )
            existing = conn.execute(
                "SELECT product_id, draft_json FROM platform_drafts WHERE draft_id = ?",
                (draft_id,),
            ).fetchone()
            if existing and str(existing["product_id"] or "") != product_id:
                raise ValueError(
                    f"草稿 {draft_id} 已绑定商品 {existing['product_id']}，禁止静默换绑到商品 {product_id}。"
                )
            draft = retain_sku_publications(
                _load_current_draft_json(existing["draft_json"]) if existing else {},
                draft,
            )
            site = str(draft.get("site") or draft.get("site_id") or "").strip()
            status_val = _draft_status(draft)
            stored_draft_payload = _draft_storage_payload(draft)
            summary_json = _draft_list_summary_json(
                stored_draft_payload,
                primary_platform=platform,
                primary_site=site,
                raw_status=status_val,
            )
            conn.execute(
                """
                INSERT INTO platform_drafts (
                    draft_id, product_id, platform, site, status, draft_json,
                    created_at, updated_at, list_summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    platform=excluded.platform,
                    site=excluded.site,
                    status=excluded.status,
                    draft_json=excluded.draft_json,
                    list_summary_json=excluded.list_summary_json,
                    updated_at=excluded.updated_at
                WHERE platform_drafts.platform IS NOT excluded.platform
                   OR platform_drafts.site IS NOT excluded.site
                   OR platform_drafts.status IS NOT excluded.status
                   OR platform_drafts.draft_json IS NOT excluded.draft_json
                   OR platform_drafts.list_summary_json IS NOT excluded.list_summary_json
                """,
                (
                    draft_id,
                    product_id,
                    platform,
                    site,
                    status_val,
                    json_dumps(stored_draft_payload),
                    now,
                    now,
                    summary_json,
                ),
            )

    def _upsert_media(
        self,
        conn: sqlite3.Connection,
        product_id: str,
        product: dict[str, Any],
        now: str,
    ) -> None:
        pool = _image_pool(product)
        asset_ids = [
            str(item.get("id") or f"image_{index + 1}").strip() or f"image_{index + 1}"
            for index, item in enumerate(pool)
        ]
        if asset_ids:
            placeholders = ",".join("?" for _ in asset_ids)
            conn.execute(
                f"DELETE FROM media_assets WHERE product_id = ? AND asset_id NOT IN ({placeholders})",
                (product_id, *asset_ids),
            )
        else:
            conn.execute("DELETE FROM media_assets WHERE product_id = ?", (product_id,))
        for index, item in enumerate(pool):
            asset_id = (
                str(item.get("id") or f"image_{index + 1}").strip()
                or f"image_{index + 1}"
            )
            width = _int_or_none(item.get("width"))
            height = _int_or_none(item.get("height"))
            conn.execute(
                """
                INSERT INTO media_assets (
                    product_id, asset_id, url, local_path, preview_url, width, height,
                    size_label, asset_type, origin, platforms_json, is_main, selected,
                    sort_order, raw_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(product_id, asset_id) DO UPDATE SET
                    url=excluded.url,
                    local_path=excluded.local_path,
                    preview_url=excluded.preview_url,
                    width=excluded.width,
                    height=excluded.height,
                    size_label=excluded.size_label,
                    asset_type=excluded.asset_type,
                    origin=excluded.origin,
                    platforms_json=excluded.platforms_json,
                    is_main=excluded.is_main,
                    selected=excluded.selected,
                    sort_order=excluded.sort_order,
                    raw_json=excluded.raw_json,
                    updated_at=excluded.updated_at
                """,
                (
                    product_id,
                    asset_id,
                    str(item.get("url") or ""),
                    str(item.get("path") or item.get("local_path") or ""),
                    str(
                        item.get("preview_url")
                        or item.get("url")
                        or item.get("path")
                        or ""
                    ),
                    width,
                    height,
                    str(
                        item.get("size_label")
                        or (f"{width} x {height}" if width and height else "")
                    ),
                    str(item.get("usage") or item.get("type") or ""),
                    str(item.get("origin") or ""),
                    json_dumps(_list(item.get("platforms"))),
                    1 if item.get("is_main") else 0,
                    1 if item.get("selected") else 0,
                    int(
                        item.get("order")
                        if str(item.get("order") or "").isdigit()
                        else index
                    ),
                    json_dumps(item),
                    now,
                    now,
                ),
            )

    def load_product_model(self, product_id: str, *, include_drafts: bool = True) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM products WHERE product_id = ?", (product_id,)
            ).fetchone()
            if not row:
                return {}
            product = json_loads(row["product_json"], {})
            if not isinstance(product, dict):
                product = {}
            product = migrate_product_description(product)
            if product.get("schema_version") == 4:
                all_drafts = [json_loads(item[0], {}) for item in conn.execute(
                    "SELECT draft_json FROM platform_drafts WHERE product_id = ?", (product_id,))]
                product, _, _ = migrate_source_facts(product, all_drafts)
            product["product_id"] = row["product_id"]
            product["updated_at"] = row["updated_at"]
            product["created_at"] = row["created_at"]
            product["drafts"] = self._load_drafts(conn, row["product_id"]) if include_drafts else {}
            product.setdefault("source", {})
            if isinstance(product["source"], dict):
                product["source"]["image_pool"] = self._load_media(
                    conn, row["product_id"]
                )
            return product

    def _load_drafts(
        self,
        conn: sqlite3.Connection,
        product_id: str,
    ) -> dict[str, Any]:
        drafts: dict[str, Any] = {}
        for row in conn.execute(
            """
            SELECT * FROM platform_drafts
            WHERE product_id = ?
            ORDER BY CASE WHEN status = 'published' THEN 1 ELSE 0 END ASC, updated_at DESC
            """,
            (product_id,),
        ):
            platform = str(row["platform"])
            if platform in drafts:
                continue
            draft = _load_current_draft_json(row["draft_json"])
            draft_id = (
                row["draft_id"]
                if "draft_id" in row.keys()
                else str(draft.get("draft_id") or "")
            )
            draft.update(
                {
                    "draft_id": draft_id,
                    "product_id": row["product_id"],
                    "platform": platform,
                    "platforms": _draft_platforms(draft, platform),
                    "status": row["status"],
                    "site": row["site"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            )
            draft = normalize_platform_draft(
                draft,
                platform,
                {"product_id": row["product_id"]},
                copy_inputs=False,
            )
            drafts[platform] = draft
        return drafts

    @staticmethod
    def _draft_from_row(row: sqlite3.Row) -> dict[str, Any]:
        draft = _load_current_draft_json(row["draft_json"])
        draft.update(
            {
                "draft_id": row["draft_id"],
                "product_id": row["product_id"],
                "source_product_id": draft.get("source_product_id")
                or row["product_id"],
                "platform": row["platform"],
                "platforms": _draft_platforms(draft, row["platform"]),
                "site": row["site"],
                "status": row["status"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        )
        return normalize_platform_draft(
            draft,
            str(row["platform"]),
            {"product_id": row["product_id"]},
            copy_inputs=False,
        )

    def load_draft_model(self, draft_id: str) -> dict[str, Any]:
        draft_id = (
            _slug(str(draft_id or "").strip()) if str(draft_id or "").strip() else ""
        )
        if not draft_id:
            return {}
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM platform_drafts WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            return self._draft_from_row(row) if row else {}

    def load_product_for_draft(self, draft_id: str) -> dict[str, Any]:
        draft = self.load_draft_model(draft_id)
        if not draft:
            return {}
        product = self.load_product_model(str(draft.get("product_id") or ""))
        if not product:
            return {}
        platform = str(draft.get("platform") or "").strip()
        if platform in PLATFORMS:
            product.setdefault("drafts", {})
            if isinstance(product["drafts"], dict):
                product["drafts"][platform] = draft
            product["current_draft_id"] = draft.get("draft_id")
            product["current_draft_platform"] = platform
        return product

    def published_sku_ids_for_product(self, product_id: str) -> set[str]:
        """返回该商品在任意平台草稿中已有非空 publications（已发布/待确认）的 sku_id 集合。"""
        cleaned = _slug(str(product_id or "").strip())
        if not cleaned:
            return set()
        published: set[str] = set()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT json_extract(s.value, '$.sku_id') AS sku_id,
                       json_extract(s.value, '$.publications') AS publications_json
                FROM platform_drafts d,
                     json_each(
                         CASE WHEN json_type(d.draft_json, '$.sku_items') = 'array'
                              THEN d.draft_json -> '$.sku_items' ELSE json('[]') END
                     ) s
                WHERE d.product_id = ?
                  AND s.type = 'object'
                  AND json_type(s.value, '$.publications') = 'object'
                  AND json_extract(s.value, '$.publications') != '{}'
                """,
                (cleaned,),
            ).fetchall()
        for row in rows:
            sku_id = str(row["sku_id"] or "").strip()
            pubs = json_loads(row["publications_json"], {})
            if sku_id and isinstance(pubs, dict) and any(bool(v) for v in pubs.values()):
                published.add(sku_id)
        return published

    def draft_product_ids(self, draft_ids: Iterable[str]) -> dict[str, str]:
        """批量查询草稿对应的 product_id，避免为获取归属而读取完整 draft_json。"""
        pairs: list[tuple[str, str]] = []
        slugs: list[str] = []
        seen_slugs: set[str] = set()
        for raw_id in draft_ids:
            cleaned = str(raw_id or "").strip()
            if not cleaned:
                continue
            slug_id = _slug(cleaned)
            pairs.append((cleaned, slug_id))
            if slug_id not in seen_slugs:
                seen_slugs.add(slug_id)
                slugs.append(slug_id)
        if not slugs:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT draft_id, product_id
                FROM platform_drafts
                WHERE draft_id IN (SELECT value FROM json_each(?))
                """,
                (json_dumps(slugs),),
            ).fetchall()
        by_slug = {
            str(row["draft_id"] or ""): str(row["product_id"] or "")
            for row in rows
        }
        result: dict[str, str] = {}
        for cleaned, slug_id in pairs:
            product_id = by_slug.get(slug_id)
            if product_id:
                result[cleaned] = product_id
                result[slug_id] = product_id
        return result

    def delete_draft_models(
        self,
        draft_ids: Iterable[str],
        *,
        delete_products: bool = False,
    ) -> dict[str, list[str]]:
        """在单个写事务内批量删除草稿；可选一并删除严格 1 对 1 的在库采集商品，并清理孤儿商品。"""
        ordered_pairs: list[tuple[str, str]] = []
        slugs: list[str] = []
        seen_slugs: set[str] = set()
        for raw_id in draft_ids:
            cleaned = str(raw_id or "").strip()
            if not cleaned:
                continue
            slug_id = _slug(cleaned)
            if slug_id in seen_slugs:
                continue
            seen_slugs.add(slug_id)
            ordered_pairs.append((cleaned, slug_id))
            slugs.append(slug_id)
        if not ordered_pairs:
            return {
                "deleted_ids": [],
                "missing_ids": [],
                "affected_product_ids": [],
                "deleted_product_ids": [],
                "skipped_product_ids": [],
            }
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    """
                    SELECT draft_id, product_id
                    FROM platform_drafts
                    WHERE draft_id IN (SELECT value FROM json_each(?))
                    """,
                    (json_dumps(slugs),),
                ).fetchall()
                existing_by_slug = {
                    str(row["draft_id"] or ""): str(row["product_id"] or "")
                    for row in rows
                }
                deleted_ids: list[str] = []
                deleted_slugs: list[str] = []
                missing_ids: list[str] = []
                affected_product_ids: list[str] = []
                seen_products: set[str] = set()
                for cleaned, slug_id in ordered_pairs:
                    if slug_id in existing_by_slug:
                        deleted_ids.append(cleaned)
                        deleted_slugs.append(slug_id)
                        product_id = existing_by_slug[slug_id]
                        if product_id and product_id not in seen_products:
                            seen_products.add(product_id)
                            affected_product_ids.append(product_id)
                    else:
                        missing_ids.append(cleaned)
                deleted_product_ids: list[str] = []
                skipped_product_ids: list[str] = []
                if delete_products and affected_product_ids:
                    product_rows = conn.execute(
                        """
                        SELECT p.product_id,
                               p.in_library,
                               json_type(p.product_json, '$.in_library') AS in_library_type,
                               (
                                   SELECT COUNT(*)
                                   FROM platform_drafts d
                                   WHERE d.product_id = p.product_id
                               ) AS draft_count
                        FROM products p
                        WHERE p.product_id IN (SELECT value FROM json_each(?))
                        """,
                        (json_dumps(affected_product_ids),),
                    ).fetchall()
                    meta_by_product = {
                        str(row["product_id"] or ""): (
                            int(row["in_library"]) if row["in_library"] is not None else 1,
                            str(row["in_library_type"] or ""),
                            int(row["draft_count"] or 0),
                        )
                        for row in product_rows
                    }
                    for product_id in affected_product_ids:
                        meta = meta_by_product.get(product_id)
                        if meta is None:
                            skipped_product_ids.append(product_id)
                            continue
                        in_library_col, in_library_type, draft_count = meta
                        in_library = in_library_col != 0 and in_library_type != "false"
                        if in_library and draft_count == 1:
                            deleted_product_ids.append(product_id)
                        else:
                            skipped_product_ids.append(product_id)
                if deleted_slugs:
                    conn.execute(
                        """
                        DELETE FROM platform_drafts
                        WHERE draft_id IN (SELECT value FROM json_each(?))
                        """,
                        (json_dumps(deleted_slugs),),
                    )
                if deleted_product_ids:
                    conn.execute(
                        """
                        DELETE FROM products
                        WHERE product_id IN (SELECT value FROM json_each(?))
                        """,
                        (json_dumps(deleted_product_ids),),
                    )
                remaining_affected_ids = (
                    [pid for pid in affected_product_ids if pid not in set(deleted_product_ids)]
                    if deleted_product_ids
                    else affected_product_ids
                )
                if remaining_affected_ids:
                    orphan_rows = conn.execute(
                        """
                        SELECT p.product_id
                        FROM products p
                        WHERE p.product_id IN (SELECT value FROM json_each(?))
                          AND json_type(p.product_json, '$.in_library') = 'false'
                          AND NOT EXISTS (
                              SELECT 1 FROM platform_drafts d WHERE d.product_id = p.product_id
                          )
                          AND NOT EXISTS (
                              SELECT 1 FROM publish_jobs j WHERE j.product_id = p.product_id
                          )
                        """,
                        (json_dumps(remaining_affected_ids),),
                    ).fetchall()
                    orphan_ids = [str(row["product_id"] or "") for row in orphan_rows if row["product_id"]]
                    if orphan_ids:
                        conn.execute(
                            """
                            DELETE FROM products
                            WHERE product_id IN (SELECT value FROM json_each(?))
                            """,
                            (json_dumps(orphan_ids),),
                        )
                conn.commit()
        return {
            "deleted_ids": deleted_ids,
            "missing_ids": missing_ids,
            "affected_product_ids": affected_product_ids,
            "deleted_product_ids": deleted_product_ids,
            "skipped_product_ids": skipped_product_ids,
        }

    def delete_draft_model(self, draft_id: str) -> bool:
        draft_id = str(draft_id or "").strip()
        if not draft_id:
            return False
        return bool(self.delete_draft_models([draft_id])["deleted_ids"])

    def update_sku_publication(
        self, draft_id: str, sku_id: str, target_key: str, publication: dict[str, Any], *, expected: dict | None = None
    ) -> None:
        """可信发布流程原子更新一行，保留同时编辑的内容和其他 SKU 的发布进度。"""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            stored = conn.execute(
                "SELECT platform, site, status, draft_json FROM platform_drafts WHERE draft_id = ?",
                (draft_id,),
            ).fetchone()
            if not stored:
                raise ValueError("发布草稿不存在")
            draft = _load_current_draft_json(stored["draft_json"])
            row = next(
                (
                    row
                    for row in draft.get("sku_items", [])
                    if row.get("sku_id") == sku_id
                ),
                None,
            )
            if not row:
                raise ValueError("发布 SKU 不存在")
            current = row.get("publications", {}).get(target_key, {})
            if expected is not None:
                # 除旧超时状态的展示迁移外，必须仍是查询开始时的回执。
                if any(current.get(key) != expected.get(key) for key in ("updated_at", "fingerprint", "result")):
                    return
                if current.get("status") != expected.get("status") and not (
                    current.get("status") == "failed" and expected.get("status") == "submission_paused"
                ):
                    return
            if publication.get("status") == "dispatching":
                if current.get("status") in {
                    "dispatching",
                    "outcome_unknown",
                    "pending_confirmation",
                    "needs_attention",
                }:
                    raise ValueError("SKU 已有未确认的发布操作，必须先确认远端结果")
            row.setdefault("publications", {})[target_key] = publication
            summary_json = _draft_list_summary_json(
                draft,
                primary_platform=str(stored["platform"] or ""),
                primary_site=str(stored["site"] or ""),
                raw_status=str(stored["status"] or ""),
            )
            conn.execute(
                "UPDATE platform_drafts SET draft_json = ?, list_summary_json = ?, updated_at = ? WHERE draft_id = ?",
                (json_dumps(draft), summary_json, utc_now(), draft_id),
            )
            conn.commit()

    def upsert_draft_model(
        self, product_id: str, platform: str, draft: dict[str, Any]
    ) -> str:
        now = utc_now()
        product_id = str(product_id or "").strip()
        platform = str(platform or "").strip().lower()
        draft = dict(_dict(draft))
        validate_platform_draft_root_fields(draft)
        draft_platform = str(draft.get("platform") or "").strip().lower()
        if draft_platform in PLATFORMS:
            platform = draft_platform
        if not product_id or platform not in PLATFORMS:
            return ""
        draft_id = draft_identity(draft)
        draft["draft_id"] = draft_id
        explicit_skus = {
            str(item.get("sku_id") or "").strip(): str(item.get("sku") or "").strip()
            for item in _list(draft.get("sku_items"))
            if isinstance(item, dict)
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            product_row = conn.execute(
                "SELECT json_extract(product_json, '$.sku_items') AS sku_items_json FROM products WHERE product_id = ?",
                (product_id,),
            ).fetchone()
            product_sku_items = (
                _list(json_loads(product_row["sku_items_json"], []))
                if product_row
                else []
            )
            draft = normalize_platform_draft(
                draft,
                platform,
                {"product_id": product_id, "sku_items": product_sku_items},
            )
            # 跨平台默认共用同一 master_sku；仅对未显式指定 SKU 编码的条目检查同平台占用并自动避让。
            needs_sku_dedup = any(
                isinstance(item, dict)
                and not explicit_skus.get(str(item.get("sku_id") or "").strip())
                for item in _list(draft.get("sku_items"))
            )
            taken_skus: set[str] = set()
            if needs_sku_dedup:
                other_sku_rows = conn.execute(
                    """
                    SELECT json_extract(s.value, '$.sku') AS sku
                    FROM platform_drafts d,
                         json_each(
                             CASE WHEN json_type(d.draft_json, '$.sku_items') = 'array'
                                  THEN d.draft_json -> '$.sku_items' ELSE json('[]') END
                         ) s
                    WHERE d.product_id = ? AND d.platform = ? AND d.draft_id != ?
                      AND s.type = 'object'
                    """,
                    (product_id, platform, draft_id),
                ).fetchall()
                taken_skus = {
                    str(row["sku"] or "").strip()
                    for row in other_sku_rows
                    if str(row["sku"] or "").strip()
                }
                history_job_rows = conn.execute(
                    "SELECT draft_id, payload_json FROM publish_jobs WHERE product_id = ?",
                    (product_id,),
                ).fetchall()
                for jrow in history_job_rows:
                    payload = json_loads(jrow["payload_json"], {})
                    if not isinstance(payload, dict):
                        continue
                    plat_state = _dict(_dict(payload.get("platforms")).get(platform))
                    if not plat_state:
                        continue
                    job_draft_id = str(plat_state.get("draft_id") or jrow["draft_id"] or "").strip()
                    if job_draft_id == draft_id:
                        continue
                    plat_status = str(plat_state.get("status") or "").strip().lower()
                    if plat_status not in _PUBLISH_SUCCESS_STATUSES and plat_status != "partial":
                        continue
                    result_obj = _dict(plat_state.get("result"))
                    for sku_row in _list(result_obj.get("sku_results")):
                        if not isinstance(sku_row, dict):
                            continue
                        for field in ("sku", "offer_id"):
                            code = str(sku_row.get(field) or "").strip()
                            if code:
                                taken_skus.add(code)
                    job_draft_obj = _dict(_dict(_dict(payload.get("product")).get("drafts")).get(platform))
                    for sku_row in _list(job_draft_obj.get("sku_items")):
                        if isinstance(sku_row, dict):
                            code = str(sku_row.get("sku") or "").strip()
                            if code:
                                taken_skus.add(code)
            if taken_skus:
                for item in _list(draft.get("sku_items")):
                    if not isinstance(item, dict):
                        continue
                    sku_id = str(item.get("sku_id") or "").strip()
                    current_sku = str(item.get("sku") or "").strip()
                    if not explicit_skus.get(sku_id) and current_sku in taken_skus:
                        item["sku"] = "SKU-" + sku_fingerprint([draft_id, sku_id])[:20].upper()
            draft["platform"] = platform
            draft["platforms"] = _draft_platforms(draft, platform)
            declared_product_id = str(
                draft.get("source_product_id") or draft.get("product_id") or ""
            ).strip()
            if declared_product_id and declared_product_id != product_id:
                raise ValueError(
                    f"草稿 {draft_id} 声明商品 {declared_product_id}，不能保存到商品 {product_id}。"
                )
            existing = conn.execute(
                "SELECT product_id, draft_json FROM platform_drafts WHERE draft_id = ?",
                (draft_id,),
            ).fetchone()
            if existing and str(existing["product_id"] or "") != product_id:
                raise ValueError(
                    f"草稿 {draft_id} 已绑定商品 {existing['product_id']}，禁止静默换绑到商品 {product_id}。"
                )
            draft = retain_sku_publications(
                _load_current_draft_json(existing["draft_json"]) if existing else {},
                draft,
            )
            site = str(draft.get("site") or draft.get("site_id") or "").strip()
            status_val = _draft_status(draft)
            stored_draft_payload = _draft_storage_payload(draft)
            summary_json = _draft_list_summary_json(
                stored_draft_payload,
                primary_platform=platform,
                primary_site=site,
                raw_status=status_val,
            )
            conn.execute(
                """
                INSERT INTO platform_drafts (
                    draft_id, product_id, platform, site, status, draft_json,
                    created_at, updated_at, list_summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    platform=excluded.platform,
                    site=excluded.site,
                    status=excluded.status,
                    draft_json=excluded.draft_json,
                    list_summary_json=excluded.list_summary_json,
                    updated_at=excluded.updated_at
                """,
                (
                    draft_id,
                    product_id,
                    platform,
                    site,
                    status_val,
                    json_dumps(stored_draft_payload),
                    str(draft.get("created_at") or now),
                    now,
                    summary_json,
                ),
            )
            conn.commit()
        return draft_id

    def update_draft_precheck_if_current(
        self,
        draft_id: str,
        expected_updated_at: str,
        draft: dict[str, Any],
    ) -> bool:
        """仅当草稿版本未变时同步派生预检投影，不改 updated_at，不覆盖并发业务编辑。"""
        clean_id = str(draft_id or "").strip()
        expected = str(expected_updated_at or "").strip()
        if not clean_id or not expected:
            return False
        draft_copy = dict(_dict(draft))
        validate_platform_draft_root_fields(draft_copy)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT product_id, platform, updated_at, draft_json FROM platform_drafts WHERE draft_id = ?",
                (clean_id,),
            ).fetchone()
            if not existing or str(existing["updated_at"] or "").strip() != expected:
                conn.rollback()
                return False
            product_id = str(existing["product_id"] or "").strip()
            platform = str(existing["platform"] or draft_copy.get("platform") or "").strip().lower()
            if not product_id or platform not in PLATFORMS:
                conn.rollback()
                return False
            product_row = conn.execute(
                "SELECT json_extract(product_json, '$.sku_items') AS sku_items_json FROM products WHERE product_id = ?",
                (product_id,),
            ).fetchone()
            product_sku_items = (
                _list(json_loads(product_row["sku_items_json"], []))
                if product_row
                else []
            )
            normalized = normalize_platform_draft(
                draft_copy,
                platform,
                {"product_id": product_id, "sku_items": product_sku_items},
            )
            normalized["draft_id"] = clean_id
            normalized["platform"] = platform
            normalized["platforms"] = _draft_platforms(normalized, platform)
            normalized = retain_sku_publications(
                _load_current_draft_json(existing["draft_json"]),
                normalized,
            )
            site = str(normalized.get("site") or normalized.get("site_id") or "").strip()
            status_val = _draft_status(normalized)
            stored_payload = _draft_storage_payload(normalized)
            summary_json = _draft_list_summary_json(
                stored_payload,
                primary_platform=platform,
                primary_site=site,
                raw_status=status_val,
            )
            cursor = conn.execute(
                """
                UPDATE platform_drafts
                SET status = ?, draft_json = ?, list_summary_json = ?
                WHERE draft_id = ? AND updated_at = ?
                """,
                (
                    status_val,
                    json_dumps(stored_payload),
                    summary_json,
                    clean_id,
                    expected,
                ),
            )
            updated = int(cursor.rowcount or 0) > 0
            if updated:
                conn.commit()
            else:
                conn.rollback()
            return updated

    def _load_media(
        self, conn: sqlite3.Connection, product_id: str
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM media_assets WHERE product_id = ? ORDER BY sort_order ASC, id ASC",
            (product_id,),
        ).fetchall()
        items = []
        for row in rows:
            item = json_loads(row["raw_json"], {})
            if not isinstance(item, dict):
                item = {}
            item.update(
                {
                    "id": row["asset_id"],
                    "url": row["url"],
                    "path": row["local_path"],
                    "preview_url": row["preview_url"],
                    "width": row["width"],
                    "height": row["height"],
                    "size_label": row["size_label"],
                    "usage": row["asset_type"],
                    "origin": row["origin"],
                    "platforms": json_loads(row["platforms_json"], []),
                    "is_main": bool(row["is_main"]),
                    "selected": bool(row["selected"]),
                    "order": row["sort_order"],
                }
            )
            items.append(item)
        return items

    def draft_publish_states(self, draft_ids: list[str]) -> dict[str, str]:
        """批量查询指定草稿当前的真实发布态（unpublished / publishing / publish_failed / published）。"""
        unique_ids = list(dict.fromkeys(_slug(str(item or "").strip()) for item in draft_ids if str(item or "").strip()))
        if not unique_ids:
            return {}
        with self._connect() as conn:
            jobs_by_draft = self._load_draft_publish_jobs_map(conn, unique_ids)
            rows = conn.execute(
                """
                SELECT d.draft_id, d.platform, d.site, d.status,
                       coalesce(nullif(json_extract(d.draft_json, '$.publish_status'), ''),
                                json_extract(d.draft_json, '$.publishStatus'), '') AS publish_status,
                       (SELECT json_group_array(json_object(
                           'platform', json_extract(t.value, '$.platform'),
                           'site', coalesce(json_extract(t.value, '$.site'), json_extract(t.value, '$.site_id')),
                           'status', json_extract(t.value, '$.status'),
                           'publish_status', coalesce(nullif(json_extract(t.value, '$.publish_status'), ''), json_extract(t.value, '$.publishStatus'))
                        )) FROM json_each(d.draft_json, CASE WHEN json_type(d.draft_json, '$.target_sites') = 'array'
                                 THEN '$.target_sites' ELSE '$.targetSites' END) t WHERE t.type = 'object') AS markets
                FROM platform_drafts d
                WHERE d.draft_id IN (SELECT value FROM json_each(?))
                """,
                (json_dumps(unique_ids),),
            ).fetchall()
        states: dict[str, str] = {}
        for row in rows:
            targets = json_loads(row["markets"], []) or [{"platform": row["platform"], "site": row["site"]}]
            publish_state, _, _ = _resolve_draft_publish_state(
                draft_status=row["status"],
                draft_publish_status=row["publish_status"],
                primary_platform=row["platform"],
                targets=targets,
                job_entries=jobs_by_draft.get(row["draft_id"], []),
            )
            states[str(row["draft_id"])] = publish_state
        return states

    def _backfill_missing_publish_job_summaries(
        self,
        conn: sqlite3.Connection,
        missing_rows: list[tuple[str, str, str]],
    ) -> dict[str, dict[str, Any]]:
        """仅对存量空摘要 publish_jobs 按需从 payload_json 惰性计算并回填（不改 updated_at）。"""
        if not missing_rows:
            return {}
        meta_by_id = {
            job_id: (draft_id, platform)
            for job_id, draft_id, platform in missing_rows
        }
        placeholders = ",".join("?" for _ in meta_by_id)
        raw_records = conn.execute(
            f"SELECT job_id, payload_json FROM publish_jobs WHERE job_id IN ({placeholders})",
            tuple(meta_by_id.keys()),
        ).fetchall()
        summaries: dict[str, dict[str, Any]] = {}
        updates: list[tuple[str, str]] = []
        for record in raw_records:
            job_id = str(record["job_id"] or "")
            fallback_draft_id, fallback_platform = meta_by_id[job_id]
            state_obj = json_loads(record["payload_json"], {})
            summary = build_publish_job_platform_summary(
                state_obj,
                fallback_draft_id=fallback_draft_id,
                fallback_platform=fallback_platform,
            )
            summaries[job_id] = summary
            updates.append((json_dumps(summary), job_id))
        if updates:
            try:
                with self._write_lock:
                    with self._connect() as write_conn:
                        write_conn.execute("BEGIN IMMEDIATE")
                        write_conn.executemany(
                            "UPDATE publish_jobs SET platform_summary_json = ? WHERE job_id = ?",
                            updates,
                        )
                        write_conn.commit()
            except Exception:
                # 懒回填写库失败不影响本次只读响应。
                pass
        return summaries

    def _load_publish_job_summaries(
        self,
        conn: sqlite3.Connection,
        *,
        product_ids: list[str] | None = None,
    ) -> list[tuple[sqlite3.Row, dict[str, Any]]]:
        """按时间倒序读取 publish_jobs 轻量列与 platform_summary_json（绝不扫描 payload_json）。"""
        if product_ids is not None:
            unique_pids = list(dict.fromkeys(str(item or "").strip() for item in product_ids if str(item or "").strip()))
            if not unique_pids:
                return []
            rows = conn.execute(
                """
                SELECT job_id, product_id, draft_id, platform, status, platform_summary_json
                FROM publish_jobs
                WHERE product_id IN (SELECT value FROM json_each(?))
                ORDER BY updated_at DESC, created_at DESC, rowid DESC
                """,
                (json_dumps(unique_pids),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT job_id, product_id, draft_id, platform, status, platform_summary_json
                FROM publish_jobs
                ORDER BY updated_at DESC, created_at DESC, rowid DESC
                """
            ).fetchall()
        if not rows:
            return []
        parsed: dict[str, dict[str, Any]] = {}
        missing: list[tuple[str, str, str]] = []
        for row in rows:
            job_id = str(row["job_id"] or "")
            raw_summary = str(row["platform_summary_json"] or "").strip()
            summary = json_loads(raw_summary, None) if raw_summary else None
            if (
                isinstance(summary, dict)
                and summary.get("v") == _PUBLISH_JOB_SUMMARY_VERSION
                and isinstance(summary.get("entries"), list)
            ):
                parsed[job_id] = summary
            else:
                missing.append(
                    (job_id, str(row["draft_id"] or ""), str(row["platform"] or ""))
                )
        if missing:
            parsed.update(self._backfill_missing_publish_job_summaries(conn, missing))
        return [(row, parsed.get(str(row["job_id"] or ""), {})) for row in rows]

    def _load_draft_publish_jobs_map(
        self,
        conn: sqlite3.Connection,
        draft_ids: list[str] | None = None,
        *,
        preloaded_jobs: list[tuple[sqlite3.Row, dict[str, Any]]] | None = None,
    ) -> dict[str, list[tuple[str, str]]]:
        """按时间倒序读取草稿关联的发布任务平台状态（同时覆盖单平台与多平台合批任务）。"""
        draft_id_set: set[str] | None = None
        if draft_ids is not None:
            unique_ids = [str(item or "").strip() for item in draft_ids if str(item or "").strip()]
            if not unique_ids:
                return {}
            draft_id_set = set(unique_ids)
        job_rows = preloaded_jobs if preloaded_jobs is not None else self._load_publish_job_summaries(conn)
        result: dict[str, list[tuple[str, str]]] = {}
        for row, summary in job_rows:
            row_draft_id = str(row["draft_id"] or "").strip()
            row_platform = str(row["platform"] or "").strip().lower()
            row_status = str(row["status"] or "")
            has_platforms = bool(summary.get("has_platforms"))
            entries = summary.get("entries") if isinstance(summary.get("entries"), list) else []
            if has_platforms:
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    entry_draft_id = str(entry.get("draft_id") or row_draft_id or "").strip()
                    if not entry_draft_id:
                        continue
                    if draft_id_set is not None and entry_draft_id not in draft_id_set:
                        continue
                    entry_platform = str(entry.get("platform") or row_platform or "").strip().lower()
                    status_val = _normalize_platform_job_status(entry.get("status"), row_status)
                    if not status_val:
                        continue
                    result.setdefault(entry_draft_id, []).append((entry_platform, status_val))
            elif row_draft_id:
                if draft_id_set is not None and row_draft_id not in draft_id_set:
                    continue
                status_val = _normalize_platform_job_status("", row_status)
                if not status_val:
                    continue
                result.setdefault(row_draft_id, []).append((row_platform, status_val))
        return result

    def list_product_records(self, limit: int = 2000, *, list_only: bool = False) -> list[dict[str, Any]]:
        with self._connect() as conn:
            detail_column = "" if list_only else "p.product_json -> '$.publish_preview.mercadolibre.ok' AS precheck_json,"
            rows = conn.execute(
                f"""
                SELECT p.product_id, p.title, p.source_platform, p.source_url, p.collect_status,
                       p.created_at, p.updated_at, {detail_column}
                       (
                         SELECT coalesce(nullif(m.local_path, ''), nullif(m.preview_url, ''), m.url) FROM media_assets m
                         WHERE m.product_id = p.product_id
                         ORDER BY m.is_main DESC, m.sort_order ASC, m.id ASC
                         LIMIT 1
                       ) AS main_image
                FROM products p
                WHERE p.in_library != 0
                ORDER BY p.updated_at DESC
                LIMIT ?
                """,
                (max(1, int(limit or 2000)),),
            ).fetchall()
            if list_only:
                product_ids = [row["product_id"] for row in rows]
                draft_summary_rows = conn.execute(
                    """
                    SELECT d.draft_id, d.product_id, d.platform, d.site, d.status, d.list_summary_json
                    FROM platform_drafts d
                    WHERE d.product_id IN (SELECT value FROM json_each(?))
                    """,
                    (json_dumps(product_ids),),
                ).fetchall() if product_ids else []
                parsed_draft_summaries: dict[str, dict[str, Any]] = {}
                missing_draft_summaries: list[tuple[str, str, str, str]] = []
                for drow in draft_summary_rows:
                    draft_id = str(drow["draft_id"] or "")
                    raw_summary = str(drow["list_summary_json"] or "").strip()
                    summary_obj = json_loads(raw_summary, None) if raw_summary else None
                    if isinstance(summary_obj, dict) and summary_obj.get("v") == _DRAFT_LIST_SUMMARY_VERSION:
                        parsed_draft_summaries[draft_id] = summary_obj
                    else:
                        missing_draft_summaries.append(
                            (
                                draft_id,
                                str(drow["platform"] or ""),
                                str(drow["site"] or ""),
                                str(drow["status"] or ""),
                            )
                        )
                if missing_draft_summaries:
                    parsed_draft_summaries.update(
                        self._backfill_missing_draft_summaries(conn, missing_draft_summaries)
                    )
                # 单次轻量读取 publish_jobs 摘要：同时服务草稿发布态与历史已发布平台统计（绝不扫描 payload_json）。
                all_job_summaries = self._load_publish_job_summaries(conn) if product_ids else []
                jobs_by_draft = self._load_draft_publish_jobs_map(
                    conn,
                    [row["draft_id"] for row in draft_summary_rows],
                    preloaded_jobs=all_job_summaries,
                )
                product_id_set = set(product_ids)
                product_summary: dict[str, dict[str, Any]] = {}
                for drow in draft_summary_rows:
                    pid = str(drow["product_id"] or "")
                    info = product_summary.setdefault(
                        pid,
                        {
                            "draft_count": 0,
                            "platforms": [],
                            "published_platforms": [],
                            "published_count": 0,
                            "publishing_count": 0,
                            "failed_count": 0,
                        },
                    )
                    info["draft_count"] += 1
                    draft_id = str(drow["draft_id"] or "")
                    draft_summary = parsed_draft_summaries.get(draft_id) or {}
                    raw_targets = draft_summary.get("targets") if isinstance(draft_summary.get("targets"), list) else []
                    targets = [
                        {
                            "platform": t.get("platform"),
                            "site": t.get("site"),
                            "status": t.get("status"),
                            "publish_status": t.get("publish_status"),
                        }
                        for t in raw_targets
                        if isinstance(t, dict)
                    ] or [{"platform": drow["platform"], "site": drow["site"]}]
                    draft_platforms = _draft_platforms({"target_sites": targets}, drow["platform"])
                    for plat in draft_platforms:
                        if plat not in info["platforms"]:
                            info["platforms"].append(plat)
                    publish_state, _, _ = _resolve_draft_publish_state(
                        draft_status=drow["status"],
                        draft_publish_status=draft_summary.get("publish_status"),
                        primary_platform=drow["platform"],
                        targets=targets,
                        job_entries=jobs_by_draft.get(draft_id, []),
                    )
                    if publish_state == "published":
                        info["published_count"] += 1
                        for plat in draft_platforms:
                            if plat not in info["published_platforms"]:
                                info["published_platforms"].append(plat)
                    elif publish_state == "publishing":
                        info["publishing_count"] += 1
                    elif publish_state == "publish_failed":
                        info["failed_count"] += 1
                # 同步查历史成功发布任务：即使已发布草稿被删，采集箱仍记住已发布平台，避免退回“未推草稿”导致重复铺货。
                for jrow, jsummary in all_job_summaries:
                    pid = str(jrow["product_id"] or "")
                    if not pid or pid not in product_id_set:
                        continue
                    row_platform = str(jrow["platform"] or "").strip().lower()
                    row_status = str(jrow["status"] or "")
                    entries = jsummary.get("entries") if isinstance(jsummary.get("entries"), list) else []
                    candidates = (
                        [
                            (
                                str(entry.get("platform") or row_platform or "").strip().lower(),
                                str(entry.get("status") or ""),
                            )
                            for entry in entries
                            if isinstance(entry, dict)
                        ]
                        if (jsummary.get("has_platforms") and entries)
                        else [(row_platform, "")]
                    )
                    for plat, plat_status in candidates:
                        status_val = _normalize_platform_job_status(plat_status, row_status)
                        if not plat or status_val not in _PUBLISH_SUCCESS_STATUSES:
                            continue
                        info = product_summary.setdefault(
                            pid,
                            {
                                "draft_count": 0,
                                "platforms": [],
                                "published_platforms": [],
                                "published_count": 0,
                                "publishing_count": 0,
                                "failed_count": 0,
                            },
                        )
                        if plat not in info["published_platforms"]:
                            info["published_platforms"].append(plat)
                result_rows: list[dict[str, Any]] = []
                for row in rows:
                    summary = product_summary.get(row["product_id"]) or {
                        "draft_count": 0,
                        "platforms": [],
                        "published_platforms": [],
                        "published_count": 0,
                        "publishing_count": 0,
                        "failed_count": 0,
                    }
                    has_published = summary["published_count"] > 0 or bool(summary["published_platforms"])
                    if has_published and summary["published_count"] == 0:
                        summary["published_count"] = len(summary["published_platforms"])
                    library_stage = (
                        "published"
                        if has_published
                        else ("unclaimed" if summary["draft_count"] == 0 else "claimed")
                    )
                    result_rows.append(
                        {
                            **dict(row),
                            "main_image": row["main_image"] or "",
                            "product_file_path": f"sqlite://products/{row['product_id']}",
                            **summary,
                            "library_stage": library_stage,
                        }
                    )
                return result_rows
            # 工作台需要每个平台当前草稿的进度，只为本页商品批量投影进度所用字段。
            draft_rows = conn.execute("""
                WITH ranked AS (
                    SELECT rowid AS draft_row, row_number() OVER (
                        PARTITION BY product_id, platform
                        ORDER BY (status='published'), updated_at DESC, rowid
                    ) AS position FROM platform_drafts WHERE product_id IN (SELECT value FROM json_each(?))
                )
                SELECT d.product_id, d.platform, d.site, d.status,
                       d.draft_json -> '$.enabled' AS enabled_json,
                       json_extract(d.draft_json, '$.title') AS title,
                       coalesce(nullif(json_extract(d.draft_json, '$.publish_status'), ''),
                                json_extract(d.draft_json, '$.publishStatus')) AS publish_status,
                       CASE WHEN d.platform='mercadolibre' THEN d.draft_json -> '$.pricing.targets' END AS pricing_targets,
                       (SELECT json_object('category_id',
                                CASE WHEN json_type(t.value, '$.category_id') IS NOT NULL
                                     THEN json_extract(t.value, '$.category_id') ELSE json_extract(t.value, '$.categoryId') END,
                                'attributes', t.value -> '$.attributes')
                        FROM json_each(d.draft_json, CASE WHEN json_type(d.draft_json, '$.target_sites')='array'
                                    THEN '$.target_sites' ELSE '$.targetSites' END) t
                        WHERE t.type='object' ORDER BY t.key LIMIT 1) AS primary_target
                FROM ranked JOIN platform_drafts d ON d.rowid=ranked.draft_row WHERE ranked.position=1
            """, (json_dumps([row["product_id"] for row in rows]),)).fetchall()
        drafts_by_product: dict[str, dict[str, Any]] = {}
        for draft in draft_rows:
            platform = draft["platform"]
            summary = normalize_platform_draft({
                "title": draft["title"], "site": draft["site"], "status": draft["status"],
                "enabled": json_loads(draft["enabled_json"], True), "publish_status": draft["publish_status"],
                "pricing": {"targets": json_loads(draft["pricing_targets"], {})},
                "target_sites": [json_loads(draft["primary_target"], {})],
            }, platform)
            drafts_by_product.setdefault(draft["product_id"], {})[platform] = summary
        return [_record_from_row(row, drafts_by_product.get(row["product_id"], {})) for row in rows]

    def catalog_list_version_tokens(self) -> tuple[Any, ...]:
        """O(1) 轻量聚合令牌（绝不扫描 draft_json / product_json / payload_json），供采集箱与草稿箱强校验 ETag 共用。"""
        with self._connect() as conn:
            d_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(updated_at), ''), COALESCE(SUM(length(list_summary_json)), 0), "
                "COALESCE(MAX(json_extract(list_summary_json, '$.precheck_checked_at')), '') "
                "FROM platform_drafts"
            ).fetchone()
            p_row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(in_library), 0), COALESCE(MAX(updated_at), '') FROM products"
            ).fetchone()
            m_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM media_assets"
            ).fetchone()
            j_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(updated_at), ''), COALESCE(SUM(length(platform_summary_json)), 0) FROM publish_jobs"
            ).fetchone()
        return (
            int(d_row[0] or 0),
            str(d_row[1] or ""),
            int(d_row[2] or 0),
            str(d_row[3] or ""),
            int(p_row[0] or 0),
            int(p_row[1] or 0),
            str(p_row[2] or ""),
            int(m_row[0] or 0),
            str(m_row[1] or ""),
            int(j_row[0] or 0),
            str(j_row[1] or ""),
            int(j_row[2] or 0),
        )

    def draft_list_version_tokens(self) -> tuple[Any, ...]:
        """兼容入口：返回与采集箱共用的 O(1) 轻量聚合令牌。"""
        return self.catalog_list_version_tokens()

    def _backfill_missing_draft_summaries(
        self,
        conn: sqlite3.Connection,
        missing_rows: list[tuple[str, str, str, str]],
    ) -> dict[str, dict[str, Any]]:
        """仅对存量空摘要旧行按需从 draft_json 惰性计算并回填 list_summary_json（不改 updated_at）。"""
        if not missing_rows:
            return {}
        meta_by_id = {
            draft_id: (platform, site, raw_status)
            for draft_id, platform, site, raw_status in missing_rows
        }
        placeholders = ",".join("?" for _ in meta_by_id)
        raw_records = conn.execute(
            f"SELECT draft_id, draft_json FROM platform_drafts WHERE draft_id IN ({placeholders})",
            tuple(meta_by_id.keys()),
        ).fetchall()
        summaries: dict[str, dict[str, Any]] = {}
        updates: list[tuple[str, str]] = []
        for record in raw_records:
            draft_id = str(record["draft_id"] or "")
            platform, site, raw_status = meta_by_id[draft_id]
            draft_obj = json_loads(record["draft_json"], {})
            summary = build_draft_list_summary(
                draft_obj,
                primary_platform=platform,
                primary_site=site,
                raw_status=raw_status,
            )
            summaries[draft_id] = summary
            updates.append((json_dumps(summary), draft_id))
        if updates:
            try:
                with self._write_lock:
                    with self._connect() as write_conn:
                        write_conn.execute("BEGIN IMMEDIATE")
                        write_conn.executemany(
                            "UPDATE platform_drafts SET list_summary_json = ? WHERE draft_id = ?",
                            updates,
                        )
                        write_conn.commit()
            except Exception:
                # 懒回填写库失败不影响本次只读响应。
                pass
        return summaries

    def list_draft_rows(self, scope: str = "active", limit: int = 2000) -> list[dict[str, Any]]:
        """草稿箱仅读取轻量列与写时投影 list_summary_json，绝不扫描 draft_json 大字段。"""
        resolved_limit = max(1, int(limit or 2000))
        with self._connect() as conn:
            jobs_by_draft = self._load_draft_publish_jobs_map(conn)
            rows = conn.execute("""
                SELECT d.draft_id, d.product_id, d.platform, d.site, d.status AS raw_status,
                       d.created_at, d.updated_at, d.list_summary_json,
                       coalesce(nullif(p.title, ''), json_extract(p.product_json, '$.name'), '') AS product_title,
                       p.source_platform, p.source_url, p.in_library AS product_in_library,
                       (SELECT coalesce(nullif(m.local_path, ''), nullif(m.preview_url, ''), m.url)
                        FROM media_assets m WHERE m.product_id = d.product_id
                        ORDER BY m.is_main DESC, m.sort_order, m.id LIMIT 1) AS main_image
                FROM platform_drafts d JOIN products p ON p.product_id = d.product_id
                ORDER BY d.created_at DESC, d.rowid DESC
            """).fetchall()

            draft_counts_by_product: dict[str, int] = {}
            parsed_summaries: dict[str, dict[str, Any]] = {}
            missing_rows: list[tuple[str, str, str, str]] = []
            for row in rows:
                pid = str(row["product_id"] or "")
                if pid:
                    draft_counts_by_product[pid] = draft_counts_by_product.get(pid, 0) + 1
                draft_id = str(row["draft_id"] or "")
                raw_summary = str(row["list_summary_json"] or "").strip()
                parsed = json_loads(raw_summary, None) if raw_summary else None
                if isinstance(parsed, dict) and parsed.get("v") == _DRAFT_LIST_SUMMARY_VERSION:
                    parsed_summaries[draft_id] = parsed
                else:
                    missing_rows.append((
                        draft_id,
                        str(row["platform"] or ""),
                        str(row["site"] or ""),
                        str(row["raw_status"] or ""),
                    ))
            if missing_rows:
                parsed_summaries.update(self._backfill_missing_draft_summaries(conn, missing_rows))

            processed_assets_by_product: dict[str, set[str]] = {}
            if rows:
                origin_placeholders = ",".join("?" for _ in _PROCESSED_IMAGE_ORIGINS)
                for mrow in conn.execute(
                    f"SELECT product_id, asset_id FROM media_assets WHERE origin IN ({origin_placeholders})",
                    _PROCESSED_IMAGE_ORIGINS,
                ).fetchall():
                    processed_assets_by_product.setdefault(str(mrow["product_id"] or ""), set()).add(
                        str(mrow["asset_id"] or "")
                    )

        items: list[dict[str, Any]] = []
        for row in rows:
            draft_id = str(row["draft_id"] or "")
            product_id = str(row["product_id"] or "")
            raw_status = str(row["raw_status"] or "")
            summary = parsed_summaries.get(draft_id) or build_draft_list_summary(
                {},
                primary_platform=str(row["platform"] or ""),
                primary_site=str(row["site"] or ""),
                raw_status=raw_status,
            )
            raw_publish_status = str(summary.get("publish_status") or "")
            raw_targets = summary.get("targets") if isinstance(summary.get("targets"), list) else []
            targets = [dict(t) for t in raw_targets if isinstance(t, dict)]
            if not targets:
                site_spec = marketplace_site(str(row["platform"] or ""), str(row["site"] or ""))
                targets = [{
                    "platform": str(row["platform"] or "").strip().lower(),
                    "site": site_spec["code"],
                    "language": site_spec["language"],
                    "status": raw_status,
                    "publish_status": raw_publish_status,
                    "category_id": "",
                    "description_category_id": "",
                    "category_path": "",
                    "category_block": {},
                    "attribute_count": 0,
                    "review_attribute_count": 0,
                    "precheck_has": False,
                    "precheck_ok": False,
                    "precheck_error_count": 0,
                    "precheck_error_codes": [],
                    "precheck_error_messages": [],
                }]
            publish_state, display_status, effective_publish_status = _resolve_draft_publish_state(
                draft_status=raw_status,
                draft_publish_status=raw_publish_status,
                primary_platform=row["platform"],
                targets=targets,
                job_entries=jobs_by_draft.get(draft_id, []),
            )
            if not _draft_matches_scope(publish_state, scope):
                continue

            image_asset_ids = summary.get("image_asset_ids") if isinstance(summary.get("image_asset_ids"), list) else []
            product_processed = processed_assets_by_product.get(product_id, set())
            processed_image_count = sum(1 for asset_id in image_asset_ids if asset_id in product_processed)

            progress_targets = [
                {
                    "platform": str(target.get("platform") or ""),
                    "site": str(target.get("site") or ""),
                    "category_id": str(target.get("category_id") or "").strip(),
                    "description_category_id": str(target.get("description_category_id") or "").strip(),
                    "category_path": str(target.get("category_path") or "").strip(),
                    "category_block": target.get("category_block") if isinstance(target.get("category_block"), dict) else {},
                    "attribute_count": int(target.get("attribute_count") or 0),
                    "review_attribute_count": int(target.get("review_attribute_count") or 0),
                    "precheck_has": bool(target.get("precheck_has")),
                    "precheck_ok": bool(target.get("precheck_ok")),
                    "precheck_error_count": int(target.get("precheck_error_count") or 0),
                    "precheck_error_codes": list(target.get("precheck_error_codes") or []),
                    "precheck_error_messages": list(target.get("precheck_error_messages") or []),
                    "status": str(target.get("status") or "").strip().lower(),
                    "publish_status": str(target.get("publish_status") or "").strip().lower(),
                }
                for target in targets
            ]
            projected_targets = [
                {
                    "platform": target["platform"],
                    "site": target["site"],
                    "language": target["language"],
                    **(
                        {"sites_to_sell": target["sites_to_sell"]}
                        if "sites_to_sell" in target
                        else {}
                    ),
                }
                for target in targets
            ]
            primary_target = targets[0]
            title_val = str(summary.get("title") or "")
            item: dict[str, Any] = {
                "draft_id": draft_id,
                "product_id": product_id,
                "platform": row["platform"],
                "site": row["site"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "product_title": row["product_title"],
                "source_platform": row["source_platform"],
                "source_url": row["source_url"],
                "main_image": row["main_image"],
                "title": title_val,
                "status": display_status,
                "publish_state": publish_state,
                "publish_status": effective_publish_status,
                "language": projected_targets[0]["language"],
                "category_id": str(primary_target.get("category_id") or "").strip(),
                "category_path": str(primary_target.get("category_path") or "").strip(),
                "target_sites": projected_targets,
                "platforms": _draft_platforms({"target_sites": projected_targets}, row["platform"]),
                "source_product_id": str(summary.get("source_product_id") or "").strip() or product_id,
                "product_draft_count": draft_counts_by_product.get(product_id, 0),
                "product_in_library": bool(row["product_in_library"]),
                "_progress_facts": {
                    "title": title_val.strip(),
                    "has_description": bool(summary.get("has_description")),
                    "copy_generated_at": str(summary.get("copy_generated_at") or ""),
                    "copy_source": str(summary.get("copy_source") or ""),
                    "image_count": int(summary.get("image_count") or 0),
                    "processed_image_count": processed_image_count,
                    "image_preparation_mode": str(summary.get("image_preparation_mode") or ""),
                    "images_manually_modified_at": str(summary.get("images_manually_modified_at") or ""),
                    "selected_sku_pricing": list(summary.get("selected_sku_pricing") or []),
                    "targets": progress_targets,
                },
            }
            items.append(item)
            if len(items) >= resolved_limit:
                break
        return items

    def draft_updated_at(self, draft_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT updated_at FROM platform_drafts WHERE draft_id = ?", (draft_id,)).fetchone()
            return row["updated_at"] if row else None

    def iter_draft_records(
        self,
        scope: str = "active",
        *,
        batch_size: int = 200,
    ) -> Iterator[dict[str, Any]]:
        """按稳定顺序分批读取全部草稿，避免查询结果被展示上限截断。"""

        scope = str(scope or "active").strip().lower()
        resolved_batch_size = max(1, int(batch_size or 200))
        with self._connect() as conn:
            jobs_by_draft = self._load_draft_publish_jobs_map(conn)
            draft_counts_by_product = {
                str(crow["product_id"] or ""): int(crow["cnt"] or 0)
                for crow in conn.execute(
                    "SELECT product_id, COUNT(*) AS cnt FROM platform_drafts GROUP BY product_id"
                ).fetchall()
                if crow["product_id"]
            }
            cursor = conn.execute(
                """
                SELECT d.*, p.title AS product_title, p.source_platform, p.source_url, p.product_json,
                       p.in_library AS product_in_library,
                       (
                         SELECT coalesce(nullif(m.local_path, ''), nullif(m.preview_url, ''), m.url) FROM media_assets m
                         WHERE m.product_id = d.product_id
                         ORDER BY m.is_main DESC, m.sort_order ASC, m.id ASC
                         LIMIT 1
                       ) AS main_image
                FROM platform_drafts d
                JOIN products p ON p.product_id = d.product_id
                ORDER BY d.created_at DESC, d.rowid DESC
                """,
            )
            while rows := cursor.fetchmany(resolved_batch_size):
                for row in rows:
                    item = self._draft_record_from_row(
                        row,
                        job_entries=jobs_by_draft.get(row["draft_id"], []),
                        product_draft_count=draft_counts_by_product.get(str(row["product_id"] or ""), 0),
                    )
                    if not _draft_matches_scope(str(item.get("publish_state") or "unpublished"), scope):
                        continue
                    yield item

    def list_draft_records(
        self,
        scope: str = "active",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """返回供界面索引使用的有界草稿列表。"""

        resolved_limit = max(1, int(limit or 500))
        records: list[dict[str, Any]] = []
        for item in self.iter_draft_records(scope=scope):
            records.append(item)
            if len(records) >= resolved_limit:
                break
        return records

    @classmethod
    def _draft_record_from_row(
        cls,
        row: sqlite3.Row,
        *,
        job_entries: list[tuple[str, str]] | None = None,
        product_draft_count: int | None = None,
    ) -> dict[str, Any]:
        product = json_loads(row["product_json"], {})
        draft = cls._draft_from_row(row)
        selected_site = marketplace_site(row["platform"], row["site"])
        target_sites = (
            draft.get("target_sites")
            if isinstance(draft.get("target_sites"), list)
            else [
                {
                    "platform": row["platform"],
                    "site": row["site"],
                    "language": str(selected_site.get("language") or ""),
                    "listing_currency": "",
                }
            ]
        )
        raw_status = str(
            draft.get("status")
            or draft.get("publish_status")
            or row["status"]
            or "claimed"
        )
        raw_publish_status = str(draft.get("publish_status") or "")
        publish_state, display_status, effective_publish_status = _resolve_draft_publish_state(
            draft_status=raw_status,
            draft_publish_status=raw_publish_status,
            primary_platform=row["platform"],
            targets=target_sites,
            job_entries=job_entries or [],
        )
        source_pool = (
            _dict(_dict(product).get("source")).get("image_pool")
            if isinstance(_dict(_dict(product).get("source")).get("image_pool"), list)
            else []
        )
        processed_asset_ids = {
            str(entry.get("id") or "").strip()
            for entry in source_pool
            if isinstance(entry, dict)
            and str(entry.get("origin") or "")
            in {"ai_translated", "ai_generated", "local_upload", "chatgpt_import"}
        }
        processed_image_count = sum(
            1
            for ref in (draft.get("images") if isinstance(draft.get("images"), list) else [])
            if (
                str(ref.get("asset_id") or "").strip()
                if isinstance(ref, dict)
                else str(ref or "").strip()
            )
            in processed_asset_ids
        )
        return {
            "draft_id": row["draft_id"],
            "product_id": row["product_id"],
            "source_product_id": draft.get("source_product_id") or row["product_id"],
            "platform": row["platform"],
            "platforms": _draft_platforms(
                {**draft, "target_sites": target_sites}, row["platform"]
            ),
            "target_sites": target_sites,
            "site": row["site"],
            "language": str(draft.get("language") or ""),
            "status": display_status,
            "publish_state": publish_state,
            "title": draft.get("title") or "",
            "product_title": row["product_title"] or _dict(product).get("name") or "",
            "main_image": row["main_image"] or "",
            "source_platform": row["source_platform"] or "",
            "source_url": row["source_url"] or "",
            "category_id": draft.get("category_id") or "",
            "category_path": draft.get("category_path") or "",
            "publish_status": effective_publish_status,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "product_in_library": bool(
                row["product_in_library"]
                if "product_in_library" in row.keys()
                else _dict(product).get("in_library", True) is not False
            ),
            **(
                {"product_draft_count": int(product_draft_count)}
                if product_draft_count is not None
                else {}
            ),
            "product_file_path": f"sqlite://products/{row['product_id']}",
            "_processed_image_count": processed_image_count,
            "raw": draft,
        }

    def delete_product_model(self, product_id: str) -> bool:
        product_id = str(product_id or "").strip()
        if not product_id:
            return False
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM products WHERE product_id = ?", (product_id,)
            )
            conn.commit()
            return cursor.rowcount > 0

    def remove_products_from_library(self, product_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """在单个写事务内批量移出采集箱商品：无关联草稿物理删除，有关联草稿仅置 in_library=false。"""
        ordered_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in product_ids:
            cleaned = str(raw_id or "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                ordered_ids.append(cleaned)
        if not ordered_ids:
            return {}
        outcomes: dict[str, dict[str, Any]] = {}
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                product_rows = conn.execute(
                    """
                    SELECT product_id, json_type(product_json, '$.in_library') AS in_library_type
                    FROM products
                    WHERE product_id IN (SELECT value FROM json_each(?))
                    """,
                    (json_dumps(ordered_ids),),
                ).fetchall()
                existing = {
                    str(row["product_id"] or ""): str(row["in_library_type"] or "")
                    for row in product_rows
                }
                active_ids: list[str] = []
                for product_id in ordered_ids:
                    if product_id not in existing:
                        outcomes[product_id] = {"removed": False, "mode": "missing", "draft_count": 0}
                    elif existing[product_id] == "false":
                        outcomes[product_id] = {"removed": False, "mode": "already_removed", "draft_count": 0}
                    else:
                        active_ids.append(product_id)
                if active_ids:
                    count_rows = conn.execute(
                        """
                        SELECT product_id, COUNT(*) AS draft_count
                        FROM platform_drafts
                        WHERE product_id IN (SELECT value FROM json_each(?))
                        GROUP BY product_id
                        """,
                        (json_dumps(active_ids),),
                    ).fetchall()
                    draft_counts = {
                        str(row["product_id"] or ""): int(row["draft_count"] or 0)
                        for row in count_rows
                    }
                    to_delete: list[str] = []
                    to_detach: list[str] = []
                    for product_id in active_ids:
                        count = draft_counts.get(product_id, 0)
                        if count > 0:
                            to_detach.append(product_id)
                            outcomes[product_id] = {"removed": True, "mode": "detached", "draft_count": count}
                        else:
                            to_delete.append(product_id)
                            outcomes[product_id] = {"removed": True, "mode": "deleted", "draft_count": 0}
                    if to_detach:
                        now = utc_now()
                        conn.execute(
                            """
                            UPDATE products
                            SET product_json = CASE
                                    WHEN json_valid(product_json) AND json_type(product_json) = 'object'
                                    THEN json_set(product_json, '$.in_library', json('false'))
                                    ELSE json_object('in_library', json('false'))
                                END,
                                in_library = 0,
                                updated_at = ?
                            WHERE product_id IN (SELECT value FROM json_each(?))
                            """,
                            (now, json_dumps(to_detach)),
                        )
                    if to_delete:
                        conn.execute(
                            """
                            DELETE FROM products
                            WHERE product_id IN (SELECT value FROM json_each(?))
                            """,
                            (json_dumps(to_delete),),
                        )
                conn.commit()
        return outcomes

    def remove_product_from_library(self, product_id: str) -> dict[str, Any]:
        """从采集箱移除商品：无关联草稿时物理删除，有关联草稿时仅移出采集箱以保护草稿与素材。"""
        product_id = str(product_id or "").strip()
        if not product_id:
            return {"removed": False, "mode": "missing", "draft_count": 0}
        return self.remove_products_from_library([product_id]).get(
            product_id, {"removed": False, "mode": "missing", "draft_count": 0}
        )

    # -- store_auth ----------------------------------------------------------

    def get_store_auth(self, platform: str) -> dict[str, Any]:
        platform = str(platform or "").strip().lower()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM store_auth WHERE platform = ?", (platform,)
            ).fetchone()
        if not row:
            return {
                "platform": platform,
                "credentials": {},
                "auth_status": "",
                "auth_detail": {},
                "checked_at": "",
            }
        return {
            "platform": platform,
            "credentials": _dict(json_loads(row["credentials_json"], {})),
            "auth_status": str(row["auth_status"] or ""),
            "auth_detail": _dict(json_loads(row["auth_detail_json"], {})),
            "checked_at": str(row["checked_at"] or ""),
        }

    def list_store_auth(self) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM store_auth").fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            platform = str(row["platform"] or "")
            result[platform] = {
                "platform": platform,
                "credentials": _dict(json_loads(row["credentials_json"], {})),
                "auth_status": str(row["auth_status"] or ""),
                "auth_detail": _dict(json_loads(row["auth_detail_json"], {})),
                "checked_at": str(row["checked_at"] or ""),
            }
        return result

    def replace_store_auth_snapshot(
        self,
        snapshot: dict[str, dict[str, Any]],
    ) -> None:
        """Restore the complete auth table after a paired file write fails."""
        rows = snapshot if isinstance(snapshot, dict) else {}
        now = utc_now()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM store_auth")
                conn.executemany(
                    """
                    INSERT INTO store_auth (
                        platform, credentials_json, auth_status,
                        auth_detail_json, checked_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            str(platform),
                            json_dumps(_dict(value).get("credentials")),
                            str(_dict(value).get("auth_status") or ""),
                            json_dumps(_dict(value).get("auth_detail")),
                            str(_dict(value).get("checked_at") or ""),
                            now,
                        )
                        for platform, value in sorted(rows.items())
                        if str(platform).strip()
                    ],
                )
                conn.commit()

    def update_store_auth(
        self,
        platform: str,
        credentials: dict[str, Any] | None = None,
        replace_credentials: bool = False,
        auth_status: str | None = None,
        auth_detail: dict[str, Any] | None = None,
        checked_at: str | None = None,
    ) -> None:
        """Persist credentials / auth state for one platform.

        ``credentials`` merge semantics: empty incoming values never clobber a
        stored secret (mirrors the old preserve_empty_sensitive file merge)
        unless ``replace_credentials`` is set, in which case the stored dict is
        replaced by the non-empty incoming fields (used after a successful
        OAuth code exchange to drop the one-shot code_verifier).
        """
        platform = str(platform or "").strip().lower()
        if not platform:
            return
        with self._write_lock:
            existing = self.get_store_auth(platform)
            stored_credentials = dict(existing["credentials"])
            if credentials is not None:
                incoming = {
                    str(key): value
                    for key, value in _dict(credentials).items()
                    if str(value if value is not None else "").strip()
                }
                if replace_credentials:
                    stored_credentials = incoming
                else:
                    stored_credentials.update(incoming)
            stored_detail = dict(existing["auth_detail"])
            if auth_detail is not None:
                for key, value in _dict(auth_detail).items():
                    stored_detail[str(key)] = "" if value is None else value
            status = (
                existing["auth_status"] if auth_status is None else str(auth_status)
            )
            checked = existing["checked_at"] if checked_at is None else str(checked_at)
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO store_auth (platform, credentials_json, auth_status, auth_detail_json, checked_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(platform) DO UPDATE SET
                        credentials_json=excluded.credentials_json,
                        auth_status=excluded.auth_status,
                        auth_detail_json=excluded.auth_detail_json,
                        checked_at=excluded.checked_at,
                        updated_at=excluded.updated_at
                    """,
                    (
                        platform,
                        json_dumps(stored_credentials),
                        status,
                        json_dumps(stored_detail),
                        checked,
                        utc_now(),
                    ),
                )
                conn.commit()

    def delete_store_auth(self, platform: str) -> bool:
        """Delete one platform's credentials and dynamic authorization state."""

        platform = str(platform or "").strip().lower()
        if not platform:
            return False
        with self._write_lock:
            with self._connect() as conn:
                cursor = conn.execute(
                    "DELETE FROM store_auth WHERE platform = ?",
                    (platform,),
                )
                conn.commit()
        return cursor.rowcount > 0

    # -- runtime_secrets ----------------------------------------------------

    def runtime_secret(self, namespace: str, key: str, default=None):
        """读取一个具名凭据记录，不把不同集成的配置混成一次覆盖写。"""
        with self._connect() as conn:
            row = conn.execute("SELECT secret_json FROM runtime_secrets WHERE namespace=? AND secret_path=?",
                               (namespace, key)).fetchone()
        return json_loads(row[0], default) if row else default

    def set_runtime_secret(self, namespace: str, key: str, value, *, only_if_missing=False):
        """单记录原子写入；首次生成回调令牌时由数据库防止并发替换。"""
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if value is None:
                conn.execute("DELETE FROM runtime_secrets WHERE namespace=? AND secret_path=?", (namespace, key))
                result = None
            else:
                conflict = "DO NOTHING" if only_if_missing else "DO UPDATE SET secret_json=excluded.secret_json, updated_at=excluded.updated_at"
                conn.execute("INSERT INTO runtime_secrets(namespace,secret_path,secret_json,updated_at) VALUES (?,?,?,?) "
                             "ON CONFLICT(namespace,secret_path) " + conflict,
                             (namespace, key, json_dumps(value), utc_now()))
                result = json_loads(conn.execute("SELECT secret_json FROM runtime_secrets WHERE namespace=? AND secret_path=?",
                                                (namespace, key)).fetchone()[0], None)
            conn.commit()
            return result

    def load_runtime_secrets(self, namespace: str) -> dict[str, Any]:
        namespace = str(namespace or "").strip()
        if not namespace:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT secret_path, secret_json
                FROM runtime_secrets
                WHERE namespace = ?
                ORDER BY secret_path
                """,
                (namespace,),
            ).fetchall()
        return {
            str(row["secret_path"]): json_loads(row["secret_json"], "") for row in rows
        }

    def replace_runtime_secrets(
        self,
        namespace: str,
        secrets: dict[str, Any],
    ) -> None:
        """Atomically replace one namespace's path-addressed runtime secrets."""
        namespace = str(namespace or "").strip()
        if not namespace:
            return
        values = {
            str(path): value
            for path, value in _dict(secrets).items()
            if str(path).strip() and value not in (None, "")
        }
        now = utc_now()
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    "DELETE FROM runtime_secrets WHERE namespace = ?",
                    (namespace,),
                )
                conn.executemany(
                    """
                    INSERT INTO runtime_secrets (
                        namespace, secret_path, secret_json, updated_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    [
                        (namespace, path, json_dumps(value), now)
                        for path, value in sorted(values.items())
                    ],
                )
                conn.commit()

    # -- publish_logs ----------------------------------------------------------

    @staticmethod
    def _insert_publish_log_row(
        conn: sqlite3.Connection,
        entry: dict[str, Any],
    ) -> int:
        entry = _dict(entry)
        ts = (
            str(
                entry.get("time")
                or entry.get("finished_at")
                or entry.get("checked_at")
                or ""
            )
            or utc_now()
        )
        artifacts_path = str(
            entry.get("response_body_path") or entry.get("request_payload_path") or ""
        )
        message = str(
            entry.get("error_message")
            or entry.get("error")
            or entry.get("message")
            or ""
        )
        cursor = conn.execute(
            """
            INSERT INTO publish_logs (
                ts, platform, product_id, draft_id, status,
                stage, message, artifacts_path, detail_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                str(entry.get("platform") or ""),
                str(entry.get("product_id") or ""),
                str(entry.get("draft_id") or ""),
                str(entry.get("status") or ""),
                str(entry.get("stage") or entry.get("test_type") or ""),
                message,
                artifacts_path,
                json_dumps(entry),
            ),
        )
        return int(cursor.lastrowid or 0)

    def insert_publish_log(self, entry: dict[str, Any]) -> int:
        with self._write_lock:
            with self._connect() as conn:
                log_id = self._insert_publish_log_row(conn, entry)
                conn.commit()
        return log_id

    def insert_publish_log_once(
        self,
        entry: dict[str, Any],
    ) -> int:
        """Atomically insert one terminal event per job and platform.

        Older v5 databases keep ``job_id`` inside ``detail_json``. A
        ``BEGIN IMMEDIATE`` read-and-insert transaction provides the same
        cross-thread/process exclusion without destructively rebuilding the
        table merely to add an index.
        """
        entry = _dict(entry)
        job_id = str(entry.get("job_id") or "").strip()
        platform = str(entry.get("platform") or "").strip()
        if not job_id:
            return self.insert_publish_log(entry)
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    """
                    SELECT detail_json FROM publish_logs
                    WHERE platform = ?
                    ORDER BY id DESC
                    """,
                    (platform,),
                ).fetchall()
                if any(
                    str(_dict(json_loads(row["detail_json"], {})).get("job_id") or "")
                    == job_id
                    for row in rows
                ):
                    conn.rollback()
                    return 0
                log_id = self._insert_publish_log_row(conn, entry)
                conn.commit()
                return log_id

    def list_publish_logs(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM publish_logs ORDER BY id DESC LIMIT ?",
                (max(1, int(limit or 200)),),
            ).fetchall()
        entries: list[dict[str, Any]] = []
        for row in rows:
            entry = json_loads(row["detail_json"], {})
            if not isinstance(entry, dict):
                entry = {}
            entry.setdefault("platform", row["platform"])
            entry.setdefault("product_id", row["product_id"])
            entry.setdefault("draft_id", row["draft_id"])
            entry.setdefault("status", row["status"])
            entry.setdefault("time", row["ts"])
            entry["log_id"] = row["id"]
            entries.append(entry)
        return entries

    def publish_log_exists(self, job_id: str, platform: str) -> bool:
        job_id = str(job_id or "")
        platform = str(platform or "")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT detail_json FROM publish_logs WHERE platform = ? ORDER BY id DESC",
                (platform,),
            ).fetchall()
        for row in rows:
            entry = json_loads(row["detail_json"], {})
            if isinstance(entry, dict) and str(entry.get("job_id") or "") == job_id:
                return True
        return False

    # -- upc_pool ---------------------------------------------------------------

    def import_upcs(self, values: list[Any]) -> int:
        """INSERT OR IGNORE new UPC codes as free; returns how many were added."""
        added = 0
        with self._connect() as conn:
            for raw in values or []:
                value = str(raw or "").strip()
                if not value:
                    continue
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO upc_pool (upc, status, product_id, assigned_at) VALUES (?, 'free', '', '')",
                    (value,),
                )
                added += cursor.rowcount if cursor.rowcount > 0 else 0
            conn.commit()
        return added

    def assign_upc(self, product_id: str = "") -> str:
        """Atomically claim one free UPC (claim first, then use — the claim is
        persisted before the caller writes it into any draft)."""
        # Table never seeded yet? attempt the one-time import from file first
        # (no-op when the table already has rows or the file is absent).
        self._maybe_seed_upc_pool()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT upc FROM upc_pool WHERE status = 'free' ORDER BY upc LIMIT 1"
            ).fetchone()
            if not row:
                conn.execute("ROLLBACK")
                return ""
            upc = str(row["upc"])
            cursor = conn.execute(
                "UPDATE upc_pool SET status = 'used', product_id = ?, assigned_at = ? WHERE upc = ? AND status = 'free'",
                (str(product_id or ""), utc_now(), upc),
            )
            if cursor.rowcount != 1:
                conn.execute("ROLLBACK")
                return ""
            conn.commit()
            return upc

    def assign_upcs_to_product_model(
        self, product: dict[str, Any], sku_ids: tuple[str, ...] = (),
    ) -> tuple[list[dict[str, str]], str]:
        """在同一事务中给缺条码的启用 SKU 各领取一个 UPC；不足时不部分扣池。"""
        self._maybe_seed_upc_pool()
        _validate_product_write_shape(product)
        product = normalize_product_model(product)
        product_id = product_identity(product)
        product["product_id"] = product_id
        requested = set(sku_ids)
        facts = {row["id"]: row for row in product.get("sku_items", [])}
        if len(requested) != len(sku_ids) or any(key not in facts or not facts[key].get("active", True) for key in requested):
            raise ValueError("只能给当前商品的启用 SKU 分配 UPC，SKU ID 不得重复。")
        candidates = [row for row in facts.values() if row.get("active", True)
                      and (not requested or row["id"] in requested) and not str(row.get("barcode") or "").strip()]
        if not candidates:
            return [], product_id
        with self._write_lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            available = conn.execute(
                "SELECT upc FROM upc_pool WHERE status = 'free' ORDER BY upc LIMIT ?", (len(candidates),)
            ).fetchall()
            if len(available) != len(candidates):
                conn.rollback()
                raise ValueError("UPC 池数量不足，请先导入足够的 UPC。")
            assignments = []
            for fact, available_row in zip(candidates, available, strict=True):
                upc = str(available_row["upc"])
                fact["barcode"] = upc
                assignments.append({"sku_id": fact["id"], "upc": upc})
                conn.execute(
                    "UPDATE upc_pool SET status = 'used', product_id = ?, assigned_at = ? WHERE upc = ? AND status = 'free'",
                    (product_id, utc_now(), upc),
                )
            self._upsert_product_model_in_connection(conn, product)
            conn.commit()
            return assignments, product_id

    def upc_pool_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            total = int(
                conn.execute("SELECT COUNT(*) FROM upc_pool").fetchone()[0] or 0
            )
            free = int(
                conn.execute(
                    "SELECT COUNT(*) FROM upc_pool WHERE status = 'free'"
                ).fetchone()[0]
                or 0
            )
        return {"total": total, "free": free, "used": total - free}

    # -- publish_jobs ------------------------------------------------------------

    @staticmethod
    def _publish_job_record(state: dict[str, Any]) -> dict[str, Any]:
        state = _dict(state)
        job_id = str(state.get("job_id") or "").strip()
        if not job_id:
            raise ValueError("发布任务缺少 job_id。")
        idempotency_key = str(state.get("idempotency_key") or "").strip()
        if not idempotency_key:
            raise ValueError("发布任务缺少 idempotency_key。")
        product = _dict(state.get("product"))
        platforms = _dict(state.get("platforms"))
        draft_id = str(product.get("current_draft_id") or product.get("draft_id") or "")
        drafts = _dict(product.get("drafts"))
        draft_id = str(state.get("draft_id") or draft_id)
        if not draft_id:
            for item in platforms.values():
                if isinstance(item, dict) and item.get("draft_id"):
                    draft_id = str(item["draft_id"])
                    break
        if not draft_id:
            for platform in sorted(platforms):
                draft = _dict(drafts.get(platform))
                if draft.get("draft_id"):
                    draft_id = str(draft["draft_id"])
                    break
        platform_items = [item for item in platforms.values() if isinstance(item, dict)]
        stage = ""
        error = ""
        attempts = 0
        for item in platform_items:
            stage = str(item.get("stage") or stage)
            if not error:
                error = str(item.get("error") or "")
            attempts = max(attempts, int(item.get("attempts") or 0))

        platform_text = ",".join(sorted(str(key) for key in platforms))
        return {
            "job_id": job_id,
            "idempotency_key": idempotency_key,
            "product_id": str(product.get("product_id") or ""),
            "draft_id": draft_id,
            "platform": platform_text,
            "status": str(state.get("status") or ""),
            "stage": stage,
            "attempts": attempts,
            "error": error,
            "payload_json": json_dumps(state),
            "created_at": str(state.get("created_at") or "") or utc_now(),
            "updated_at": str(state.get("updated_at") or "") or utc_now(),
            "platform_summary_json": _publish_job_platform_summary_json(
                state,
                fallback_draft_id=draft_id,
                fallback_platform=platform_text,
            ),
        }

    def create_publish_job(
        self,
        state: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """原子占用幂等键，并保证同一 draft/platform 只有一个活动发布。"""
        record = self._publish_job_record(state)
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    existing = conn.execute(
                        """
                        SELECT payload_json
                        FROM publish_jobs
                        WHERE idempotency_key = ?
                        """,
                        (record["idempotency_key"],),
                    ).fetchone()
                    if existing:
                        conn.commit()
                        persisted = json_loads(existing["payload_json"], {})
                        if not isinstance(persisted, dict):
                            raise RuntimeError("发布任务持久化数据不是 JSON object。")
                        return persisted, False
                    # Mercado 等远端创建接口没有可靠幂等键。即使两次人工确认
                    # 使用不同服务端 key，同一草稿/平台也不能并发外发；completed
                    # 但 terminal callback 尚未落库的窄窗口同样视为活动状态。
                    for platform in (
                        item.strip().lower()
                        for item in str(record["platform"] or "").split(",")
                        if item.strip()
                    ):
                        active_rows = conn.execute(
                            """
                            SELECT status, payload_json
                            FROM publish_jobs
                            WHERE draft_id = ?
                              AND status IN (
                                'pending', 'queued', 'running', 'retrying',
                                'completed', 'outcome_unknown', 'pending_confirmation', 'needs_attention', 'interrupted'
                              )
                              AND instr(
                                ',' || lower(platform) || ',',
                                ',' || ? || ','
                              ) > 0
                            ORDER BY created_at ASC, job_id ASC
                            """,
                            (record["draft_id"], platform),
                        ).fetchall()
                        for active_row in active_rows:
                            persisted = json_loads(active_row["payload_json"], {})
                            if not isinstance(persisted, dict):
                                raise RuntimeError(
                                    "发布任务持久化数据不是 JSON object。"
                                )
                            if str(
                                active_row["status"] or ""
                            ).lower() == "completed" and persisted.get(
                                "terminal_results_persisted"
                            ):
                                continue
                            conn.commit()
                            return persisted, False
                    conn.execute(
                        """
                        INSERT INTO publish_jobs (
                            job_id, idempotency_key, product_id, draft_id,
                            platform, status, stage, attempts, error,
                            payload_json, created_at, updated_at, platform_summary_json
                        ) VALUES (
                            :job_id, :idempotency_key, :product_id, :draft_id,
                            :platform, :status, :stage, :attempts, :error,
                            :payload_json, :created_at, :updated_at, :platform_summary_json
                        )
                        """,
                        record,
                    )
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
        return dict(state), True

    def save_publish_job(self, state: dict[str, Any]) -> None:
        """更新已有发布任务，且禁止改变其幂等绑定。"""
        record = self._publish_job_record(state)
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cursor = conn.execute(
                        """
                        UPDATE publish_jobs
                        SET product_id = :product_id,
                            draft_id = :draft_id,
                            platform = :platform,
                            status = :status,
                            stage = :stage,
                            attempts = :attempts,
                            error = :error,
                            payload_json = :payload_json,
                            updated_at = :updated_at,
                            platform_summary_json = :platform_summary_json
                        WHERE job_id = :job_id
                          AND idempotency_key = :idempotency_key
                        """,
                        record,
                    )
                    if cursor.rowcount != 1:
                        exists = conn.execute(
                            "SELECT 1 FROM publish_jobs WHERE job_id = ?",
                            (record["job_id"],),
                        ).fetchone()
                        if exists:
                            raise ValueError("发布任务的 idempotency_key 不可变更。")
                        raise FileNotFoundError(f"发布任务不存在：{record['job_id']}")
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise

    def load_publish_job(self, job_id: str) -> dict[str, Any]:
        job_id = str(job_id or "").strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM publish_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        if not row:
            return {}
        state = json_loads(row["payload_json"], {})
        return state if isinstance(state, dict) else {}

    def load_publish_job_by_idempotency_key(
        self,
        idempotency_key: str,
    ) -> dict[str, Any]:
        trusted_key = str(idempotency_key or "").strip()
        if not trusted_key:
            return {}
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM publish_jobs WHERE idempotency_key = ?",
                (trusted_key,),
            ).fetchone()
        if not row:
            return {}
        state = json_loads(row["payload_json"], {})
        return state if isinstance(state, dict) else {}

    def list_pending_publish_jobs(self) -> list[dict[str, Any]]:
        """读取需标记中断的任务及待补偿本地回填的任务。

        ``completed`` rows remain candidates until their terminal callback has
        durably persisted product/log side effects. This closes the crash
        window between committing the completed job state and running that
        callback.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT status, payload_json
                FROM publish_jobs
                WHERE status IN (
                    'pending', 'queued', 'running', 'retrying', 'completed',
                    'outcome_unknown', 'pending_confirmation', 'interrupted', 'needs_attention'
                )
                ORDER BY created_at ASC
                """,
            ).fetchall()
        states: list[dict[str, Any]] = []
        for row in rows:
            state = json_loads(row["payload_json"], {})
            if isinstance(state, dict):
                state.setdefault("status", str(row["status"] or ""))
                if str(row["status"] or "").lower() in {
                    "completed",
                    "outcome_unknown",
                    "interrupted",
                    "needs_attention",
                } and state.get("terminal_results_persisted"):
                    continue
                states.append(state)
        return states

    def list_publish_jobs(
        self,
        *,
        limit: int = 50,
        cursor: str = "",
        platform: str = "",
        product_id: str = "",
    ) -> tuple[list[dict[str, Any]], str]:
        resolved_limit = max(1, min(int(limit or 50), 100))
        clauses: list[str] = []
        values: list[Any] = []
        platform = str(platform or "").strip().lower()
        product_id = str(product_id or "").strip()

        if platform:
            clauses.append("instr(',' || lower(platform) || ',', ',' || ? || ',') > 0")
            values.append(platform)
        if product_id:
            clauses.append("product_id = ?")
            values.append(product_id)

        cursor = str(cursor or "").strip()
        with self._connect() as conn:
            if cursor:
                cursor_row = conn.execute(
                    "SELECT created_at, job_id FROM publish_jobs WHERE job_id = ?",
                    (cursor,),
                ).fetchone()
                if not cursor_row:
                    return [], ""
                clauses.append("(created_at < ? OR (created_at = ? AND job_id < ?))")
                values.extend(
                    [
                        cursor_row["created_at"],
                        cursor_row["created_at"],
                        cursor_row["job_id"],
                    ]
                )

            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"""
                SELECT job_id, product_id, draft_id, status, payload_json,
                       created_at, updated_at
                FROM publish_jobs
                {where}
                ORDER BY created_at DESC, job_id DESC
                LIMIT ?
                """,
                (*values, resolved_limit + 1),
            ).fetchall()

        has_more = len(rows) > resolved_limit
        selected_rows = rows[:resolved_limit]
        states: list[dict[str, Any]] = []
        for row in selected_rows:
            state = json_loads(row["payload_json"], {})
            if not isinstance(state, dict):
                continue
            state.setdefault("job_id", str(row["job_id"] or ""))
            state.setdefault("product_id", str(row["product_id"] or ""))
            state.setdefault("draft_id", str(row["draft_id"] or ""))
            state.setdefault("status", str(row["status"] or ""))
            state.setdefault("created_at", str(row["created_at"] or ""))
            state.setdefault("updated_at", str(row["updated_at"] or ""))
            states.append(state)
        next_cursor = (
            str(selected_rows[-1]["job_id"] or "") if has_more and selected_rows else ""
        )
        return states, next_cursor

    # -- research_runs / research_candidates -----------------------------------

    def save_research_run(
        self,
        run_id: str,
        *,
        status: str,
        method: str,
        params: dict[str, Any],
        error: str = "",
        created_at: str = "",
        updated_at: str = "",
        items: list[dict[str, Any]] | None = None,
    ) -> None:
        """Upsert one research run; ``items`` (when given) replaces its candidates."""
        run_id = str(run_id or "").strip()
        if not run_id:
            return
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO research_runs (run_id, status, method, params_json, error, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status=excluded.status,
                    method=excluded.method,
                    params_json=excluded.params_json,
                    error=excluded.error,
                    updated_at=excluded.updated_at
                """,
                (
                    run_id,
                    str(status or ""),
                    str(method or ""),
                    json_dumps(params),
                    str(error or ""),
                    str(created_at or "") or now,
                    str(updated_at or "") or now,
                ),
            )
            if items is not None:
                conn.execute(
                    "DELETE FROM research_candidates WHERE run_id = ?", (run_id,)
                )
                for index, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    rank = _int_or_none(item.get("rank"))
                    conn.execute(
                        "INSERT INTO research_candidates (run_id, rank, data_json) VALUES (?, ?, ?)",
                        (
                            run_id,
                            rank if rank is not None else index + 1,
                            json_dumps(item),
                        ),
                    )
            conn.commit()

    def load_research_run(self, run_id: str) -> dict[str, Any]:
        run_id = str(run_id or "").strip()
        if not run_id:
            return {}
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM research_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not row:
                return {}
            item_rows = conn.execute(
                "SELECT data_json FROM research_candidates WHERE run_id = ? ORDER BY rank ASC, id ASC",
                (run_id,),
            ).fetchall()
        return {
            "run_id": run_id,
            "status": str(row["status"] or ""),
            "method": str(row["method"] or ""),
            "params": _dict(json_loads(row["params_json"], {})),
            "error": str(row["error"] or ""),
            "created_at": str(row["created_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
            "items": [
                item
                for item in (
                    json_loads(item_row["data_json"], {}) for item_row in item_rows
                )
                if isinstance(item, dict)
            ],
        }

    def list_research_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        """Newest-first run rows (without candidate payloads)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, status, method, error, created_at, updated_at FROM research_runs ORDER BY created_at DESC, run_id DESC LIMIT ?",
                (max(1, int(limit or 100)),),
            ).fetchall()
        return [
            {
                "run_id": str(row["run_id"] or ""),
                "status": str(row["status"] or ""),
                "method": str(row["method"] or ""),
                "error": str(row["error"] or ""),
                "created_at": str(row["created_at"] or ""),
                "updated_at": str(row["updated_at"] or ""),
            }
            for row in rows
        ]

    def mark_interrupted_research_runs_failed(self, error: str) -> int:
        """Flag every non-terminal run as failed (backend restart); keep candidates."""
        placeholders = ",".join("?" for _ in _TERMINAL_RESEARCH_STATUSES)
        with self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE research_runs SET status = 'failed', error = ?, updated_at = ? WHERE status NOT IN ({placeholders})",
                (str(error or ""), utc_now(), *_TERMINAL_RESEARCH_STATUSES),
            )
            conn.commit()
            return int(cursor.rowcount or 0)

    # -- draft_query_snapshots ---------------------------------

    def save_draft_query_snapshot(self, snapshot: dict[str, Any]) -> None:
        """持久化不可变轻量快照；不复制草稿业务数据。"""

        payload = _dict(snapshot)
        snapshot_id = str(payload.get("snapshot_id") or "").strip()
        ordered_ids = payload.get("draft_ids")
        query = payload.get("query")
        aggregates = {
            "total": payload.get("total"),
            "count_by_platform": payload.get("count_by_platform"),
            "count_by_status": payload.get("count_by_status"),
        }
        created_at = str(payload.get("created_at") or "") or utc_now()
        if (
            not snapshot_id
            or not isinstance(ordered_ids, list)
            or not isinstance(query, dict)
            or not isinstance(aggregates["total"], int)
            or not isinstance(aggregates["count_by_platform"], dict)
            or not isinstance(aggregates["count_by_status"], dict)
        ):
            raise ValueError("草稿查询快照缺少 ID、有序草稿 ID、查询条件或聚合统计。")
        normalized_ids = [
            str(item or "").strip() for item in ordered_ids if str(item or "").strip()
        ]
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute(
                        """
                        SELECT ordered_draft_ids_json, query_json,
                               aggregates_json, created_at
                        FROM draft_query_snapshots
                        WHERE snapshot_id = ?
                        """,
                        (snapshot_id,),
                    ).fetchone()
                    if row:
                        existing_ids = json_loads(
                            row["ordered_draft_ids_json"],
                            [],
                        )
                        existing_query = json_loads(row["query_json"], {})
                        existing_aggregates = json_loads(
                            row["aggregates_json"],
                            {},
                        )
                        if (
                            existing_ids != normalized_ids
                            or existing_query != query
                            or existing_aggregates != aggregates
                        ):
                            raise ValueError(
                                "草稿查询 snapshot_id 已绑定其他查询结果。"
                            )
                        conn.commit()
                        return
                    conn.execute(
                        """
                        INSERT INTO draft_query_snapshots (
                            snapshot_id, ordered_draft_ids_json,
                            query_json, aggregates_json, created_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            snapshot_id,
                            json_dumps(normalized_ids),
                            json_dumps(query),
                            json_dumps(aggregates),
                            created_at,
                        ),
                    )
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise

    def load_draft_query_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        snapshot_id = str(snapshot_id or "").strip()
        if not snapshot_id:
            return {}
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT ordered_draft_ids_json, query_json,
                       aggregates_json, created_at
                FROM draft_query_snapshots
                WHERE snapshot_id = ?
                """,
                (snapshot_id,),
            ).fetchone()
        if not row:
            return {}
        ordered_ids = json_loads(row["ordered_draft_ids_json"], [])
        query = json_loads(row["query_json"], {})
        aggregates = json_loads(row["aggregates_json"], {})
        aggregates = aggregates if isinstance(aggregates, dict) else {}
        return {
            "snapshot_id": snapshot_id,
            "draft_ids": (ordered_ids if isinstance(ordered_ids, list) else []),
            "query": query if isinstance(query, dict) else {},
            "total": int(aggregates.get("total") or 0),
            "count_by_platform": (
                aggregates.get("count_by_platform")
                if isinstance(aggregates.get("count_by_platform"), dict)
                else {}
            ),
            "count_by_status": (
                aggregates.get("count_by_status")
                if isinstance(aggregates.get("count_by_status"), dict)
                else {}
            ),
            "created_at": str(row["created_at"] or ""),
        }

    # -- pydantic_message_histories ---------------------------------------------

    @staticmethod
    def _pydantic_message_history_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "conversation_id": str(row["conversation_id"] or ""),
            "messages_json": bytes(row["messages_json"]),
            "history_version": int(row["history_version"] or 0),
            "created_at": str(row["created_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
        }

    _PYDANTIC_MESSAGE_HISTORY_SELECT = """
        SELECT conversation_id, messages_json, history_version,
               created_at, updated_at
        FROM pydantic_message_histories
        WHERE conversation_id = ?
        """

    def replace_pydantic_message_history(
        self,
        conversation_id: str,
        messages_json: bytes,
        *,
        now: str,
    ) -> dict[str, Any]:
        """原子替换规范 Pydantic 消息 JSON，并递增 history_version。"""

        normalized_id = str(conversation_id or "").strip()
        if not normalized_id:
            raise ValueError("Pydantic 消息历史缺少 conversation_id。")
        if not isinstance(messages_json, bytes):
            raise TypeError("Pydantic 消息历史必须以 bytes 保存。")
        timestamp = str(now or "").strip()
        if not timestamp:
            raise ValueError("Pydantic 消息历史缺少存储时间。")
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        """
                        INSERT INTO pydantic_message_histories (
                            conversation_id, messages_json, history_version,
                            created_at, updated_at
                        ) VALUES (?, ?, 1, ?, ?)
                        ON CONFLICT(conversation_id) DO UPDATE SET
                            messages_json = excluded.messages_json,
                            history_version =
                                pydantic_message_histories.history_version + 1,
                            updated_at = excluded.updated_at
                        """,
                        (
                            normalized_id,
                            sqlite3.Binary(messages_json),
                            timestamp,
                            timestamp,
                        ),
                    )
                    row = conn.execute(
                        self._PYDANTIC_MESSAGE_HISTORY_SELECT,
                        (normalized_id,),
                    ).fetchone()
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
        assert row is not None
        return self._pydantic_message_history_row(row)

    def get_pydantic_message_history(
        self,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        normalized_id = str(conversation_id or "").strip()
        if not normalized_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                self._PYDANTIC_MESSAGE_HISTORY_SELECT,
                (normalized_id,),
            ).fetchone()
        return self._pydantic_message_history_row(row) if row is not None else None

    def get_pydantic_message_history_version(
        self,
        conversation_id: str,
    ) -> int:
        """读取当前 history version；不存在时返回 0。"""

        normalized_id = str(conversation_id or "").strip()
        if not normalized_id:
            return 0
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT history_version
                FROM pydantic_message_histories
                WHERE conversation_id = ?
                """,
                (normalized_id,),
            ).fetchone()
        return int(row["history_version"] or 0) if row is not None else 0

    def conversation_openings(self, ids: list[str]) -> dict[str, str]:
        """旧对话只抽取可展示的首句，图片字节和业务 Agent 的内部提示留在历史里。"""
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._connect() as conn:
            rows = conn.execute(f"""
                SELECT h.conversation_id, (
                    SELECT substr(CASE
                        WHEN json_type(m.value,'$.metadata.presentation_user_message') = 'text'
                            THEN json_extract(m.value,'$.metadata.presentation_user_message')
                        WHEN h.conversation_id GLOB 'conversation_global_chat_*' THEN
                            CASE json_type(p.value,'$.content')
                                WHEN 'text' THEN json_extract(p.value,'$.content')
                                WHEN 'array' THEN COALESCE((SELECT value FROM json_each(p.value,'$.content')
                                    WHERE type='text' AND length(trim(value))>0 LIMIT 1),'图片对话')
                            END
                        END, 1, 160)
                    FROM json_each(CAST(h.messages_json AS TEXT)) m, json_each(m.value,'$.parts') p
                    WHERE json_extract(p.value,'$.part_kind')='user-prompt'
                      AND (h.conversation_id GLOB 'conversation_global_chat_*'
                           OR length(json_extract(m.value,'$.metadata.presentation_user_message'))>0)
                    LIMIT 1) AS opening
                FROM pydantic_message_histories h WHERE h.conversation_id IN ({placeholders})""", ids)
            return {row["conversation_id"]: row["opening"] or "" for row in rows}

    def list_pydantic_message_histories(
        self,
        limit: int = 50, *, chats_only: bool = False, offset: int = 0, pinned_ids=(),
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT conversation_id, created_at, updated_at
                FROM pydantic_message_histories
                WHERE conversation_id NOT GLOB 'chat_reply_*'
                  AND (NOT ? OR conversation_id GLOB 'conversation_global_chat_*')
                ORDER BY conversation_id IN (SELECT value FROM json_each(?)) DESC,
                         updated_at DESC, conversation_id DESC
                LIMIT ? OFFSET ?
                """,
                (chats_only, json.dumps(list(pinned_ids)), max(1, int(limit or 50)), offset),
            ).fetchall()
        return [
            {
                "conversation_id": str(row["conversation_id"] or ""),
                "created_at": str(row["created_at"] or ""),
                "updated_at": str(row["updated_at"] or ""),
            }
            for row in rows
        ]

    def delete_idle_chat(self, key: str, reply_pattern: str, title_index: Path) -> bool:
        """一起清除主对话与并行回复，留下删除标记，避免其他窗口沿用旧 ID。"""
        scope = "(conversation_id=? OR conversation_id GLOB ?)"
        ids = (key, reply_pattern)
        with self._write_lock, self._connect() as conn, conn:
            conn.execute("ATTACH DATABASE ? AS chat_index", (str(title_index),))
            conn.execute("BEGIN IMMEDIATE")
            busy_conditions = (
                ("ai_chat_turn_claims", "status='claimed'"),
                ("ai_chat_inbox", "status IN ('received','queued','answer','routing','replacement')"),
                ("ai_deferred_requests", "1"),
                ("ai_tool_receipts", "status IN ('queued','executing','waiting_job','waiting_desktop')"),
            )
            for table, condition in busy_conditions:
                if conn.execute(f"SELECT 1 FROM {table} WHERE {scope} AND {condition} LIMIT 1", ids).fetchone():
                    return False
            for table in ("pydantic_message_histories", "ai_chat_inbox", "ai_chat_turn_claims",
                          "chat_index.pins", "chat_index.titles"):
                conn.execute(f"DELETE FROM {table} WHERE {scope}", ids)
            conn.execute("INSERT INTO chat_index.titles(conversation_id,title,state) VALUES (?,'','deleted')", (key,))
        return True

    def delete_pydantic_message_history(
        self,
        conversation_id: str,
    ) -> bool:
        normalized_id = str(conversation_id or "").strip()
        if not normalized_id:
            return False
        with self._write_lock:
            with self._connect() as conn:
                cursor = conn.execute(
                    """
                    DELETE FROM pydantic_message_histories
                    WHERE conversation_id = ?
                    """,
                    (normalized_id,),
                )
                conn.commit()
        return cursor.rowcount == 1

    # -- ai_chat_turn_claims -------------------------------------------------------

    _AI_CHAT_TURN_CLAIM_COLUMNS = (
        "claim_id",
        "conversation_id",
        "client_message_id",
        "profile_id",
        "actor_id",
        "tenant_id",
        "status",
        "claimed_at",
        "finished_at",
        "error_code",
        "trace_id",
        "last_tool_name",
    )

    @classmethod
    def _ai_chat_turn_claim_row(
        cls,
        row: sqlite3.Row,
    ) -> dict[str, Any]:
        return {
            column: str(row[column] or "") for column in cls._AI_CHAT_TURN_CLAIM_COLUMNS
        }

    def insert_ai_chat_turn_claim(
        self,
        *,
        claim_id: str,
        conversation_id: str,
        client_message_id: str,
        profile_id: str,
        actor_id: str,
        tenant_id: str,
        now: str,
    ) -> dict[str, Any]:
        """原子领取一轮对话；重复的 (conversation_id, client_message_id) 抛 IntegrityError。"""

        if not str(claim_id or "").strip():
            raise ValueError("AI chat turn claim 缺少 claim_id。")
        if not str(conversation_id or "").strip():
            raise ValueError("AI chat turn claim 缺少 conversation_id。")
        if not str(client_message_id or "").strip():
            raise ValueError("AI chat turn claim 缺少 client_message_id。")
        timestamp = str(now or "").strip()
        if not timestamp:
            raise ValueError("AI chat turn claim 缺少领取时间。")
        with self._write_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO ai_chat_turn_claims (
                        claim_id, conversation_id, client_message_id,
                        profile_id, actor_id, tenant_id,
                        status, claimed_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'claimed', ?, '')
                    """,
                    (
                        str(claim_id).strip(),
                        str(conversation_id).strip(),
                        str(client_message_id).strip(),
                        str(profile_id or "").strip(),
                        str(actor_id or "").strip(),
                        str(tenant_id or "").strip(),
                        timestamp,
                    ),
                )
                row = conn.execute(
                    """
                    SELECT * FROM ai_chat_turn_claims
                    WHERE claim_id = ?
                    """,
                    (str(claim_id).strip(),),
                ).fetchone()
                conn.commit()
        assert row is not None
        return self._ai_chat_turn_claim_row(row)

    def update_ai_chat_turn_claim_status(
        self,
        claim_id: str,
        *,
        status: str,
        now: str,
        error_code: str = "",
        trace_id: str = "",
        last_tool_name: str = "",
    ) -> dict[str, Any] | None:
        """只允许把仍处于 claimed 的领取推进到终态；返回更新后的行。"""

        normalized_claim_id = str(claim_id or "").strip()
        normalized_status = str(status or "").strip()
        if not normalized_claim_id or not normalized_status:
            return None
        timestamp = str(now or "").strip()
        if not timestamp:
            raise ValueError("AI chat turn claim 缺少终态时间。")
        with self._write_lock:
            with self._connect() as conn:
                cursor = conn.execute(
                    """
                    UPDATE ai_chat_turn_claims
                    SET status = ?, finished_at = ?, error_code = ?,
                        trace_id = ?, last_tool_name = ?
                    WHERE claim_id = ? AND status = 'claimed'
                    """,
                    (
                        normalized_status,
                        timestamp,
                        str(error_code or "").strip(),
                        str(trace_id or "").strip(),
                        str(last_tool_name or "").strip(),
                        normalized_claim_id,
                    ),
                )
                row = conn.execute(
                    """
                    SELECT * FROM ai_chat_turn_claims
                    WHERE claim_id = ?
                    """,
                    (normalized_claim_id,),
                ).fetchone()
                conn.commit()
        if row is None or cursor.rowcount != 1:
            return None
        return self._ai_chat_turn_claim_row(row)

    def get_ai_chat_turn_claim(
        self,
        conversation_id: str,
        client_message_id: str,
    ) -> dict[str, Any] | None:
        conversation = str(conversation_id or "").strip()
        message_id = str(client_message_id or "").strip()
        if not conversation or not message_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM ai_chat_turn_claims
                WHERE conversation_id = ? AND client_message_id = ?
                """,
                (conversation, message_id),
            ).fetchone()
        return self._ai_chat_turn_claim_row(row) if row is not None else None

    def latest_ai_chat_turn_claim_for_conversation(
        self,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        """返回该 conversation 最近一次领取，用于归属校验；不读取消息内容。"""

        conversation = str(conversation_id or "").strip()
        if not conversation:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM ai_chat_turn_claims
                WHERE conversation_id = ? AND NOT EXISTS (
                    SELECT 1 FROM ai_chat_inbox i WHERE i.conversation_id=ai_chat_turn_claims.conversation_id
                    AND i.message_id=ai_chat_turn_claims.client_message_id AND i.status IN ('removed','parallel')
                )
                ORDER BY claimed_at DESC, claim_id DESC
                LIMIT 1
                """,
                (conversation,),
            ).fetchone()
        return self._ai_chat_turn_claim_row(row) if row is not None else None

    # -- exchange_rates -----------------------------------------------------------

    def save_exchange_rates(self, rates: dict[str, float], fetched_at: str, *, source: str = "") -> None:
        """Replace the stored snapshot: one row per currency pair."""
        fetched = str(fetched_at or "") or utc_now()
        with self._connect() as conn:
            conn.execute("DELETE FROM exchange_rates")
            for pair, rate in _dict(rates).items():
                pair_key = str(pair or "").strip()
                try:
                    rate_value = float(rate)
                except (TypeError, ValueError):
                    continue
                if not pair_key or rate_value <= 0:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO exchange_rates (pair, rate, fetched_at) VALUES (?, ?, ?)",
                    (pair_key, rate_value, fetched),
                )
            conn.execute(
                "INSERT OR REPLACE INTO runtime_secrets(namespace, secret_path, secret_json, updated_at) VALUES (?, ?, ?, ?)",
                ("exchange_rates", "source", json_dumps(source), utc_now()),
            )
            conn.commit()

    def load_exchange_rates(self) -> dict[str, Any]:
        """Return ``{"rates": {pair: rate}, "fetched_at": str}`` (empty when unset)."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM exchange_rates").fetchall()
            source = conn.execute("SELECT secret_json FROM runtime_secrets WHERE namespace=? AND secret_path=?",
                                  ("exchange_rates", "source")).fetchone()
        rates: dict[str, float] = {}
        fetched_at = ""
        for row in rows:
            rates[str(row["pair"])] = float(row["rate"] or 0)
            fetched_at = max(fetched_at, str(row["fetched_at"] or ""))
        return {"rates": rates, "fetched_at": fetched_at, "source": json_loads(source[0], "") if source else ""}


def _record_from_row(
    row: sqlite3.Row, drafts: dict[str, Any]
) -> dict[str, Any]:
    platforms = [
        platform
        for platform in PLATFORMS
        if isinstance(drafts.get(platform), dict)
        and (
            drafts[platform].get("enabled")
            or drafts[platform].get("title")
            or drafts[platform].get("category_id")
        )
    ]
    draft_statuses = {
        platform: str(drafts[platform].get("status") or "collected")
        for platform in PLATFORMS
        if isinstance(drafts.get(platform), dict)
    }
    ml_draft = _dict(drafts.get("mercadolibre"))
    return {
        "product_id": row["product_id"],
        "title": row["title"],
        "main_image": row["main_image"] or "",
        "source_platform": row["source_platform"],
        "source_url": row["source_url"],
        "collect_status": row["collect_status"],
        "workflow_status": draft_statuses.get("mercadolibre", "collected"),
        "draft_statuses": draft_statuses,
        "ai_copy_status": "done"
        if draft_statuses.get("mercadolibre")
        in {"copy_ready", "images_ready", "ready_to_publish", "published"}
        else "pending",
        "image_status": "done"
        if draft_statuses.get("mercadolibre")
        in {"images_ready", "ready_to_publish", "published"}
        else "pending",
        "category_status": "done" if ml_draft.get("category_id") else "pending",
        "attributes_status": "done"
        if isinstance(ml_draft.get("attributes"), dict) and ml_draft.get("attributes")
        else "pending",
        "pricing_status": "done"
        if any(
            isinstance(item, dict)
            and isinstance(item.get("applied_price"), dict)
            and str(item["applied_price"].get("amount") or "").strip()
            for item in _dict(_dict(ml_draft.get("pricing")).get("targets")).values()
        )
        else "pending",
        "precheck_status": json_loads(row["precheck_json"], "pending"),
        "publish_status": ml_draft.get("publish_status") or "not_ready",
        "optimized": draft_statuses.get("mercadolibre")
        in {"copy_ready", "images_ready", "ready_to_publish", "published"},
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "platforms": platforms,
        "product_file_path": f"sqlite://products/{row['product_id']}",
    }
