"""工程以账号、商品和内容摘要为边界，读取和复用前重新确认可用素材。"""
from __future__ import annotations

from pathlib import Path

from erp_shared.video_contracts import ENGINE_VERSION, VideoProject, VideoReceipt, fingerprint
from erp_web.stores.video_job_store import ACTIVE_STEPS, VideoJobStore
from .image_source import source_image_path
from .video_bgm_service import resolve_bgm_path
from .video_container import digest_of
from .video_image_batch import verify_batch_images
from .video_inputs import render_key
from .video_service import video_path


def receipt(job: dict, *, online: set[str] | None = None) -> dict:
    fields = {key: job[key] for key in VideoReceipt.model_fields if key in job}
    fields.update(bgm_id=job.get("options", {}).get("bgm_id", ""), image_count=len(job.get("images", [])))
    # 只投影等待原因，保留原领取凭据和已开始标记，重连后先核对本机结果。
    if (online is not None and job.get("device") and job["device"] not in online
            and (job["status"] in ACTIVE_STEPS.values() or job["status"] == "waiting_desktop")):
        fields.update(status="waiting_desktop", reason="原设备已离线，等待原设备重连并核对进度")
    if "candidates" in fields:
        fields["candidates"] = [{k: v for k, v in row.items() if k not in ("preview", "sha256")}
                                for row in fields["candidates"]]
    return VideoReceipt.model_validate(fields).model_dump(exclude_defaults=True)


def save_project(store, job, quality, output_id=""):
    project = VideoProject(
        product_id=job["product_id"], preset=job["preset"], source_id=job.get("source_id", ""),
        images=job.get("images", []), options=job["options"], timeline=job.get("timeline", {}),
        bgm_digest=job.get("bgm_digest", ""), ocr=job.get("ocr", {}), corrections=job.get("corrections", []),
        translations=job.get("translations", []), quality=quality, output_id=output_id, parent_id=job.get("parent_id", ""),
        target_language=job.get("target_language", ""), roi=job.get("roi"),
    )
    key = render_key(job) if output_id and quality.get("passed") else ""
    job["project_id"] = store.save_project(project, key)
    return job["project_id"]


def _matches(path: Path | None, digest):
    return bool(path and path.is_file() and digest_of(path) == digest)


def _pool_asset(ctx, product, key):
    row = next((item for item in product["source"].get("video_pool", []) if item["id"] == key), None)
    root = ctx.paths.data_dir / "videos"
    if row and _matches(video_path(root, key), key) and video_path(root, key, poster=True).is_file():
        return row
    return None


def reusable_quality(project: dict) -> bool:
    """旧工程仍可重开，但没有运镜检查记录的动态图集需要重新渲染。"""
    quality = project["quality"]
    if project["engine_version"] != ENGINE_VERSION or not quality.get("passed"):
        return False
    if project["images"] and project["options"].get("motion") != "static":
        return len(quality.get("motion_jitter", [])) == len(project["images"])
    return True


def try_reuse(ctx, store, job):
    # 输入和音乐已经按当前账号、商品重新授权并校验摘要。只复用同一商品下仍有成片的合格工程。
    if job["step"] != "render" or job["status"] != "waiting_desktop":
        return False
    previous = store.project(job["product_id"], cache_key=render_key(job))
    if not previous:
        return False
    project_id, project = previous
    if not reusable_quality(project):
        return False
    product = ctx.products.find_indexed_product(job["product_id"], include_drafts=False)
    if not product or not _pool_asset(ctx, product, project["output_id"]):
        return False
    job.update(status="completed", video_id=project["output_id"], progress=100, reused=True)
    if (job.get("images", []) == project["images"] and job.get("options") == project["options"]
            and job.get("corrections", []) == project["corrections"] and not job.get("parent_id")):
        job["project_id"] = project_id
    else:
        save_project(store, job, project["quality"], project["output_id"])
    return True


def dependencies(ctx, product, project):
    source = _pool_asset(ctx, product, project["source_id"]) if project.get("source_id") else None
    pool = {row["id"]: row for row in product["source"].get("image_pool", [])}
    missing = []
    for position, row in enumerate(project.get("images", []), 1):
        item = pool.get(row["id"])
        if not item:
            missing.append(position)
            continue
        local = source_image_path(ctx.paths.app_dir, item)
        if ((local and local.is_file() and not _matches(local, row["sha256"]))
                or (item.get("content_sha256") and item["content_sha256"] != row["sha256"])
                or (not (local and local.is_file()) and not (item.get("url") or item.get("source_url")))):
            missing.append(position)
    missing_music = False
    if music := project["options"].get("bgm_id"):
        try:
            path, _ = resolve_bgm_path(ctx.paths.data_dir / "video_bgm", music,
                                       shared_root=ctx.shared_paths.data_dir / "video_bgm_builtin")
            missing_music = not _matches(path, project["bgm_digest"])
        except (OSError, ValueError):
            missing_music = True
    return source, missing, missing_music


