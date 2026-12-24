"""本机视频任务的登记与回传。业务端仅核对文件、持久化工程和入池。"""
from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import tempfile
import time

from pydantic import ValidationError

from erp_shared.video_contracts import (
    ATTENTION_STATES, FINAL_STATES, ReturnedAsset, ReturnedQuality,
)
from erp_web.stores.video_job_store import VideoJobStore, next_step
from . import video_exchange
from .video_completion import schedule_translation, settle
from .video_subtitles import apply_track, request_scan
from .video_container import validate_render_receipt, validate_returned_video
from .video_inputs import manual_job, new_job, stage_file
from .video_service import video_path
from .video_projects import receipt, save_project, try_reuse


def _wait(store, task_id, seconds):
    deadline = time.monotonic() + seconds
    while True:
        job = store.get(task_id)
        if job["status"] in ATTENTION_STATES or time.monotonic() >= deadline:
            return job
        time.sleep(0.12)


def manual_result(ctx, body: dict, kind: str, upload=None) -> dict:
    store = VideoJobStore(ctx.paths.data_dir)
    job = manual_job(ctx, store, body, kind, upload)
    # 旧客户端对短操作仍可直接取得入池结果。长任务与离线操作通过同一任务编号续读。
    try:
        if kind == "scan":
            request_scan(ctx, store, job, None)
        try_reuse(ctx, store, job)
        saved = store.create(job)
        if saved["task_id"] != job["task_id"] or saved["status"] in FINAL_STATES:
            shutil.rmtree(store.directory(job["task_id"]), ignore_errors=True)
        job = saved
    except BaseException:
        shutil.rmtree(store.directory(job["task_id"]), ignore_errors=True)
        raise
    if kind != "scan" and ctx.desktop_connections.has_video_device():
        job = _wait(store, job["task_id"], 8)
    if job["status"] in {"failed", "unknown", "cancelled"}:
        raise ValueError(job["reason"])
    result = {"ok": True, "task_id": job["task_id"], "task": receipt(job)}
    if job.get("video_id"):
        product = ctx.products.find_indexed_product(job["product_id"], include_drafts=False)
        result.update(video_id=job["video_id"], video_pool=product["source"]["video_pool"], updated_at=product["updated_at"])
    return result


def _checked_file_job(source: Path, name: str, step: str, consume):
    """归档恢复和音轨上传有各自的事务，必须等到桌面验证成功后才能提交。"""
    from erp_web.context import get_context
    ctx = get_context()
    if not ctx.desktop_connections.has_video_device():
        raise ValueError("请先在桌面客户端登录同一账号，再验证归档或音频文件")
    store = VideoJobStore(ctx.paths.data_dir)
    job = new_job(ctx, preset=step, step=step)
    task_id = job["task_id"]
    job["filename"] = name
    try:
        stage_file(store, job, "input", source)
        store.create(job)
        job = _wait(store, task_id, 180)
        if job["status"] != "completed":
            store.control(task_id, "cancel")
            raise ValueError(job.get("reason") or "等待桌面验证超时，请检查桌面连接")
        return consume(job, store.directory(task_id) / job["ticket"])
    finally:
        shutil.rmtree(store.directory(task_id), ignore_errors=True)


def normalize_uploaded_audio(source: Path, target: Path) -> float:
    def consume(job, folder):
        shutil.copyfile(folder / "audio", target)
        return job["duration"]
    return _checked_file_job(source, source.name, "audio", consume)


def inspect_archive_video(source: Path, poster: Path, filename: str) -> dict:
    def consume(job, folder):
        shutil.copyfile(folder / "poster", poster)
        return job["asset"]
    return _checked_file_job(source, filename, "inspect", consume)


def _save_files(ctx, folder: Path, digest: str):
    root = ctx.paths.data_dir / "videos"
    destination = video_path(root, digest)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        for key in ("poster", "movie"):
            staged = Path(tmp) / key
            shutil.copyfile(folder / key, staged)
            os.replace(staged, video_path(root, digest, poster=key == "poster"))


