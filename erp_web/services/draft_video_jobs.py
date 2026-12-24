"""视频批量登记、补充选材和依赖核对。扫描只处理已经存在的业务事实。"""
from __future__ import annotations

import logging
from uuid import uuid4

from erp_shared.video_contracts import ENGINE_VERSION, FINAL_STATES, DraftVideoItem, fingerprint
from erp_web.product_model.video_preparation import selection_snapshot
from erp_web.stores.video_job_store import VideoJobStore
from .video_completion import settle
from .video_inputs import image_render_inputs, new_job
from .video_jobs import finish_step
from .video_image_batch import batch_material, verify_batch_images
from .video_production import configure_job, evaluate_material, prepare_slides
from .video_projects import receipt, try_reuse
from .video_subtitles import translation_version

logger = logging.getLogger(__name__)


def _load(ctx, draft_id):
    data, error, _ = ctx.products.load_draft_content(draft_id, include_product_drafts=False)
    if error:
        raise ValueError(error["error"])
    return data["product"], data["draft"]


def _continued_item(job, item, draft):
    if selection_snapshot(draft) != job["baseline"]:
        raise ValueError("等待选材期间草稿范围或选片发生变化，请核对后重新制作")
    original = job["item"]
    fields = item.model_dump(exclude_unset=True, exclude={"task_id", "image_ids", "image_crops", "source_ref", "preset"})
    if any(original.get(k) != v for k, v in fields.items()):
        raise ValueError("补充选择不能更改原任务参数")
    changes = {}
    if item.source_ref:
        if item.source_ref not in {c.get("ref") for c in job["candidates"]}:
            raise ValueError("请从本任务候选源片中选择")
        changes.update(source_ref=item.source_ref, image_batch_id=None)
    elif item.image_ids:
        images = {c["id"] for c in job["candidates"] if c.get("id") and c.get("available", True)}
        if images and not set(item.image_ids).issubset(images):
            raise ValueError("不能使用本次候选之外的图片")
        if not images and original["preset"] != "auto":
            raise ValueError("已要求处理源片，请从候选源片中选择")
        changes.update(image_ids=item.image_ids, image_crops=item.image_crops, image_batch_id=None, preset="slideshow")
    elif item.preset == "slideshow" and original["preset"] == "auto" and job["preset"] != "slideshow":
        changes["preset"] = "slideshow"
    else:
        raise ValueError("请带原任务编号和选择的素材继续")
    if item.preset not in ("auto", original["preset"], changes.get("preset")):
        raise ValueError("不能修改原任务的制作模式")
    return DraftVideoItem.model_validate({**original, **changes})


def _plan(ctx, store, item, operation):
    previous = store.get(item.task_id) if item.task_id else store.get(operation=operation)
    if previous:
        if previous["draft_id"] != item.draft_id:
            raise ValueError("视频任务不属于当前草稿")
        if not item.task_id or previous["status"] != "awaiting_selection" or operation in previous.get("decisions", []):
            return receipt(previous)
    elif item.task_id:
        raise ValueError("当前账号下不存在此视频任务")
    product, draft = _load(ctx, item.draft_id)
    if previous:
        item = _continued_item(previous, item, draft)
        if item.image_ids and previous.get("image_batch_id"):
            verify_batch_images(ctx, product, draft, previous["image_batch_id"], item.image_ids)
    reason = ctx.products.video_preparation_block(product, draft, adopt=item.adopt)
    choice = {"status": "skipped", "reason": reason} if reason else evaluate_material(ctx, product, draft, item)
    return previous, item, product, draft, choice, operation


def _work_key(ctx, job):
    # 采用和草稿范围不改变媒体。按首次固定的素材内容和参数合并同商品的并行制作。
    options = {k: v for k, v in job["options"].items() if k not in {"image_ids", "bgm_id", "masks", "subtitles", "crop"}}
    language = job.get("target_language")
    return fingerprint([ENGINE_VERSION, job["preset"], job.get("source_ref"), job.get("expected_digest"),
                        image_render_inputs(job), job.get("erase_mode"), language,
                        translation_version(ctx) if language else None, options, job.get("bgm_digest")])


def _commit(ctx, store, previous, job, translate=None):
    if job["status"] in {"waiting_desktop", "translating"} and job["step"] != "preview":
        job["work_key"] = _work_key(ctx, job)
    return settle(ctx, store, previous, job, translate=translate, join=True)


