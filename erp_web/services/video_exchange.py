"""桌面媒体的任务级分片传输。请求不接受文件路径、下载目标或设备编号。"""
from __future__ import annotations

from threading import Lock

from PIL import Image

from erp_shared.video_contracts import CHUNK_BYTES, MAX_BGM_BYTES, MAX_VIDEO_BYTES, MediaFile, PreviewInfo
from erp_web.stores.video_job_store import ACTIVE_STEPS, VideoJobStore
from .desktop_connection_service import current_desktop_connection
from .video_container import digest_of
from .video_subtitles import scan_options, trusted_segments

_upload_locks = [Lock() for _ in range(32)]


def identity(ctx):
    return ctx.desktop_connections.video_identity(current_desktop_connection())


def claim(ctx, store: VideoJobStore, lane: str) -> dict | None:
    device, connection, live = identity(ctx)
    job = store.claim(device, connection, lane, live)
    if not job:
        return None
    step = job["step"]
    params = {key: job[key] for key in ("task_id", "ticket", "filename", "bgm_name", "options")
              if key in job}
    if step in ("normalize", "preview"):
        params.update({key: job[key] for key in ("source_url", "source_urls") if key in job})
    if step == "normalize":
        params["options"] = {"audio_mode": "keep", "expected_digest": job.get("expected_digest", "")}
    if step == "ocr":
        params["options"] = {"scan": scan_options(job)}
    if step == "render" and job.get("verify_original"):
        params["options"] = {**job["options"], "scan": scan_options(job), "verify": trusted_segments(job)}
    params["inputs"] = [item for item in job["inputs"] if step == "render" or item["name"] != "bgm"]
    return {"operation": "video." + step, "params": params, "recover": job["started"]}


def authorize(job: dict | None, body: dict, owner: tuple, *, active=True) -> None:
    if not job or job.get("device") != owner[0] or job.get("connection") != owner[1] or job["ticket"] != body["ticket"]:
        raise ValueError("视频步骤不属于当前设备或已经结束")
    if active and job["status"] not in ACTIVE_STEPS.values():
        raise ValueError("该步骤已结束，不能收发视频文件")


def progress(ctx, store: VideoJobStore, body: dict) -> dict:
    owner = identity(ctx)
    with store.edit(body["task_id"]) as job:
        authorize(job, body, owner, active=False)
        active = job["status"] in ACTIVE_STEPS.values()
        if active:
            if body.get("start"):
                if job["started"]:
                    raise ValueError("本机已开始制作，请先核对本地回执")
                job["started"] = True
            job["progress"] = max(job["progress"], min(body.get("progress", 0), 99))
        return {"ok": True, "active": active, "status": job["status"]}


def read_chunk(ctx, store: VideoJobStore, body: dict) -> bytes:
    job = store.get(body["task_id"])
    authorize(job, body, identity(ctx))
    name, offset = body["name"], body["offset"]
    manifest = next((item for item in job["inputs"] if item["name"] == name), None)
    if not manifest or not 0 <= offset < manifest["size"] or offset % CHUNK_BYTES:
        raise ValueError("视频输入引用或分片位置无效")
    with (store.directory(job["task_id"]) / name).open("rb") as stream:
        stream.seek(offset)
        return stream.read(min(CHUNK_BYTES, manifest["size"] - offset))


def output_limits(job: dict) -> dict[str, int]:
    if job["step"] == "audio":
        return {"audio": MAX_BGM_BYTES}
    if job["step"] == "preview":
        return {f"preview_{i}": 2_000_000 for i in range(len(job["candidates"]))}
    if job["step"] == "ocr":
        return {}
    return {"movie": MAX_VIDEO_BYTES, "poster": 2_000_000}


def write_chunk(ctx, store: VideoJobStore, body: dict) -> dict:
    name, offset, size, data = body["name"], body["offset"], body["size"], body["chunk"]
    owner = identity(ctx)
    job = store.get(body["task_id"])
    authorize(job, body, owner)
    if (not job["started"] or not 0 < size <= output_limits(job).get(name, 0) or not 0 <= offset < size
            or offset % CHUNK_BYTES or len(data) != min(CHUNK_BYTES, size - offset)):
        raise ValueError("视频回传文件或分片不符合当前步骤")
    folder = store.directory(job["task_id"]) / job["ticket"]
    with _upload_locks[int(job["task_id"][:2], 16) % len(_upload_locks)]:
        authorize(store.get(job["task_id"]), body, owner)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / name).open("a+b") as stream:
            if stream.tell() == offset:
                stream.write(data)
            elif stream.tell() >= offset + len(data):
                stream.seek(offset)
                if stream.read(len(data)) != data:
                    raise ValueError("已接收的分片与本次内容不一致")
            else:
                raise ValueError("视频分片不连续")
    return {"ok": True, "offset": offset + len(data)}


def verify_files(store: VideoJobStore, job: dict, result: dict):
    expected = output_limits(job)
    files = [MediaFile.model_validate(entry) for entry in result.get("files", [])]
    if {file.name for file in files} != expected.keys() or len(files) != len(expected):
        raise ValueError("视频回传文件清单不完整")
    directory = store.directory(job["task_id"]) / job["ticket"]
    for file in files:
        path = directory / file.name
        if (not path.is_file() or path.stat().st_size != file.size or file.size > expected[file.name]
                or digest_of(path) != file.sha256):
            raise ValueError("回传文件大小或摘要与本机结果不符")
    return directory


def accept_previews(job, folder, result):
    rows = [PreviewInfo.model_validate(row) for row in result["previews"]]
    if len(rows) != len(job["candidates"]):
        raise ValueError("候选预览不完整")
    seen = set()
    candidates, digests = [], {}
    for index, (info, row) in enumerate(zip(rows, job["candidates"], strict=True)):
        if (info.times != sorted(info.times) or info.times[0] < 0 or info.times[-1] > info.duration
                or (row["in_pool"] and row["ref"] != info.sha256)):
            raise ValueError("候选缩略图来源或时间点不符")
        path = folder / f"preview_{index}"
        with Image.open(path) as preview:
            if preview.format != "JPEG" or preview.width > 960 or preview.height > 960:
                raise ValueError("候选缩略图尺寸或格式不符")
            preview.verify()
        if info.sha256 in seen:
            continue
        seen.add(info.sha256)
        digests[row["ref"]] = info.sha256
        candidates.append({**row, "times": info.times, "preview": f"preview_{index}", "duration": info.duration})
    job.update(candidates=candidates, status="awaiting_selection", reason="请按带时间点的缩略图选择源片",
               preview_ticket=job["ticket"], preview_digests=digests, progress=100)
