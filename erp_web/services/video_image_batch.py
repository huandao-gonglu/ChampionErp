"""按草稿核对套图依赖。部分成功时仅允许明确选择的可用共用页。"""
from __future__ import annotations

from erp_web.product_model.image_preparation import evaluate_image_set_batch
from erp_web.product_model.video_preparation import available_images


def batch_material(ctx, product, draft, batch_id, *, selected=()):
    queue = ctx.image_batches.preparation(batch_id)
    batch = ctx.image_batches.get(batch_id)
    if ((not queue and not batch) or (queue and queue.draft_id != draft["draft_id"])
            or (batch and (batch.draft_id != draft["draft_id"] or batch.product_id != product["product_id"]
                           or batch.image_set is None))):
        raise ValueError("套图批次不属于当前草稿")
    if (queue and queue.status == "queued") or (batch and ctx.image_batches.blocks_changes(batch)):
        return {"status": "waiting_images", "reason": "等待指定套图完成并采用"}
    if not batch:
        return {"status": "review", "reason": "指定套图未能生成，未混用旧图片"}
    state = evaluate_image_set_batch(product, draft, batch)
    allowed = {row["id"] for row in available_images(product, draft)}
    pages = [{"position": i, "id": row["asset_id"], "role": row["role"], "applied": row["applied"],
              "available": row["asset_exists"] and row["asset_id"] in allowed}
             for i, row in enumerate(state["pages"], 1) if row["scope"] == "common"]
    if not pages:
        return {"status": "review", "reason": "指定套图没有共用页"}
    usable = [row for row in pages if row["available"]]
    if selected:
        if not set(selected) <= {row["id"] for row in usable}:
            raise ValueError("所选图片已不属于本轮套图可用共用页")
        return {"status": "waiting_desktop", "image_ids": list(selected),
                "selection_reason": "按本轮套图中明确选定的共用页顺序"}
    missing = [row["position"] for row in pages if not row["available"]]
    if missing or not all(row["applied"] for row in usable):
        problem = ("缺少共用页 " + "、".join(map(str, missing))) if missing else "共用页尚未采用"
        return {"status": "awaiting_selection" if usable else "review", "candidates": pages,
                "awaiting_apply": not missing,
                "reason": problem + "，请核对本轮可用图片，未混用旧图"}
    return {"status": "waiting_desktop", "image_ids": [row["id"] for row in usable[:6]],
            "selection_reason": "已采用的单图展示" if len(usable) == 1 else "本草稿指定批次已采用的共用页"}


def verify_batch_images(ctx, product, draft, batch_id, ids):
    state = batch_material(ctx, product, draft, batch_id, selected=ids)
    if state["status"] != "waiting_desktop":
        raise ValueError(state["reason"])