def _register(ctx, store, plan, translate):
    previous, item, product, draft, choice, operation = plan
    if previous:
        changed = {**previous, "status": "registering", "ticket": uuid4().hex,
                   "decisions": [*previous.get("decisions", []), operation]}
        saved = store.transition(previous, changed)
        if saved is not changed:
            return receipt(saved)
    else:
        initial = new_job(ctx, product_id=product["product_id"], draft_id=item.draft_id,
                          operation=operation, preset=item.preset)
        initial.update(status="registering", item=item.model_dump(exclude_none=True), baseline=selection_snapshot(draft))
        saved = store.create(initial)
        if saved["task_id"] != initial["task_id"]:
            return receipt(saved)
    job = {**saved, "inputs": [], "progress": 0}
    job.pop("source_urls", None)
    if expected := job.get("preview_digests", {}).get(item.source_ref):
        job["expected_digest"] = expected
    try:
        configure_job(ctx, store, job, product, draft, item, choice, translate=None)
    except (ValueError, OSError, KeyError) as exc:
        job.update(status="failed", reason=str(exc)[:300] if isinstance(exc, ValueError) else "指定素材读取失败")
    return receipt(_commit(ctx, store, saved, job, translate))


def prepare_videos(ctx, items: list[DraftVideoItem], *, operation_key: str, translate=None):
    """先校验全部项目。每项固定幂等标识，失败不改变其他回执的次序。"""
    store = VideoJobStore(ctx.paths.data_dir)
    plans = []
    request_id = operation_key or uuid4().hex
    for index, item in enumerate(items):
        operation = fingerprint(["draft_videos_prepare", request_id, index, item.draft_id])
        try:
            plans.append(_plan(ctx, store, item, operation))
        except ValueError as exc:
            plans.append({"draft_id": item.draft_id, "status": "failed", "reason": str(exc)[:300]})
    return [plan if isinstance(plan, dict) else _register(ctx, store, plan, translate) for plan in plans]


def _images_ready(ctx, store, previous):
    if previous.get("awaiting_apply"):
        # 手动采用整套共用页后继续原任务。缺页不能因其他草稿写入而补齐。
        current = ctx.products.draft_record(previous["draft_id"])
        if not current:
            raise ValueError("草稿已删除")
        chosen = {row["asset_id"] for row in current.get("images", [])}
        if not all(row["id"] in chosen for row in previous["candidates"]):
            return
    product, draft = _load(ctx, previous["draft_id"])
    if selection_snapshot(draft) != previous["baseline"]:
        raise ValueError("等待套图期间草稿选片或所选 SKU 已变化，请核对")
    choice = batch_material(ctx, product, draft, previous["image_batch_id"])
    if choice["status"] == "waiting_images":
        return
    job = {**previous, "awaiting_apply": False, "candidates": [], **choice, "reason": choice.get("reason", "")}
    if choice["status"] == "waiting_desktop":
        claim = {**previous, "status": "registering", "ticket": uuid4().hex}
        if store.transition(previous, claim) is not claim:
            return
        previous = claim
        try:
            prepare_slides(ctx, store, job, product, choice["image_ids"])
        except (ValueError, OSError) as exc:
            job.update(status="review", reason=str(exc) if isinstance(exc, ValueError) else "套图文件不可用")
    _commit(ctx, store, previous, job)


def _shared_result(ctx, store, previous):
    leader = store.get(previous["leader_id"])
    if not leader or leader["product_id"] != previous["product_id"] or leader.get("work_key") != previous["work_key"]:
        raise ValueError("原任务已不可用，请核对")
    if leader["status"] not in FINAL_STATES:
        return
    job = dict(previous)
    for key in ("source_ref", "source_id", "timeline", "recognized_count", "processed_count", "target_language",
                "translations", "ocr", "verify_original", "review_points", "reason", "status", "step",
                "project_id", "video_id"):
        if key in leader:
            job[key] = leader[key]
    job.update(reused=True, reason=leader.get("reason", ""))
    if leader.get("video_id") and leader.get("adoption") == "conflict":
        job.update(status="completed", reason="")
    if leader.get("video_id") and job["status"] == "completed" and job["step"] == "render":
        if not job.get("images"):
            job["options"] = {**leader["options"], **job["options"]}
        job.update(status="waiting_desktop")
        if not try_reuse(ctx, store, job):
            raise ValueError("共享成片或工程已变化，未重新渲染")
    settle(ctx, store, previous, job)


def scan_video_jobs(ctx, *, startup=False):
    """扫描不调用模型。重启时核对已收齐的回执，已下发的步骤仍等待原设备确认。"""
    store = VideoJobStore(ctx.paths.data_dir)
    if startup:
        for previous in store.pending("finalizing", "translating", "registering"):
            if previous.get("pending_result") is not None:
                finish_step(ctx, store, dict(previous))
            elif previous.get("adoption_pending"):
                settle(ctx, store, previous, {**previous, "status": "completed"})
            else:
                settle(ctx, store, previous, {**previous, "status": "review", "reason": "登记或翻译被中断，请核对后继续"})
        for previous in store.pending("translating"):
            settle(ctx, store, previous, {**previous, "status": "review", "reason": "翻译尚未确认，请核对后继续"})
    for previous in store.pending("waiting_images", "waiting_result", include_awaiting_apply=True):
        try:
            if previous["status"] != "waiting_result":
                _images_ready(ctx, store, previous)
            else:
                _shared_result(ctx, store, previous)
        except (ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "无法核对素材，请检查文件"
            settle(ctx, store, previous, {**previous, "status": "review", "reason": reason[:300]})
