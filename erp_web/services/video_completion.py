"""视频任务状态提交。模型调用只由明确的提交、继续或桌面回执触发。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import logging
import shutil

from erp_shared.video_contracts import FINAL_STATES
from erp_web.release_guard import release_guard
from .video_projects import adopt_result, save_project, try_reuse
from .video_subtitles import apply_track

logger = logging.getLogger(__name__)
_translation_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-translation")


def clean_job(store, job):
    if job["status"] in FINAL_STATES and job["step"] not in ("inspect", "audio"):
        shutil.rmtree(store.directory(job["task_id"]), ignore_errors=True)


def _translate(ctx, store, task_id, translate):
    previous = store.get(task_id)
    if not previous or previous["status"] != "translating":
        return
    job = dict(previous)
    try:
        apply_track(ctx, store, job, job["ocr"], translate)
        try_reuse(ctx, store, job)
    except Exception:
        logger.exception("字幕翻译回执处理失败")
        job.update(status="review", reason="翻译结果无法排版，请核对后继续编辑")
    settle(ctx, store, previous, job)


def schedule_translation(ctx, store, job, translate):
    if job["status"] == "translating" and translate:
        release_guard.submit("后台工具", _translation_workers.submit, copy_context().run,
                             _translate, ctx, store, job["task_id"], translate)


def settle(ctx, store, previous, job, *, translate=None, join=False):
    """先持久化已经核实的成片，再独立完成草稿合并。可由同一回执恢复。"""
    retain_track = job["status"] == "review" or (job["status"] == "failed" and job["step"] == "render")
    if retain_track and job.get("ocr") and not job.get("project_id"):
        save_project(store, job, {"passed": False, "reason": job.get("reason", ""),
                                  "review_points": job.get("review_points", [])})
    if job.get("video_id"):
        job["adoption"] = "pool_only"
        if job.get("adopt") and job["status"] == "completed":
            if not previous.get("adoption_pending"):
                previous = store.transition(previous, {**job, "adoption_pending": True, "status": "finalizing"})
                if previous["status"] != "finalizing" or not previous.get("adoption_pending"):
                    clean_job(store, previous)
                    return previous
            job.pop("adoption_pending", None)
            adopt_result(ctx, job)
    if job["status"] in FINAL_STATES:
        job["progress"] = 100
    result = store.transition(previous, job, join=join)
    if result is job:
        schedule_translation(ctx, store, result, translate)
    clean_job(store, result)
    return result
