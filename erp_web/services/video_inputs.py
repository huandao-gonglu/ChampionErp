"""解析授权素材，冻结本次制作的文件内容和有效参数。"""
from __future__ import annotations

from pathlib import Path
import shutil
from uuid import uuid4

from erp_shared.video_contracts import (
    ENGINE_VERSION, MAX_COMPOSE_IMAGES, MIN_COMPOSE_IMAGES, MediaFile, ScanRegion, VideoCorrection, fingerprint,
)
from erp_shared.video_edit import (
    has_visual_edits, normalize_compose_options, normalize_video_crop, normalize_video_masks,
    normalize_video_segments, normalize_video_subtitles,
)
from erp_web.schemas.image_hosting import ImageHostingError
from erp_web.stores.video_job_store import VideoJobStore, next_step
from .desktop_connection_service import current_desktop_connection
from .image_source import read_source_image, source_image_path
from .video_bgm_service import resolve_bgm_path
from .video_container import digest_of
from .video_service import video_path


def new_job(ctx, *, product_id="", draft_id="", operation="", preset="", step="normalize") -> dict:
    task_id = uuid4().hex
    job = {"task_id": task_id, "operation": operation or task_id, "product_id": product_id, "draft_id": draft_id,
           "priority": 1 if draft_id else 0, "preset": preset, "inputs": [], "options": {}, "steps": []}
    if connection := current_desktop_connection():
        job["device"] = ctx.desktop_connections.video_identity(connection)[0]
    next_step(job, step)
    return job


def stage_file(store: VideoJobStore, job: dict, name: str, source: Path | bytes, expected="") -> str:
    folder = store.directory(job["task_id"])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if isinstance(source, bytes):
        path.write_bytes(source)
    else:
        if not source.is_file():
            raise ValueError("原素材已缺失，请刷新后核对")
        shutil.copyfile(source, path)
    digest = digest_of(path)
    if expected and digest != expected:
        raise ValueError("素材内容已经变化，请重新选择")
    manifest = MediaFile(name=name, sha256=digest, size=path.stat().st_size)
    job["inputs"] = [old for old in job["inputs"] if old["name"] != name] + [manifest.model_dump()]
    return digest


def stage_music(ctx, store, job):
    mode = job["options"].get("audio_mode", "keep")
    if mode not in ("replace_bgm", "mix_bgm"):
        return
    key = job["options"].get("bgm_id")
    if not key:
        raise ValueError("请先从曲库选择背景音乐")
    path, name = resolve_bgm_path(ctx.paths.data_dir / "video_bgm", key,
                                  shared_root=ctx.shared_paths.data_dir / "video_bgm_builtin")
    job["bgm_name"] = name
    job["bgm_digest"] = stage_file(store, job, "bgm", path, job.get("bgm_digest", ""))


def stage_images(ctx, store, job, product, ids):
    if not MIN_COMPOSE_IMAGES <= len(ids) <= MAX_COMPOSE_IMAGES:
        raise ValueError(f"请选择 {MIN_COMPOSE_IMAGES} 至 {MAX_COMPOSE_IMAGES} 张商品图片")
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    images = []
    seen = set()
    for index, image_id in enumerate(ids):
        item = pool.get(image_id)
        if not item:
            raise ValueError(f"第 {index + 1} 张图片缺失或不属于当前商品")
        local = source_image_path(ctx.paths.app_dir, item)
        try:
            url = next((str(item[k]) for k in ("url", "source_url", "preview_url")
                        if str(item.get(k, "")).startswith(("https://", "http://"))), "")
            data = read_source_image(local, url, account_id=str(getattr(ctx, "account_id", "") or "local"),
                                     timeout=30, allow_query=True)
            digest = stage_file(store, job, f"image_{index}", data, item.get("content_sha256", ""))
        except (ImageHostingError, OSError) as exc:
            raise ValueError(f"第 {index + 1} 张图片读取失败，请检查原图") from exc
        except ValueError as exc:
            raise ValueError(f"第 {index + 1} 张图片读取失败，{exc}") from exc
        if digest in seen:
            raise ValueError(f"第 {index + 1} 张图片内容重复")
        seen.add(digest)
        images.append({"id": image_id, "sha256": digest})
    job["images"] = images
    job["options"]["image_ids"] = list(ids)
    job["filename"] = str(product.get("name") or product.get("source", {}).get("title") or "商品")[:60]


def bind_pool_video(ctx, store, job, product, key):
    asset = next((entry for entry in product["source"].get("video_pool", []) if entry["id"] == key), None)
    if not asset:
        raise ValueError("该视频不属于当前商品，请刷新后重试")
    path = video_path(ctx.paths.data_dir / "videos", key)
    stage_file(store, job, "input", path, key)
    job.update(source_id=key, source_ref=key, filename=asset["filename"],
               timeline={k: asset[k] for k in ("width", "height", "duration", "fps")})
    if asset.get("source_url"):
        job["origin_url"] = asset["source_url"]


