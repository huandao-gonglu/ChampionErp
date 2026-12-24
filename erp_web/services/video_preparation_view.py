"""草稿视频可用素材、现有选择和任务摘要。工作台和对话共用实际制作的筛选规则。"""
from __future__ import annotations

from erp_shared.video_contracts import DraftVideoItem, FINAL_STATES
from erp_web.product_model.video_preparation import (
    available_images, choose_material, selection_snapshot, source_candidates, video_platform_block,
)
from erp_web.stores.video_job_store import VideoJobStore
from .video_projects import dependencies, receipt, reusable_quality
from .video_service import video_path


def _reusable(ctx, store, product, images):
    # 这里只列有可访问素材的合格工程。真正复用时还要重验每份文件及有效渲染参数。
    allowed = {row["id"]: row["sha256"] for row in images}
    for asset in reversed(product["source"].get("video_pool", [])):
        if not asset.get("project_id") or not video_path(ctx.paths.data_dir / "videos", asset["id"]).is_file():
            continue
        record = store.project(product["product_id"], key=asset["project_id"])
        if not record:
            continue
        key, project = record
        if (project["output_id"] != asset["id"] or not reusable_quality(project)
                or any(allowed.get(row["id"]) not in ("", row["sha256"]) for row in project["images"])):
            continue
        source, missing, music = dependencies(ctx, product, project)
        if missing or music or (project["source_id"] and not source):
            continue
        yield {"video_id": asset["id"], "project_id": key, "preset": project["preset"],
               "bgm_id": project["options"].get("bgm_id", ""), "image_count": len(project["images"])}


def preparation_view(ctx, product, draft, *, detail=False):
    store = VideoJobStore(ctx.paths.data_dir)
    existing = selection_snapshot(draft)
    exceptions = {k: value for k, value in existing["skus"].items() if value is not None}
    sources = source_candidates(product)
    images = available_images(product, draft)
    adopt = not video_platform_block(draft)
    reason = ctx.products.video_preparation_block(product, draft, adopt=adopt)
    decision = ({"status": "skipped", "reason": reason} if reason else
                choose_material(product, draft, DraftVideoItem(draft_id=draft["draft_id"], adopt=adopt)))
    jobs = store.list_jobs(draft_id=draft["draft_id"], product_id=product["product_id"], limit=4)
    online = ctx.desktop_connections.video_devices() if jobs else set()
    tasks = [receipt(job, online=online) for job in jobs[:3]]
    latest = tasks[0] if tasks else {}
    action = "slideshow" if decision.get("preset") == "slideshow" else "source"
    if decision["status"] == "skipped":
        action = "preserve" if existing["shared"] or (existing["skus"] and len(exceptions) == len(existing["skus"])) else "skip"
    elif latest and latest["status"] not in FINAL_STATES:
        action = "choose" if latest["status"] == "awaiting_selection" else "wait"
    elif latest.get("status") in {"review", "unknown", "no_subtitles", "failed"}:
        action = "check"
    elif decision["status"] == "awaiting_selection" and decision.get("preset") != "slideshow":
        action = "choose"
    latest_reason = latest.get("reason") if action in {"check", "wait", "choose"} else ""
    result = {
        "draft_id": draft["draft_id"], "product_id": product["product_id"],
        "action": action, "reason": latest_reason or decision.get("reason") or decision.get("selection_reason", ""),
        "can_adopt": adopt and not reason and len(exceptions) < len(existing["skus"]),
        "source_count": len(sources), "sources": sources if detail else sources[:4],
        "image_count": len(images), "selected": existing["shared"], "sku_exception_count": len(exceptions),
        "sku_exceptions": exceptions if detail else dict(list(exceptions.items())[:8]),
        "tasks": [{k: v for k, v in task.items() if k in ("task_id", "status", "preset", "progress",
                   "reason", "adoption", "video_id", "project_id", "image_batch_id")} for task in tasks],
        "reusable": [], "details": "draft.video_preparation",
    }
    if not adopt:
        result["recommended_adopt"] = False
    if action in {"source", "slideshow"}:
        result["recommended_preset"] = "auto"
    if action == "slideshow" and decision["status"] == "awaiting_selection":
        # 尚未登记时没有任务编号。先固定选材范围，再让主对话核对本次候选。
        result["reason"] = "先选曲并调用 draft_videos_prepare，不提前读图或填 image_ids。拿到 task_id 再一次核对图集并自主取景"
    for entry in _reusable(ctx, store, product, images):
        result["reusable"].append(entry)
        if not detail and len(result["reusable"]) == 3:
            break
    if detail:
        result["images"] = [{k: v for k, v in row.items() if k != "sha256"} for row in images]
    return result


def draft_video_preparation(ctx, request):
    data, error, _ = ctx.products.load_draft_content(request.draft_id, include_product_drafts=False)
    if error:
        raise ValueError(error["error"])
    return preparation_view(ctx, data["product"], data["draft"], detail=True)
