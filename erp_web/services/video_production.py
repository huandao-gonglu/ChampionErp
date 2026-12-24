"""把一次选材决策展开为可核对的桌面步骤。仅绑定当前商品的素材。"""
from __future__ import annotations

from erp_shared.video_contracts import DraftVideoItem
from erp_web.product_model.video_model import normalize_source_videos
from erp_web.product_model.video_preparation import (
    choose_material, language_code, selection_snapshot, source_reference,
)
from erp_web.stores.video_job_store import next_step
from .video_image_batch import batch_material
from .video_inputs import bind_pool_video, normalized_options, stage_file, stage_images, stage_music
from .video_projects import save_project, try_reuse
from .video_service import video_path
from .video_subtitles import request_scan


def evaluate_material(ctx, product, draft, item):
    choice = choose_material(product, draft, item)
    if choice["status"] == "waiting_images":
        choice.update(batch_material(ctx, product, draft, item.image_batch_id))
    if choice["status"] != "skipped" and item.effective_audio() in {"replace_bgm", "mix_bgm"} and not item.bgm_id:
        raise ValueError("未指定配乐，请先从 video.bgm_library 选择曲目")
    return choice


def _remote_sources(product):
    return {source_reference(item["url"]): item for item in normalize_source_videos(
        product["source"].get("source_videos"))}


def _prepare_preview(ctx, store, job, product):
    rows = job["candidates"]
    if len(rows) > 20:
        job.update(reason="源片候选超过 20 个，请先按标题缩小范围")
        return
    remote = _remote_sources(product)
    urls = []
    for index, entry in enumerate(rows):
        key = entry["ref"]
        if entry["in_pool"]:
            stage_file(store, job, f"source_{index}", video_path(ctx.paths.data_dir / "videos", key), key)
            urls.append("")
        else:
            urls.append(remote[key]["url"])
    job.update(source_urls=urls, selection_reason="多个源片，先抽取带时间点的缩略图", reason="")
    next_step(job, "preview")


def prepare_slides(ctx, store, job, product, ids):
    stage_images(ctx, store, job, product, ids)
    next_step(job, "render")
    try_reuse(ctx, store, job)


def configure_job(ctx, store, job, product, draft, item: DraftVideoItem, choice, *, translate):
    job.update(item=item.model_dump(exclude_none=True), baseline=selection_snapshot(draft), adopt=item.adopt,
               status=choice["status"], preset=choice.get("preset", item.preset),
               selection_reason=choice.get("selection_reason", ""), reason=choice.get("reason", ""),
               candidates=choice.get("candidates", []))
    if job["status"] in {"skipped", "review"}:
        return
    slides = job["preset"] == "slideshow"
    options = {**job["item"], "audio_mode": item.effective_audio()}
    job["options"] = normalized_options(options, slides=slides)
    if item.image_batch_id and slides:
        job["image_batch_id"] = item.image_batch_id
    job["awaiting_apply"] = choice.get("awaiting_apply", False)
    stage_music(ctx, store, job)
    if job["status"] == "awaiting_selection":
        if not slides and job["candidates"]:
            _prepare_preview(ctx, store, job, product)
        return
    if job["status"] == "waiting_images":
        return
    if slides:
        prepare_slides(ctx, store, job, product, choice["image_ids"])
        return
    key = choice["source_ref"]
    job.update(source_ref=key, erase_mode=item.erase_mode or "inpaint")
    if job["preset"] == "translate":
        job["target_language"] = language_code(item.target_language or draft.get("language")
                                               or ("ru" if draft["platform"] == "yandex" else ""))
        if not job["target_language"]:
            raise ValueError("草稿未设置目标语言，请指定翻译语言")
    if key.startswith("src_"):
        source = _remote_sources(product)[key]
        job.update(origin_url=source["url"], source_url=source["url"], filename=source.get("title") or "采集视频.mp4")
        next_step(job, "normalize")
        return
    bind_pool_video(ctx, store, job, product, key)
    if job["preset"] == "original":
        job.update(status="completed", video_id=key, progress=100, reused=True)
        return
    if job["preset"] in ("clean", "translate"):
        request_scan(ctx, store, job, translate)
        if job["status"] == "review":
            save_project(store, job, {"passed": False, "review_points": job["review_points"]})
    else:
        next_step(job, "render")
    try_reuse(ctx, store, job)
