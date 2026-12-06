# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from erp_web.context import get_context
from erp_web.product_model.online_published_at import merge_published_at, normalize_published_at
from erp_web.runtime_units.order_source_bindings import bindings_from_publish_job
from erp_web.runtime_units.publish_confirmation import resolve_publish_store_binding
from erp_web.schemas.online_products import digest
from erp_web.services.online_product_service import account_identity
from erp_web.stores.online_product_store import OnlineConflict, OnlineProductStore
from erp_web.stores.order_notification_store import OrderNotificationStore
from erp_web.stores.order_procurement_store import OrderProcurementStore

logger = logging.getLogger(__name__)

from .collect_helpers import collect_time_iso
from .draft_publish_context import (
    draft_publish_targets,
    merge_target_listing_into_draft,
)
from .image_pool_core import source_image_refs
from .publish_helpers import (
    precheck_item,
    remote_publish_identity,
)

if TYPE_CHECKING:
    from erp_web.context import AppContext


_OUTCOME_UNKNOWN_NEXT_ACTION = (
    "请先通过平台后台、任务或映射对账确认远端结果；确认前不要重新发布"
)


def append_publish_log(entry: dict[str, Any]) -> None:
    """插入 publish_logs 表（大报文仍写 artifacts 文件，表存路径）。"""
    get_context().db.insert_publish_log(entry)


def load_publish_logs(limit: int = 200) -> list[dict[str, Any]]:
    return get_context().db.list_publish_logs(limit=limit)


def publish_bus_terminal_status(status: str) -> str:
    value = str(status or "").strip().lower()
    if value == "success":
        return "published"
    if value == "outcome_unknown":
        return "outcome_unknown"
    if value in {"interrupted", "needs_attention"}:
        return value
    if value in {
        "failed",
        "partial",
        "not_ready",
        "ready_for_real_publish",
        "skipped",
    }:
        return value
    return ""


def publish_bus_log_exists(
    job_id: str,
    platform: str,
    *,
    context: "AppContext | None" = None,
) -> bool:
    runtime_context = context or get_context()
    return runtime_context.db.publish_log_exists(
        str(job_id or ""),
        str(platform or ""),
    )


def _publish_bus_text(value: Any) -> str:
    if not isinstance(value, (str, int, float, bool)):
        return ""
    return str(value).strip()