def _accept_video(ctx, store, job, folder, result):
    asset = ReturnedAsset.model_validate(result["asset"]).model_dump()
    if any(c in asset["filename"] for c in ("/", "\\", "\0")):
        raise ValueError("视频文件名不合法")
    check = ReturnedQuality.model_validate(result["quality"])
    quality = check.model_dump(exclude_unset=True)
    if job["step"] != "render" and not check.passed:
        raise ValueError("桌面原片校验未通过")
    index = validate_returned_video(folder / "movie", folder / "poster", asset, quality)
    if job["step"] == "inspect":
        if asset["id"] != job["inputs"][0]["sha256"]:
            raise ValueError("归档验证不能替换原文件")
        job.update(status="completed", asset=asset)
        return
    product = ctx.products.find_indexed_product(job["product_id"], include_drafts=False)
    if not product:
        raise ValueError("商品已不存在，未写入视频")
    if url := job.get("origin_url"):
        if any(row.get("url") == url for row in product["source"].get("source_videos", [])):
            asset["source_url"] = url
        elif job["step"] == "normalize":
            raise ValueError("视频来源已移出当前商品")
    if job["step"] == "normalize":
        asset["kind"] = "original"
        _save_files(ctx, folder, asset["id"])
        ctx.products.update_video_pool(job["product_id"], asset=asset)
        job.update(source_id=asset["id"], source_ref=asset["id"], filename=asset["filename"],
                   timeline={key: asset[key] for key in ("width", "height", "fps", "duration")})
        if job["options"].get("audio_mode", "keep") != "keep" or job["preset"] in ("clean", "translate"):
            stage_file(store, job, "input", folder / "movie", asset["id"])
            if job["preset"] in ("clean", "translate"):
                request_scan(ctx, store, job, None)
            else:
                next_step(job, "render")
            return
        job.update(status="completed", video_id=asset["id"])
        return
    source = store.directory(job["task_id"]) / "input" if job.get("source_id") else None
    validate_render_receipt(job, index, check, source)
    _save_files(ctx, folder, asset["id"])
    project_id = save_project(store, job, quality, asset["id"])
    asset.update(kind="derived", project_id=project_id)
    if job.get("source_id"):
        asset["source_id"] = job["source_id"]
    ctx.products.update_video_pool(job["product_id"], asset=asset)
    job.update(status="completed" if quality["passed"] else "review", video_id=asset["id"],
               review_points=quality.get("review_points", []), reason=quality.get("reason", ""))


def finish_step(ctx, store, job, *, translate=None):
    """从已落盘回执完成入池，断线时不重放媒体计算。"""
    previous = dict(job)
    result = job.pop("pending_result")
    if failure := job.pop("pending_error", ""):
        job.update(status="failed", reason=failure)
        return settle(ctx, store, previous, job)
    ticket, step = job["ticket"], job["step"]
    try:
        folder = video_exchange.verify_files(store, job, result)
        if step == "audio":
            duration = result["duration"]
            if not math.isfinite(duration) or not 1 <= duration <= 600:
                raise ValueError("音乐时长不合规")
            with (folder / "audio").open("rb") as stream:
                header = stream.read(3)
            if not (header == b"ID3" or (len(header) == 3 and header[0] == 255 and header[1] & 0xe0 == 0xe0)):
                raise ValueError("音乐回传格式异常")
            job.update(status="completed", duration=duration)
        elif step == "preview":
            video_exchange.accept_previews(job, folder, result)
        elif step == "ocr":
            apply_track(ctx, store, job, result["ocr"], None)
        else:
            _accept_video(ctx, store, job, folder, result)
        try_reuse(ctx, store, job)
        job["steps"].append({"step": step, "ticket": ticket, "files": result.get("files", []),
                             "quality": result.get("quality", {})})
    except ValidationError:
        job.update(status="failed", reason="桌面回执格式或质检记录不完整，请检查本机版本及素材")
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "桌面文件或回执校验失败，请检查素材"
        job.update(status="failed", reason=reason[:300])
    return settle(ctx, store, previous, job, translate=translate)


def report(ctx, store, body, *, translate=None):
    owner = video_exchange.identity(ctx)
    task_id = body["task_id"]
    with store.edit(task_id) as job:
        if job.get("device") == owner[0] and (job["status"] in FINAL_STATES or
                any(row["ticket"] == body["ticket"] for row in job.get("steps", []))):
            return {"ok": True, "accepted": False, "status": job["status"]}
        video_exchange.authorize(job, body, owner)
        if not body["ok"]:
            reason = str(body.get("error") or "桌面处理失败")[:300]
            if body.get("outcome_unknown"):
                job.update(status="unknown", reason=reason)
            else:
                # 同成功回执一样先落盘，重启时可继续保存已完成的字幕工程。
                job.update(status="finalizing", pending_result={}, pending_error=reason)
        else:
            if not job["started"]:
                raise ValueError("本机尚未开始处理")
            job.update(status="finalizing", pending_result=body["result"])
    if job["status"] == "finalizing":
        job = finish_step(ctx, store, job, translate=translate)
    return {"ok": True, "accepted": True, "status": job["status"]}


def control_task(ctx, body, *, translate=None):
    store = VideoJobStore(ctx.paths.data_dir)
    job = store.get(body["task_id"])
    if not job or not job["product_id"] or job["product_id"] != body["product_id"]:
        raise ValueError("任务不属于当前商品")
    was_paused = job["status"] == "paused"
    job = store.control(job["task_id"], body["action"])
    if was_paused and body["action"] == "resume":
        if job.get("adoption_pending"):
            job = settle(ctx, store, job, {**job, "status": "completed"})
        else:
            schedule_translation(ctx, store, job, translate)
    if job["status"] == "cancelled":
        shutil.rmtree(store.directory(job["task_id"]), ignore_errors=True)
    return receipt(job)