def adopt_result(ctx, job):
    """耗时的摘要检查先在锁外完成，最终合并由 ProductStore 再读一次。"""
    try:
        product = ctx.products.find_indexed_product(job["product_id"], include_drafts=False)
        if not product or not _pool_asset(ctx, product, job["video_id"]):
            raise ValueError("成片缺失或内容已变化")
        source, missing, missing_music = dependencies(ctx, product, job)
        if job.get("source_id") and not source:
            raise ValueError("原片已缺失或发生变化")
        if missing:
            raise ValueError("以下位置的图片已缺失或发生变化 " + "、".join(map(str, missing)))
        if missing_music:
            raise ValueError("所选配乐已缺失或发生变化")
        batch_id = job.get("image_batch_id", "")
        if batch_id:
            draft = ctx.products.draft_record(job["draft_id"])
            if not draft:
                raise ValueError("草稿已删除")
            verify_batch_images(ctx, product, draft, batch_id, [row["id"] for row in job["images"]])
        targets = ctx.products.adopt_draft_video(
            job["draft_id"], baseline=job["baseline"], video_id=job["video_id"],
            source_id=job.get("source_id", ""), images=job.get("images"),
            require_applied=bool(batch_id and not job["item"].get("image_ids")))
    except (ValueError, OSError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "无法核对素材"
        job.update(status="review", adoption="conflict", reason=f"{reason}，未自动采用")
    else:
        job.update(status="completed", adoption="adopted", adopted_sku_ids=targets)


def project_view(ctx, request):
    store = VideoJobStore(ctx.paths.data_dir)
    record = store.project(request.product_id, key=request.project_id)
    product = ctx.products.find_indexed_product(request.product_id, include_drafts=False)
    if not record or not product:
        raise ValueError("当前商品没有此视频工程")
    key, project = record
    source, missing, missing_music = dependencies(ctx, product, project)
    return {"ok": True, "project_id": key, "project": project, "source": source,
            "missing_images": missing, "missing_music": missing_music}


def task_view(ctx, request):
    store = VideoJobStore(ctx.paths.data_dir)
    product = ctx.products.find_indexed_product(request.product_id, include_drafts=False)
    if not product:
        raise ValueError("未找到该商品")
    if request.task_id:
        job = store.get(request.task_id)
        if not job or job["product_id"] != request.product_id or (request.draft_id and job["draft_id"] != request.draft_id):
            raise ValueError("任务不属于当前商品或草稿")
        jobs = [job]
    else:
        jobs = store.list_jobs(product_id=request.product_id, draft_id=request.draft_id,
                               offset=request.offset, limit=request.limit + 1)
    online = ctx.desktop_connections.video_devices()
    rows = [{**receipt(job, online=online), "updated": job["updated"], "pause_after_step": job.get("pause_after_step", False),
             "source_name": job.get("filename", ""), "bgm_name": job.get("bgm_name", "")}
            for job in jobs[:request.limit]]
    result = {"ok": True, "items": rows, "more": len(jobs) > request.limit,
              "connected": bool(online)}
    if request.task_id and jobs[0]["preset"] == "scan":
        result["ocr"] = jobs[0].get("ocr")
    pool = product["source"].get("video_pool", [])
    if not request.task_id:
        # 短任务可能在两次读取之间完成，分页也可能看不到它。仅当素材变化时附带最新视频池。
        result["pool_revision"] = fingerprint(pool)
        if request.pool_revision and request.pool_revision != result["pool_revision"]:
            result["pool_update"] = {"video_pool": pool, "updated_at": product["updated_at"]}
    elif jobs[0].get("video_id"):
        result.update(video_id=jobs[0]["video_id"], video_pool=pool, updated_at=product["updated_at"])
    return result


def slide_candidates(ctx, product, draft_id, task_id, requested):
    """只将当前草稿、当前任务仍可用的候选交给商品识图。"""
    from erp_web.product_model.video_preparation import available_images, selection_snapshot

    job = VideoJobStore(ctx.paths.data_dir).get(task_id)
    draft = ctx.products.draft_record(draft_id)
    if (not job or job["status"] != "awaiting_selection" or job["preset"] != "slideshow"
            or job["product_id"] != product["product_id"] or job["draft_id"] != draft_id
            or not draft or draft.get("product_id") != product["product_id"]
            or selection_snapshot(draft) != job["baseline"]):
        raise ValueError("当前草稿没有匹配的待选图集任务，或选片范围已变化")
    allowed = {row["id"] for row in available_images(product, draft)}
    ids = [row["id"] for row in job["candidates"] if row.get("available", True) and row.get("id") in allowed]
    if not ids or not set(requested).issubset(ids):
        raise ValueError("图集候选已变化或不属于本次任务")
    return (requested or ids), draft


def read_previews(ctx, product, draft_id, task_id, refs):
    """只接收当前商品仍授权、正在等待选择的候选。封面摘要来自前一桌面步骤。"""
    from erp_web.product_model.video_preparation import source_candidates

    store = VideoJobStore(ctx.paths.data_dir)
    job = store.get(task_id)
    draft = ctx.products.draft_record(draft_id)
    if (not job or job["product_id"] != product["product_id"] or job["draft_id"] != draft_id
            or not draft or draft.get("product_id") != product["product_id"] or job["status"] != "awaiting_selection"
            or not job.get("preview_ticket")):
        raise ValueError("未找到当前草稿待选的视频缩略图")
    candidates = {row["ref"]: row["preview"] for row in job["candidates"] if row.get("preview")}
    allowed = {source["ref"] for source in source_candidates(product)}
    files = {file["name"]: file for step in job["steps"] if step["ticket"] == job["preview_ticket"]
             for file in step["files"]}
    for ref in refs:
        if ref not in candidates or ref not in allowed:
            raise ValueError("视频候选已变化，请核对当前商品来源")
        name = candidates[ref]
        path = store.directory(task_id) / job["preview_ticket"] / name
        if name not in files or not _matches(path, files[name]["sha256"]):
            raise ValueError("缩略图缺失或内容已变化")
        yield path.read_bytes()