def _publish_bus_field_errors(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return {}
    normalized: dict[str, list[str]] = {}
    for raw_field, raw_messages in value.items():
        field = _publish_bus_text(raw_field)
        if not field:
            continue
        if isinstance(raw_messages, list):
            values = raw_messages
        elif isinstance(raw_messages, (str, int, float, bool)):
            values = [raw_messages]
        else:
            values = []
        messages = list(
            dict.fromkeys(
                text
                for text in (
                    _publish_bus_text(item)
                    for item in values
                    if isinstance(item, (str, int, float, bool))
                )
                if text
            )
        )
        if messages:
            normalized[field] = messages
    return normalized


def _publish_bus_error_details(
    item: dict[str, Any],
    terminal_status: str,
) -> dict[str, Any]:
    if terminal_status == "published":
        return {}
    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    raw_error_map = (
        result.get("error_map")
        if isinstance(result.get("error_map"), dict)
        else {}
    )
    has_error = bool(
        terminal_status in {"failed", "not_ready", "outcome_unknown"}
        or raw_error_map
        or str(item.get("error") or result.get("error") or "").strip()
    )
    if not has_error:
        return {}

    summary = (
        _publish_bus_text(raw_error_map.get("summary"))
        or _publish_bus_text(item.get("error"))
        or _publish_bus_text(result.get("error"))
        or (
            "远端发布结果尚未确认"
            if terminal_status == "outcome_unknown"
            else "发布失败"
        )
    )
    error_code = (
        _publish_bus_text(raw_error_map.get("error_code"))
        or _publish_bus_text(result.get("error_code"))
        or "PUBLISH_BUS_FAILED"
    )
    field_errors = _publish_bus_field_errors(raw_error_map.get("field_errors"))
    next_action = _publish_bus_text(raw_error_map.get("next_action"))
    retryable_value = raw_error_map.get("retryable")
    retryable = retryable_value if isinstance(retryable_value, bool) else False
    if terminal_status == "outcome_unknown":
        # 未知结果必须保留发布锁并先对账；平台返回的普通“重试”提示不能覆盖。
        next_action = _OUTCOME_UNKNOWN_NEXT_ACTION
        retryable = False
    elif not next_action and terminal_status in {"failed", "not_ready"}:
        next_action = "按字段提示修复后重试"
    return {
        "summary": summary,
        "error_code": error_code,
        "field_errors": field_errors,
        "next_action": next_action,
        "retryable": retryable,
    }


def apply_publish_bus_result_to_draft(
    draft: dict[str, Any],
    job_state: dict[str, Any],
    platform: str,
    item: dict[str, Any],
) -> dict[str, Any]:
    draft = dict(draft or {})
    terminal_status = publish_bus_terminal_status(str(item.get("status") or ""))
    if not terminal_status:
        return draft
    error_details = _publish_bus_error_details(item, terminal_status)
    updates: dict[str, Any] = {"publish_status": terminal_status}
    if terminal_status == "published":
        updates["status"] = "published"
        updates["validation_errors"] = []
    elif error_details:
        validation_errors = [
            precheck_item(
                str(error_details["error_code"]),
                field,
                message,
                "error",
                str(error_details["next_action"]),
            )
            for field, messages in error_details["field_errors"].items()
            for message in messages
        ]
        if not validation_errors:
            validation_errors = [
                precheck_item(
                    str(error_details["error_code"]),
                    "publish",
                    str(error_details["summary"]),
                    "error",
                    str(error_details["next_action"]),
                )
            ]
        updates["validation_errors"] = validation_errors
    last_publish_task = {
        "job_id": str(job_state.get("job_id") or ""),
        "status": terminal_status,
        "platform_status": str(item.get("status") or ""),
        "stage": str(item.get("stage") or ""),
        "error": str(item.get("error") or ""),
        "attempts": item.get("attempts", 0),
        **remote_publish_identity(item.get("result")),
        "updated_at": str(item.get("updated_at") or job_state.get("updated_at") or collect_time_iso()),
    }
    if error_details:
        last_publish_task.update(
            {
                "error": str(error_details["summary"]),
                "error_code": str(error_details["error_code"]),
                "field_errors": error_details["field_errors"],
                "next_action": str(error_details["next_action"]),
                "retryable": bool(error_details["retryable"]),
            }
        )
    sku_result = item.get("result") if isinstance(item.get("result"), dict) else {}
    if "grouping" in sku_result:
        last_publish_task["grouping"] = sku_result["grouping"]
    updates["last_publish_task"] = last_publish_task
    target = {
        "platform": platform,
        "site": str(item.get("site") or draft.get("site") or ""),
    }
    return merge_target_listing_into_draft(draft, target, updates)


def append_publish_bus_terminal_log(
    product: dict[str, Any],
    draft: dict[str, Any],
    job_state: dict[str, Any],
    platform: str,
    item: dict[str, Any],
    *,
    context: "AppContext | None" = None,
) -> None:
    runtime_context = context or get_context()
    job_id = str(job_state.get("job_id") or "")
    reconciliation = (
        item.get("reconciliation")
        if isinstance(item.get("reconciliation"), dict)
        else {}
    )
    attempts = int(item.get("attempts") or 0)
    log_job_id = f"{job_id}:reconciliation" if job_id and reconciliation else f"{job_id}:retry:{attempts}" if job_id and attempts > 1 else job_id
    if (
        log_job_id
        and runtime_context.db.publish_log_exists(log_job_id, platform)
    ):
        return
    from .publish_logs_runtime import (
        _product_id_for_log,
        _write_publish_artifacts,
    )

    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    payload = {
        "job_id": job_id,
        **({"reconciliation": reconciliation} if reconciliation else {}),
        "platform": platform,
        "product_id": str(product.get("product_id") or ""),
        "stage": item.get("stage") or "",
        "attempts": item.get("attempts", 0),
    }
    payload_path, response_path = _write_publish_artifacts(
        f"publish-bus-{platform}",
        payload,
        result or item,
        output_dir=runtime_context.paths.output_dir,
        artifact_key=f"{log_job_id}:{platform}" if log_job_id else "",
    )
    terminal_status = publish_bus_terminal_status(str(item.get("status") or ""))
    error_details = _publish_bus_error_details(item, terminal_status)
    runtime_context.db.insert_publish_log_once(
        {
            "job_id": log_job_id,
            **({"source_job_id": job_id} if log_job_id != job_id else {}),
            **({"reconciliation": reconciliation} if reconciliation else {}),
            "product_id": str(item.get("product_id") or product.get("product_id") or _product_id_for_log(product, platform)),
            "platform": platform,
            "draft_id": str(item.get("draft_id") or draft.get("draft_id") or ""),
            "status": terminal_status or str(item.get("status") or ""),
            "started_at": str(item.get("created_at") or job_state.get("created_at") or ""),
            "finished_at": str(item.get("updated_at") or job_state.get("updated_at") or collect_time_iso()),
            "request_payload_path": payload_path,
            "response_body_path": response_path,
            "error_code": str(
                error_details.get("error_code")
                or result.get("error_code")
                or result.get("status")
                or item.get("status")
                or ""
            ),
            "error_message": str(
                error_details.get("summary")
                or item.get("error")
                or result.get("error")
                or ""
            ),
            "field_errors": error_details.get("field_errors") or {},
            "next_action": str(error_details.get("next_action") or ""),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "shop": platform,
            "sku": "、".join(str(row.get("sku") or "") for row in draft.get("sku_items", []) if row.get("selected")),
            "error": str(
                error_details.get("summary")
                or item.get("error")
                or result.get("error")
                or ""
            ),
            "image": source_image_refs(product)[:1],
        }
    )


def persist_publish_bus_terminal_results(
    job_state: dict[str, Any],
    *,
    context: "AppContext | None" = None,
) -> dict[str, Any]:
    if not isinstance(job_state, dict):
        return {}
    runtime_context = context or get_context()
    product = job_state.get("product") if isinstance(job_state.get("product"), dict) else {}
    job_product_id = str(product.get("product_id") or "").strip()
    persisted_drafts: dict[str, dict[str, Any]] = {}
    persistence_errors: list[str] = []
    platforms = job_state.get("platforms") if isinstance(job_state.get("platforms"), dict) else {}
    for platform, item in platforms.items():
        if not isinstance(item, dict):
            continue
        terminal_status = publish_bus_terminal_status(str(item.get("status") or ""))
        if not terminal_status:
            continue
        try:
            draft_id = str(item.get("draft_id") or "").strip()
            target_product_id = str(item.get("product_id") or job_product_id).strip()
            if not draft_id or not target_product_id:
                raise RuntimeError(
                    f"发布任务 {job_state.get('job_id') or ''} 缺少 draft_id 或 product_id，已阻止不安全的终态回写。"
                )
            with runtime_context.products.mutation_scope(
                {"product_id": target_product_id, "draft_id": draft_id}
            ):
                draft = runtime_context.db.load_draft_model(draft_id)
                if not draft:
                    raise RuntimeError(f"发布任务绑定草稿不存在：{draft_id}")
                stored_product_id = str(draft.get("product_id") or "").strip()
                source_product_id = str(draft.get("source_product_id") or stored_product_id).strip()
                target_platform = str(platform).strip().lower()
                target_site = str(item.get("site") or "").strip().lower()
                targets = draft_publish_targets(draft)
                bound_target = next((target for target in targets
                                     if target["platform"] == target_platform and target["site"].lower() == target_site), None)
                if (
                    stored_product_id != target_product_id
                    or source_product_id != target_product_id
                ):
                    raise RuntimeError(
                        "发布任务草稿绑定不一致："
                        f"job={job_state.get('job_id') or ''}, draft={draft_id}, "
                        f"expected_product={target_product_id}, "
                        f"actual_product={stored_product_id}/{source_product_id}"
                    )
                if not target_site or bound_target is None:
                    raise RuntimeError(
                        "发布任务目标不属于绑定草稿："
                        f"job={job_state.get('job_id') or ''}, draft={draft_id}, "
                        f"target={target_platform}/{target_site or '-'}"
                    )
                last_job_id = (bound_target.get("last_publish_task") or {}).get("job_id")
                if item.get("reconciliation") and last_job_id and last_job_id != job_state["job_id"]:
                    last_job = runtime_context.db.load_publish_job(last_job_id)
                    if last_job and (last_job.get("created_at", ""), last_job_id) > (job_state.get("created_at", ""), job_state["job_id"]):
                        # 核对旧任务可更新其日志，草稿继续展示较新的发布任务。
                        append_publish_bus_terminal_log(product, draft, job_state, str(platform), item, context=runtime_context)
                        continue
                draft = apply_publish_bus_result_to_draft(
                    draft,
                    job_state,
                    str(platform),
                    item,
                )
                runtime_context.db.upsert_draft_model(
                    target_product_id,
                    str(draft.get("platform") or ""),
                    draft,
                )
                saved_draft = runtime_context.db.load_draft_model(draft_id)
            append_publish_bus_terminal_log(
                product,
                saved_draft,
                job_state,
                str(platform),
                item,
                context=runtime_context,
            )
            persisted_drafts[str(platform)] = {
                "draft_id": draft_id,
                "product_id": target_product_id,
                "site": str(item.get("site") or saved_draft.get("site") or ""),
                "status": terminal_status,
            }
        except Exception as exc:
            persistence_errors.append(str(exc))
    bindings = bindings_from_publish_job(job_state)
    if bindings:
        orders = OrderNotificationStore(
            runtime_context.paths.data_dir / "order-notifications.sqlite3"
        )
        OrderProcurementStore(orders).add_bindings(bindings)
    _schedule_published_online_ingest(job_state, context=runtime_context)
    if persisted_drafts:
        job_state["persisted_drafts"] = persisted_drafts
    if persistence_errors:
        raise RuntimeError("; ".join(persistence_errors))
    return job_state


def _extract_remote_id_for_platform(platform: str, row: dict[str, Any]) -> str:
    """从逐 SKU 或单件发布回执中提取在线商品列表使用的远端刊登身份。"""
    identity = remote_publish_identity(row.get("result") if isinstance(row.get("result"), dict) else row)
    if platform == "yandex":
        return str(row.get("offer_id") or identity.get("offer_id") or row.get("sku") or "").strip()
    if platform == "ozon":
        for candidate in (row.get("product_id"), identity.get("product_id"), row.get("external_id"), identity.get("external_id")):
            text = str(candidate or "").strip()
            if text.isascii() and text.isdigit() and int(text) > 0:
                return text
        return ""
    if platform == "mercadolibre":
        nested = row.get("result") if isinstance(row.get("result"), dict) else {}
        publication = nested.get("publication") if isinstance(nested.get("publication"), dict) else {}
        for candidate in (
            publication.get("parent_item_id"),
            row.get("item_id"),
            row.get("external_id"),
            identity.get("item_id"),
            identity.get("external_id"),
        ):
            text = str(candidate or "").strip()
            if text.startswith("CBT") and text[3:].isdigit():
                return text
    return ""


def published_online_remote_ids(job_state: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """收集本次发布任务已确认成功的远端商品 ID（按平台与发布店铺身份分组）。"""
    platforms = job_state.get("platforms") if isinstance(job_state.get("platforms"), dict) else {}
    approvals = job_state.get("approved_publications") if isinstance(job_state.get("approved_publications"), dict) else {}
    collected: list[tuple[str, str, list[str]]] = []
    for platform, item in platforms.items():
        if platform not in {"yandex", "ozon", "mercadolibre"} or not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip().lower()
        if status not in {"success", "published", "real_publish_success", "partial"}:
            continue
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        remote_ids: list[str] = []
        sku_results = result.get("sku_results")
        if isinstance(sku_results, list) and sku_results:
            for row in sku_results:
                if not isinstance(row, dict) or str(row.get("status") or "").strip().lower() != "published":
                    continue
                if remote_id := _extract_remote_id_for_platform(platform, row):
                    remote_ids.append(remote_id)
        elif status != "partial":
            if remote_id := _extract_remote_id_for_platform(platform, result):
                remote_ids.append(remote_id)
        unique_ids = list(dict.fromkeys(remote_ids))
        if unique_ids:
            approval = approvals.get(platform) if isinstance(approvals.get(platform), dict) else {}
            store_identity = str(approval.get("store_identity") or "").strip()
            collected.append((platform, store_identity, unique_ids))
    return collected


def _published_at_map_for_platform(job_state: dict[str, Any], platform: str, remote_ids: list[str]) -> dict[str, str]:
    """从发布任务状态确定性提取各远端 SKU 的 UTC 发布时间，避免引入波动时间破坏幂等键。"""
    wanted = set(remote_ids)
    if not wanted:
        return {}
    fallback = (
        normalize_published_at(job_state.get("created_at"), assume_local=True)
        or normalize_published_at(job_state.get("updated_at"), assume_local=True)
    )
    platforms = job_state.get("platforms") if isinstance(job_state.get("platforms"), dict) else {}
    item = platforms.get(platform) if isinstance(platforms.get(platform), dict) else {}
    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    sku_results = result.get("sku_results") if isinstance(result.get("sku_results"), list) else []
    resolved: dict[str, str] = {}
    for row in sku_results:
        if not isinstance(row, dict) or str(row.get("status") or "").strip().lower() != "published":
            continue
        remote_id = _extract_remote_id_for_platform(platform, row)
        if not remote_id or remote_id not in wanted:
            continue
        nested = row.get("result") if isinstance(row.get("result"), dict) else {}
        checkpoint = nested.get("checkpoint") if isinstance(nested.get("checkpoint"), dict) else {}
        evidence = checkpoint.get("evidence") if isinstance(checkpoint.get("evidence"), dict) else {}
        candidates = [
            (evidence.get(step) or {}).get("at")
            for step in ("offer_mapping", "campaign_offer", "price")
            if isinstance(evidence.get(step), dict)
        ]
        candidates.extend([row.get("updated_at"), fallback])
        ts = next((norm for raw in candidates if (norm := normalize_published_at(raw, assume_local=True))), "")
        if ts:
            prev = resolved.get(remote_id, "")
            resolved[remote_id] = merge_published_at((prev, "local_publish"), (ts, "local_publish"))[0]
    if fallback:
        for remote_id in remote_ids:
            resolved.setdefault(remote_id, fallback)
    return resolved


def _schedule_published_online_ingest(job_state: dict[str, Any], *, context: "AppContext") -> None:
    """发布成功后只针对新发 SKU 入队定向同步，秒级写入在线商品列表，绝不阻塞或影响发布终态落库。"""
    targets = published_online_remote_ids(job_state)
    if not targets:
        return
    job_id = str(job_state.get("job_id") or "").strip()
    if not job_id:
        return
    try:
        store_config = context.config.load_store_config()
    except Exception as exc:
        logger.warning("新发商品自动入库读取店铺配置失败（不影响发布结果）：%s", exc)
        return
    online_store = OnlineProductStore(context.db)
    enqueued = False
    for platform, store_identity, remote_ids in targets:
        try:
            account = account_identity(platform, store_config)
            if not account:
                continue
            if store_identity:
                current_identity = resolve_publish_store_binding(platform, store_config).identity
                if current_identity != store_identity:
                    continue
            key = f"publish-ingest:{job_id}:{platform}:{digest(sorted(remote_ids))[:12]}"
            request_payload: dict[str, Any] = {
                "ids": remote_ids,
                "catalog": "current",
                "source": "publish",
                "publish_job_id": job_id,
            }
            published_at_map = _published_at_map_for_platform(job_state, platform, remote_ids)
            if published_at_map:
                request_payload["published_at_map"] = published_at_map
            online_store.enqueue(
                platform,
                account,
                "sync",
                "*",
                request_payload,
                key,
            )
            enqueued = True
        except OnlineConflict:
            # 店铺当前正在同步或执行修改时跳过自动入库，不干扰发布终态。
            continue
        except Exception as exc:
            logger.warning("新发商品自动入库排队失败（platform=%s, job=%s）：%s", platform, job_id, exc)
    if enqueued and context._online_products is not None:
        context._online_products._wake.set()


__all__ = [
    "apply_publish_bus_result_to_draft",
    "append_publish_bus_terminal_log",
    "load_publish_logs",
    "persist_publish_bus_terminal_results",
    "publish_bus_log_exists",
    "publish_bus_terminal_status",
    "published_online_remote_ids",
]
