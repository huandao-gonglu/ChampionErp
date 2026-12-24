"""固定视频动作。Electron 负责文件传输，执行器只读写本设备当前任务目录。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import BoundedSemaphore

from desktop_runtime.operation import check_cancellation
from erp_shared.video_contracts import ENGINE_VERSION, MediaFile
from . import engine
from .audio import normalize_audio
from .tools import run_media
from .quality import review_render
from .preview import preview_candidates

_render_slot = BoundedSemaphore(1)


def _file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _file(path: Path) -> dict:
    digest = _file_digest(path)
    return MediaFile(name=path.name, sha256=digest, size=path.stat().st_size).model_dump()


def _decode(path: Path, mode: str, original_audio: bool | None) -> dict:
    info = engine._inspect_media(path)
    expected = original_audio if mode == "keep" else mode != "mute"
    if expected is not None and info["has_audio"] != expected:
        raise ValueError("输出音轨与制作要求不一致")
    try:
        result = run_media([
            "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file", "-f", "mov",
            "-i", str(path), "-map", "0:v:0", "-map", "0:a?", "-fps_mode", "passthrough",
            "-progress", "pipe:1", "-f", "null", "-",
        ], timeout=600)
        frames = int(re.findall(rb"(?m)^frame=(\d+)", result.stdout)[-1])
    except (subprocess.SubprocessError, IndexError, ValueError) as exc:
        raise ValueError("成片存在无法解码的帧或音轨") from exc
    if frames <= 0:
        raise ValueError("视频没有可解码的帧")
    return {"passed": True, "decoded": True, "frames": frames, "has_audio": info["has_audio"],
            "engine_version": ENGINE_VERSION, "review_points": []}


def _compute(work: Path, folder: Path, operation: str, params: dict) -> dict:
    inputs, digests = {}, {}
    for item in params["inputs"]:
        file = folder / item["name"]
        if file.is_symlink() or not file.is_file() or _file(file) != item:
            raise ValueError("本机输入文件缺失或摘要不匹配")
        inputs[item["name"]] = file
        digests[item["name"]] = item["sha256"]
    if operation == "video.preview":
        previews = preview_candidates(work, folder, params["source_urls"], inputs)
        return {"files": [_file(folder / f"preview_{i}") for i in range(len(previews))], "previews": previews}
    if operation == "video.audio":
        target = folder / "audio"
        normalized = work / "normalized.mp3"
        duration = normalize_audio(inputs["input"], normalized)
        normalized.replace(target)
        return {"files": [_file(target)], "duration": duration}
    options = params["options"]
    mode = options.get("audio_mode", "keep")
    bgm = inputs.get("bgm")
    images = source_info = original_audio = None
    movie, poster = folder / "movie", folder / "poster"
    if operation == "video.inspect":
        source = inputs["input"]
        asset = engine.probe_video(source, poster.with_suffix(".jpg"), params["filename"], digests["input"])
        poster.with_suffix(".jpg").replace(poster)
        shutil.copyfile(source, movie)
    else:
        if options.get("image_ids"):
            if operation != "video.render":
                raise ValueError("只有图集渲染可以使用有序图片")
            images = [inputs[f"image_{i}"].read_bytes() for i in range(len(options["image_ids"]))]
            asset = engine.compose_images_video(work, images, options, default_title=params["filename"],
                                                bgm_path=bgm, bgm_name=params["bgm_name"])
        else:
            source = work / "source.mp4"
            if params["source_url"]:
                if operation != "video.normalize" or inputs.get("input"):
                    raise ValueError("只有源片导入可以下载商品视频")
                engine.download_source_video(params["source_url"], source)
                if options.get("expected_digest") and _file_digest(source) != options["expected_digest"]:
                    raise ValueError("候选原片在选片后发生变化，请重新核对")
            else:
                shutil.copyfile(inputs["input"], source)
            source_info = engine._inspect_media(source)
            original_audio = source_info["has_audio"]
            audio = {"audio_mode": mode, "bgm_path": bgm, "bgm_name": params["bgm_name"]}
            if operation == "video.normalize":
                asset = engine.finalize_video_file(work, source, params["filename"], source_info=source_info, **audio)
            elif operation == "video.render":
                source_id = digests["input"]
                local = engine.video_path(work, source_id)
                local.parent.mkdir(exist_ok=True)
                source.replace(local)
                asset = engine.reprocess_pool_video(
                    work, source_id, params["filename"], source_info=source_info, **audio,
                    **{key: options.get(key) for key in ("segments", "crop", "masks", "subtitles")},
                )
            else:
                raise ValueError("未识别的视频动作")
        engine.video_path(work, asset["id"]).replace(movie)
        engine.video_path(work, asset["id"], poster=True).replace(poster)
    quality = _decode(movie, mode, original_audio)
    if operation == "video.render":
        review_render(movie, asset, options, quality, work, source=source_info, images=images)
    return {"files": [_file(movie), _file(poster)], "asset": asset, "quality": quality}


def execute_video(directory: Path, operation: str, params: dict) -> dict:
    root = directory / "video"
    folder = root / params["scope"] / params["task_id"] / params["ticket"]
    if folder.resolve() != folder or not folder.is_dir():
        raise ValueError("本机视频工作区无效")
    receipt = folder / "receipt.json"
    with _render_slot:
        check_cancellation()
        if receipt.is_file():
            return json.loads(receipt.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(dir=folder, prefix=".compute-") as tmp:
            result = _compute(Path(tmp), folder, operation, params)
            check_cancellation()
            pending = Path(tmp) / "receipt.json"
            pending.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            pending.replace(receipt)
        return result