def normalized_options(body, *, slides=False, timeline=None) -> dict:
    if body.get("audio_mode", "keep") not in {"keep", "mute", "mix_bgm", "replace_bgm"}:
        raise ValueError("音轨方式无效")
    if slides:
        options = normalize_compose_options(body)
        options.pop("dimensions")
        if body.get("title_overlay"):
            options["title_overlay"] = body["title_overlay"]
    else:
        options = {"audio_mode": body.get("audio_mode", "keep")}
        if timeline is not None:
            options.update(masks=normalize_video_masks(body.get("masks")), crop=normalize_video_crop(body.get("crop")),
                           subtitles=normalize_video_subtitles(body.get("subtitles")))
            cut = normalize_video_segments(body.get("segments"), duration=timeline["duration"], fps=timeline["fps"])
            if cut:
                options["segments"] = [{"start_frame": start, "end_frame": end} for start, end in cut.ranges]
            if options["audio_mode"] == "keep" and not cut and not has_visual_edits(
                options["masks"], options["crop"], options["subtitles"]
            ):
                raise ValueError("请至少选择一项音频或画面处理（剪辑、打码、裁剪或字幕）")
    if options["audio_mode"] in ("replace_bgm", "mix_bgm"):
        options["bgm_id"] = body.get("bgm_id", "")
    return options


def image_render_inputs(job: dict) -> list:
    # 多个素材 ID 可能指向相同内容。对有取景的图集同时绑定图序，避免裁剪在复用时错位。
    if job["options"].get("image_crops"):
        return [(row["id"], row["sha256"]) for row in job["images"]]
    return [row["sha256"] for row in job.get("images", [])]


def render_key(job: dict) -> str:
    return fingerprint([ENGINE_VERSION, job["preset"], job.get("source_id"), job.get("target_language", ""),
                        bool(job.get("verify_original")), job.get("ocr", {}).get("version"),
                        image_render_inputs(job),
                        {k: v for k, v in job["options"].items() if k not in {"filename", "image_ids", "bgm_id"}},
                        job.get("bgm_digest", "")])


def manual_job(ctx, store: VideoJobStore, body: dict, kind: str, upload: Path | None = None) -> dict:
    pid = body["product_id"]
    product = ctx.products.find_indexed_product(pid, include_drafts=False)
    if not product:
        raise ValueError("商品不存在，请先保存商品")
    job = new_job(ctx, product_id=pid, preset=kind, step="render" if kind in ("edit", "slideshow") else "normalize")
    try:
        if upload is not None:
            digest = stage_file(store, job, "input", upload)
            job["operation"] = fingerprint(["upload", pid, body["upload_id"], digest, body.get("bgm_id"), body.get("audio_mode")])
            job["filename"] = Path(body["filename"]).name
        elif kind == "import":
            url = body["source_url"].strip()
            source = next((item for item in product["source"].get("source_videos", []) if item.get("url") == url), None)
            if not source:
                raise ValueError("该视频链接不属于当前采集商品，请刷新页面后重试")
            job.update(origin_url=url, source_url=url, filename=source.get("title") or "采集视频.mp4")
        elif kind in ("edit", "scan"):
            bind_pool_video(ctx, store, job, product, body["video_id"])
            if kind == "scan":
                if body.get("roi") is not None:
                    job["roi"] = ScanRegion.model_validate(body["roi"]).model_dump()
                next_step(job, "ocr")
                return job
        job["options"] = normalized_options(body, slides=kind == "slideshow", timeline=job.get("timeline"))
        if kind == "slideshow":
            stage_images(ctx, store, job, product, body["image_ids"])
        stage_music(ctx, store, job)
        if kind in ("edit", "slideshow"):
            _bind_editor_state(store, job, body)
        return job
    except BaseException:
        shutil.rmtree(store.directory(job["task_id"]), ignore_errors=True)
        raise


def _bind_editor_state(store, job, body):
    options = job["options"]
    if key := body.get("parent_id"):
        record = store.project(job["product_id"], key=key)
        if not record or record[1]["source_id"] != job.get("source_id", ""):
            raise ValueError("工程与当前商品或原片不符")
        original = record[1]
        job.update(parent_id=key, ocr=original["ocr"], target_language=original["target_language"], roi=original["roi"])
        hashes = {row["id"]: row["sha256"] for row in original["images"]}
        for position, image in enumerate(job.get("images", []), 1):
            if image["id"] in hashes and hashes[image["id"]] != image["sha256"]:
                raise ValueError(f"第 {position} 张图片已变化，请明确更换图片")
        if (options.get("bgm_id") and options.get("bgm_id") == original["options"].get("bgm_id")
                and original["bgm_digest"] != job["bgm_digest"]):
            raise ValueError("原工程配乐内容已变化，请重新选择")
    if task := body.get("scan_task_id"):
        scan = store.get(task)
        if (not scan or scan["preset"] != "scan" or scan["product_id"] != job["product_id"]
                or not scan.get("ocr") or scan["source_id"] != job.get("source_id")):
            raise ValueError("无法绑定当前原片的字幕识别回执")
        job.update(ocr=scan["ocr"], roi=scan.get("roi"))
    if body.get("corrections"):
        if len(body["corrections"]) > 60:
            raise ValueError("校对记录超出上限")
        changes = [VideoCorrection.model_validate(row) for row in body["corrections"]]
        for row in changes:
            if ((row.subtitle_index is None and row.mask_index is None)
                    or (row.subtitle_index is not None and row.subtitle_index >= len(options["subtitles"]))
                    or (row.mask_index is not None and row.mask_index >= len(options["masks"]))):
                raise ValueError("字幕校对与画面时段未对应")
        job.update(corrections=[row.model_dump() for row in changes],
                   target_language=next((row.translated_to for row in changes if row.translated_to), ""),
                   translations=[row["text"] for row in options["subtitles"]])
