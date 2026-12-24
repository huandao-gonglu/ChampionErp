"""图片内容决策与发布资源交付分离；只根据当前引用判断内容状态。"""

import hashlib
import json

from .draft_image_model import normalize_draft_image_refs


def image_bindings(product, draft, *, selected_only=True):
    defaults = {row["id"]: row.get("image_asset_id", "") for row in product.get("sku_items", [])}
    sku_bindings = []
    for row in draft.get("sku_items", []):
        if selected_only and not row.get("selected"):
            continue
        override = row.get("overrides", {}).get("image_asset_id")
        sku_bindings.append((row["sku_id"], defaults.get(row["sku_id"], "") if override is None else override))
    return {
        "common": sorted({ref["asset_id"] for ref in draft.get("images", [])}),
        "skus": sorted(sku_bindings),
    }


def image_content_fingerprint(product, draft):
    value = {**image_bindings(product, draft), "targets": [
        [target.get("platform"), target.get("site"), target.get("language")]
        for target in draft.get("target_sites", [])
    ], "manual_revision": draft.get("images_manually_modified_at", "")}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def image_preparation_status(product, draft):
    fingerprint = image_content_fingerprint(product, draft)
    saved = draft.get("image_preparation") or {}
    bindings = image_bindings(product, draft)
    ids = set(bindings["common"]) | {asset for _, asset in bindings["skus"] if asset}
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    # 老数据没有操作者证据。只保护当前已加工素材，不伪称它一定由用户修改。
    processed = any(pool.get(id, {}).get("origin") in {"ai_translated", "ai_generated", "local_upload", "chatgpt_import"}
                    or pool.get(id, {}).get("derived_from_id") for id in ids)
    manual = bool(draft.get("images_manually_modified_at")) or any(
        pool.get(id, {}).get("raw", {}).get("image_content_actor") == "user" for id in ids)
    if saved.get("fingerprint") == fingerprint:
        return {"status": saved["mode"], "fingerprint": fingerprint, "manually_modified": manual}
    return {"status": "needs_confirmation" if manual or processed else "unprocessed",
            "fingerprint": fingerprint, "manually_modified": manual}


def image_batch_source(batch) -> str:
    if getattr(batch, "preparation_fingerprint", "") or str(getattr(batch, "conversation_id", "") or "").startswith(
        "draft_image_prepare_"
    ):
        return "ai"
    return "manual"


def evaluate_image_set_batch(product: dict, draft: dict, batch) -> dict:
    plan = batch.image_set
    pool_ids = {
        str(item.get("id") or "")
        for item in product.get("source", {}).get("image_pool", [])
        if isinstance(item, dict) and item.get("id") and str(item.get("status") or "").lower() != "empty"
    }
    current_common_ids = {ref["asset_id"] for ref in normalize_draft_image_refs(draft.get("images"))}
    selected_sku_ids = {row["sku_id"] for row in draft.get("sku_items", []) if row.get("selected")}
    sku_override_map = {
        row["sku_id"]: str((row.get("overrides") or {}).get("image_asset_id") or "")
        for row in draft.get("sku_items", [])
    }
    items_by_key = {item.source_id: item for item in batch.items}
    pages = []
    applicable_common_count = 0
    applicable_sku_count = 0
    applicable_count = 0
    unselected_sku_pages: list[str] = []
    successful_existing = []

    for page in plan.pages:
        item = items_by_key.get(page.key)
        status = item.status if item else "failed"
        outcome_unknown = bool(item.outcome_unknown) if item else False
        asset_id = (
            item.result_asset_ids[0]
            if (item and item.status == "success" and not item.outcome_unknown and item.result_asset_ids)
            else ""
        )
        asset_exists = bool(asset_id and asset_id in pool_ids)
        if page.scope == "sku":
            active_skus = [sid for sid in page.sku_ids if sid in selected_sku_ids]
            unselected_skus = [sid for sid in page.sku_ids if sid not in selected_sku_ids]
            skus_selected = bool(page.sku_ids) and not unselected_skus
            applied = bool(asset_exists and active_skus and all(sku_override_map.get(sid) == asset_id for sid in active_skus))
            if unselected_skus:
                unselected_sku_pages.append(page.key)
            if asset_exists and skus_selected:
                applicable_sku_count += 1
            if asset_exists and active_skus:
                applicable_count += 1
        else:
            unselected_skus = []
            skus_selected = True
            applied = bool(asset_exists and asset_id in current_common_ids)
            if asset_exists:
                applicable_common_count += 1
                applicable_count += 1
        entry = {
            "key": page.key,
            "scope": page.scope,
            "role": page.role,
            "title": page.title,
            "sku_ids": list(page.sku_ids),
            "sku_source_mode": page.sku_source_mode,
            "status": status,
            "outcome_unknown": outcome_unknown,
            "error": item.error if item else "",
            "asset_id": asset_id,
            "asset_exists": asset_exists,
            "skus_selected": skus_selected,
            "unselected_sku_ids": unselected_skus,
            "applied": applied,
        }
        if asset_exists:
            successful_existing.append(entry)
        pages.append(entry)

    queued = sum(item.status == "queued" for item in batch.items)
    running = sum(item.status == "running" for item in batch.items)
    success = sum(item.status == "success" and not item.outcome_unknown for item in batch.items)
    failed = sum(item.status == "failed" for item in batch.items)
    unknown_count = sum(bool(item.outcome_unknown) for item in batch.items)
    terminal = not (queued or running)
    already_applied = bool(successful_existing) and all(entry["applied"] for entry in successful_existing)
    return {
        "batch_id": batch.conversation_id,
        "batch_draft_id": batch.draft_id,
        "source": image_batch_source(batch),
        "created_at": batch.created_at,
        "updated_at": batch.updated_at,
        "style": plan.style,
        "preset_id": plan.preset_id,
        "aspect_ratio": plan.aspect_ratio,
        "terminal": terminal,
        "total": len(batch.items),
        "completed": success + failed,
        "queued": queued,
        "running": running,
        "success": success,
        "failed": failed,
        "unknown_count": unknown_count,
        "already_applied": already_applied,
        "applicable_common_count": applicable_common_count,
        "applicable_sku_count": applicable_sku_count,
        "applicable_count": applicable_count,
        "unselected_sku_pages": unselected_sku_pages,
        "pages": pages,
    }
