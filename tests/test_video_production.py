"""两种制作入口的输入、桌面质检、分层复用和工程恢复。"""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import subprocess

from PIL import Image, ImageDraw
import pytest

from erp_shared.video_contracts import OCR_VERSION, DraftVideoItem
from erp_web.context import get_context
from erp_web.schemas.business_data import VideoProjectParameters
from erp_web.schemas.image_batches import ImageBatch
from erp_web.services.video_inputs import new_job
from erp_web.services.video_jobs import manual_result
from erp_web.services.video_projects import project_view, reusable_quality
from erp_web.services.video_image_batch import batch_material
from erp_web.services.video_production import configure_job, evaluate_material
from erp_web.services.video_service import video_path
from erp_web.services.video_subtitles import apply_track, request_scan
from erp_web.stores.video_job_store import VideoJobStore
from tests.video_desktop_client import connected_video_client


def seed_video(ctx, name="ice", *, videos=1, images=0, platform="yandex"):
    site, language = ("CBT", "es") if platform == "mercadolibre" else ("global", "ru")
    directory = ctx.paths.data_dir / "video-fixtures"
    directory.mkdir(parents=True, exist_ok=True)
    pool = []
    for i in range(images):
        path = directory / f"{name}-{i}.jpg"
        image = Image.new("RGB", (660, 720), ((42 + 47*i) % 255, (50 + 73*i) % 255, (10 + 96*i) % 255))
        ImageDraw.Draw(image).rectangle((22+i, 11+i, 610, 680), outline="white", width=5)
        image.save(path)
        pool.append({"id": f"{name}-{i}", "path": str(path), "origin": "ai_generated", "target_language": language,
                     "content_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    draft_id = f"{name}-draft"
    ctx.products.save_product({
        "product_id": name, "name": "防滑冰爪", "source": {"image_pool": pool},
        "sku_items": [{"id": key, "name": key, "active": True} for key in ("red", "blue", "green")],
        "drafts": {platform: {"draft_id": draft_id, "platform": platform, "enabled": True, "title": "防滑冰爪",
                              "site": site, "language": language, "category_id": "1234",
                              "target_sites": [{"platform": platform, "site": site, "category_id": "1234"}],
                              "images": [{"asset_id": row["id"]} for row in pool],
                              "sku_items": [{"sku_id": key, "selected": True}
                                            for key in ("red", "blue", "green")]}},
    })
    for index in range(videos):
        path = directory / f"{name}-{index}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        f"color=c={'red' if not index else 'blue'}:s=1080x600:r=25",
                        "-t", "1.6", "-c:v", "libx264", "-y", str(path)], check=True)
        key = hashlib.sha256(path.read_bytes()).hexdigest()
        dest = video_path(ctx.paths.data_dir / "videos", key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
        Image.new("RGB", (200, 110), "red").save(dest.with_suffix(".jpg"))
        ctx.products.update_video_pool(name, asset={"id": key, "kind": "original", "filename": f"原片{index}.mp4",
            "duration": 1.6, "fps": 25, "width": 1080, "height": 600, "size_bytes": dest.stat().st_size, "codec": "h264"})
    data, error, _ = ctx.products.load_draft_content(draft_id)
    assert not error
    return data["product"], data["draft"]


def batch(ctx, name, status="queued"):
    record = ImageBatch(conversation_id=f"set-{name}", prompt="冰爪展示", product_id=name, draft_id=f"{name}-draft",
        created_at="2026-12-22", updated_at="2026-12-22",
        items=[{"index": i, "source_id": f"p{i}", "status": status, "result_asset_ids": [f"{name}-{i}"]} for i in range(2)],
        image_set={"style": "实景", "pages": [
            {"key": f"p{i}", "title": f"展示{i}", "role": "detail" if i else "main", "prompt": "展示实物",
             "source_image_ids": ["src"]} for i in range(2)]})
    ctx.image_batches.create(record)
    return record.conversation_id


def track(*, count=2):
    return {"version": OCR_VERSION, "count": count, "samples": 8,
            "status": "ready" if count else "no_subtitles", "trusted": list(range(count)), "excluded": [], "issues": [],
            "segments": [{"sourceText": text, "confidence": 0.95, "x": 0.18, "y": 0.66, "w": 0.64, "h": 0.15,
                          "startSec": 0.75 * i, "endSec": 0.75 * (i + 1)}
                         for i, text in enumerate(["不锈钢冰爪", "雪中徒步"][:count])]}


def test_image_set_only_current_and_applied(app_dir):
    ctx = get_context()
    product, draft = seed_video(ctx, videos=0, images=3)
    key = batch(ctx, "ice")
    assert batch_material(ctx, product, draft, key)["status"] == "waiting_images"
    with pytest.raises(ValueError, match="不属于"):
        batch_material(ctx, product, {**draft, "draft_id": "other"}, key)
    ctx.image_batches.update_item(key, 0, status="success")
    ctx.image_batches.update_item(key, 1, status="failed")
    partial = batch_material(ctx, product, draft, key)
    assert partial["status"] == "awaiting_selection" and "缺少共用页 2" in partial["reason"]
    assert partial["candidates"][0]["id"] == "ice-0"
    ctx.image_batches.update_item(key, 1, status="success")
    assert batch_material(ctx, product, draft, key)["image_ids"] == ["ice-0", "ice-1"]
    assert batch_material(ctx, product, {**draft, "images": []}, key)["status"] == "awaiting_selection"


def test_clean_no_translation_and_change_music_reuses_ocr_and_translation(app_dir):
    ctx = get_context()
    store = VideoJobStore(ctx.paths.data_dir)
    product, draft = seed_video(ctx)
    calls = []

    def translate(payload):
        calls.append(payload)
        return {"ok": True, "translations": {"0": "Ледоходы", "1": "Для снега"}}, 200

    def prepare(preset, bgm):
        item = DraftVideoItem(draft_id=draft["draft_id"], preset=preset, bgm_id=bgm)
        job = new_job(ctx, product_id="ice", draft_id=draft["draft_id"])
        configure_job(ctx, store, job, product, draft, item, evaluate_material(ctx, product, draft, item), translate=translate)
        return job

    job = prepare("auto", "builtin:warm_epiano")
    assert job["step"] == "ocr"
    apply_track(ctx, store, job, track(), translate)
    assert not calls and not job["options"]["subtitles"]
    assert [m["style"] for m in job["options"]["masks"]] == ["inpaint"] * 2
    first = prepare("translate", "builtin:fresh_showcase")
    assert first["ocr_cached"] and len(first["options"]["subtitles"]) == 2
    second = prepare("translate", "builtin:warm_epiano")
    assert second["translation_cached"] and len(calls) == 1
    assert second["bgm_digest"] != first["bgm_digest"]
    second["target_language"] = "en"
    request_scan(ctx, store, second, translate)
    assert len(calls) == 2 and second["status"] == "review"


@pytest.mark.parametrize("outcome", ["empty", "overflow", "missing_translation", "wrong_language", "error", "bad_time"])
def test_ocr_attention_does_not_render(app_dir, outcome):
    ctx = get_context()
    store = VideoJobStore(ctx.paths.data_dir)
    job = new_job(ctx, product_id="ice", draft_id="a", preset="translate", step="ocr")
    job.update(timeline={"duration": 1.6, "fps": 25}, source_id="a"*64, target_language="ru")
    raw = track(count=0 if outcome == "empty" else 2)
    if outcome == "overflow":
        raw.update(status="overflow", count=61, trusted=[], issues=[{"time": 1.45, "reason": "识别超过 60 段"}])
    if outcome == "bad_time":
        raw["segments"][-1]["endSec"] = 3
        with pytest.raises(ValueError, match="超出"):
            apply_track(ctx, store, job, raw, None)
        return

    def translate(_payload):
        if outcome == "error":
            raise RuntimeError("不可回传的供应商内容")
        result = {"0": "Ботинки"}
        if outcome == "wrong_language":
            result["1"] = "雪中徒步"
        return {"ok": True, "translations": result}, 200

    apply_track(ctx, store, job, raw, translate)
    assert job["status"] == ("no_subtitles" if outcome == "empty" else "review")
    assert "不可回传" not in job["reason"] and job["step"] == "ocr" and not job.get("video_id")
    assert job["ocr"]["segments"] == raw["segments"]


@pytest.mark.parametrize("ratio,count", [("1:1", 1), ("16:9", 3), ("9:16", 12)])
def test_slideshow_project_order_reopen_missing_and_reuse(app_dir, tmp_path, ratio, count):
    ctx = get_context()
    product, _ = seed_video(ctx, videos=0, images=count)
    ids = [row["id"] for row in reversed(product["source"]["image_pool"])]
    body = {"product_id": "ice", "image_ids": ids, "aspect_ratio": ratio, "seconds_per_image": 1.5,
            "transition": "fade", "audio_mode": "mute"}
    with connected_video_client(ctx, tmp_path / "device") as calls:
        result = manual_result(ctx, body, "slideshow")
        store = VideoJobStore(ctx.paths.data_dir)
        from erp_web.services.video_jobs import _wait
        job = _wait(store, result["task_id"], 40)
        assert job["status"] == "completed", job
        params = VideoProjectParameters(product_id="ice", project_id=job["project_id"])
        view = project_view(ctx, params)
        assert [i["id"] for i in view["project"]["images"]] == ids
        quality = view["project"]["quality"]
        assert len(quality["motion_jitter"]) == count
        assert reusable_quality(view["project"])
        old_quality = {key: value for key, value in quality.items() if key != "motion_jitter"}
        assert not reusable_quality({**view["project"], "quality": old_quality})
        assert quality["frames"] == 38 * count - 12 * (count-1)
        assert len(quality["slides"]) == count+2 and len(quality["transitions"]) == count-1
        assert manual_result(ctx, body, "slideshow")["task"]["reused"]
        assert calls == ["video.render"]
        Path(product["source"]["image_pool"][0]["path"]).write_bytes(b"changed")
        assert project_view(ctx, params)["missing_images"] == [count]
        with pytest.raises(ValueError, match="图片读取失败"):
            manual_result(ctx, body, "slideshow")


def test_motion_check_detects_stutter_and_skips_blank_images():
    import cv2
    import numpy as np
    from desktop_runtime.video.quality import _motion_jitter
    from erp_shared.video_contracts import SLIDE_JITTER_LIMIT_PX

    blank = np.zeros((144, 144, 3), dtype=np.uint8)
    assert _motion_jitter([blank] * 13, (1080, 1080)) is None
    image = np.random.default_rng(1).integers(0, 256, blank.shape, dtype=np.uint8)
    # 1080 成片缩到 144 后，正常慢移和 1 像素的反复回摆都不足一个缩略图像素。
    for x, y in ((1, 0), (0, 1)):
        def shift(d):
            matrix = np.float32([[1, 0, d * x], [0, 1, d * y]])
            return cv2.warpAffine(image, matrix, (144, 144))

        smooth = [shift((i - 6) / 16) for i in range(13)]
        jumps = [shift(i % 2 / 8) for i in range(13)]
        assert _motion_jitter(smooth, (1080, 1080)) < SLIDE_JITTER_LIMIT_PX
        assert _motion_jitter(jumps, (1080, 1080)) > SLIDE_JITTER_LIMIT_PX


@pytest.mark.parametrize("motion", ["ken_burns", "zoom_in", "static"])
def test_slide_motion_direction_and_smoothness(tmp_path, motion):
    from contextlib import nullcontext
    from io import BytesIO
    import numpy as np
    from desktop_runtime.video.edit import render_composed_images_mp4
    from desktop_runtime.video.quality import _motion_jitter, _samples
    from erp_shared.video_edit import normalize_compose_options

    image = Image.new("RGB", (640, 640), "white")
    draw = ImageDraw.Draw(image)
    for y in range(40, 640, 90):
        for x in range(40, 640, 90):
            draw.rectangle((x, y, x + 24, y + 24), fill="black")
    # 右下角红色标记用于独立核对各镜头的运动方向，避免静帧也通过平滑度测试。
    draw.rectangle((480, 480, 560, 560), fill="red")
    buf = BytesIO()
    image.save(buf, format="PNG")
    count = 4 if motion == "ken_burns" else 2
    path = tmp_path / "slides.mp4"
    options = normalize_compose_options(dict(motion=motion, transition="none", fit_mode="cover"))
    render_composed_images_mp4([buf.getvalue()] * count, path, options, bgm_path=None,
                               bgm_audio_filter_fn=None, transcode_slots=nullcontext())
    frames = _samples(path, [75 * i + j for i in range(count) for j in (0, *range(31, 44), 74)])

    def marker(frame):
        red = (frame[:, :, 0] > 180) & (frame[:, :, 1] < 80)
        return np.argwhere(red).mean(axis=0)[::-1]

    for i in range(count):
        start = 75 * i
        jitter = _motion_jitter([frames[start + j] for j in range(31, 44)], (1080, 1080))
        assert jitter is not None and jitter < 0.5
        delta = marker(frames[start + 74]) - marker(frames[start])
        expected = [(2.25, 2.25), (-2.25, -2.25), (-4, 0), (0, -4)][i]
        if motion == "zoom_in":
            expected = (2.25, 2.25)
        elif motion == "static":
            expected = (0, 0)
        assert delta == pytest.approx(expected, abs=0.8)


def test_preview_multiple_only_samples_and_waits_for_choice(app_dir, tmp_path):
    from erp_web.services.video_jobs import _wait
    ctx = get_context()
    product, draft = seed_video(ctx, videos=2)
    store = VideoJobStore(ctx.paths.data_dir)
    item = DraftVideoItem(draft_id=draft["draft_id"], bgm_id="builtin:fresh_showcase")
    job = new_job(ctx, product_id="ice", draft_id=draft["draft_id"])
    configure_job(ctx, store, job, product, draft, item, evaluate_material(ctx, product, draft, item), translate=None)
    store.create(job)
    with connected_video_client(ctx, tmp_path / "device") as calls:
        job = _wait(store, job["task_id"], 8)
        assert job["status"] == "awaiting_selection", job
        assert calls == ["video.preview"]
        assert len(job["candidates"]) == 2
        for row in job["candidates"]:
            assert len(row["times"]) == 6
            assert job["preview_digests"][row["ref"]] == row["ref"]
            with Image.open(store.directory(job["task_id"]) / job["preview_ticket"] / row["preview"]) as img:
                assert img.size == (720, 448)


@pytest.mark.parametrize("wrong", ["顺序", "尾帧", "转场", "尺寸", "漏检", "缺少运镜", "抖动", "摘要"])
def test_unreliable_slides_do_not_enter_pool(app_dir, tmp_path, wrong):
    ctx = get_context()
    seed_video(ctx, videos=0, images=2)
    request = {"product_id": "ice", "image_ids": ["ice-0", "ice-1"], "seconds_per_image": 1.5, "audio_mode": "mute"}

    def corrupt(report):
        result = report["result"]
        quality = result["quality"]
        if wrong == "顺序":
            quality["slides"][1]["position"] = 2
        elif wrong == "尾帧":
            quality["slides"][-1]["time"] = 0
        elif wrong == "转场":
            quality["transitions"] = []
        elif wrong == "尺寸":
            result["asset"]["width"] = 720
        elif wrong == "漏检":
            quality.pop("slides")
        elif wrong == "缺少运镜":
            quality.pop("motion_jitter")
        elif wrong == "抖动":
            quality["motion_jitter"] = [1.8, 0.1]
        else:
            result["files"][0]["sha256"] = "0" * 64

    with connected_video_client(ctx, tmp_path / "client", before_report=corrupt):
        with pytest.raises(ValueError, match="图集|轨道|摘要"):
            manual_result(ctx, request, "slideshow")
    assert not ctx.products.find_indexed_product("ice")["source"].get("video_pool")
    task, = VideoJobStore(ctx.paths.data_dir).list_jobs()
    assert task["status"] == "failed" and not task.get("video_id") and not task.get("project_id")


def test_subtitle_glyphs_and_residual_samples_are_checked_for_every_interval(app_dir, tmp_path):
    from desktop_runtime.video.quality import _check_subtitles
    from erp_shared.video_contracts import ReturnedQuality
    from erp_web.services.video_container import validate_render_receipt

    ctx = get_context()
    product, _ = seed_video(ctx)
    asset, = product["source"]["video_pool"]
    original = video_path(ctx.paths.data_dir / "videos", asset["id"])
    request = {
        "product_id": "ice", "video_id": asset["id"], "audio_mode": "mute",
        "subtitles": [{"text": text, "start_sec": i * 0.75, "end_sec": (i + 1) * 0.75, "bg_style": "bar"}
                      for i, text in enumerate(["Ледоходы", "Для снега"])],
    }
    with connected_video_client(ctx, tmp_path / "client"):
        result = manual_result(ctx, request, "edit")
    job = VideoJobStore(ctx.paths.data_dir).get(result["task_id"])
    assert job["status"] == "completed"
    quality = job["steps"][0]["quality"]
    assert len(quality["text_checks"]) == 2
    check = {"frames": quality["frames"], "passed": True, "review_points": []}
    _check_subtitles(original, asset, job["options"], check)
    assert not check["passed"] and len(check["review_points"]) == 2
    job.update(verify_original=True, processed_count=2, ocr=track())
    for points in ([], [0.2], [0.2, 0.2], [0.2, 1.6]):
        bad = ReturnedQuality.model_validate({**quality, "residual": {"checks": points, "issues": []}})
        with pytest.raises(ValueError, match="原字残留"):
            validate_render_receipt(job, {**asset, "has_audio": False}, bad, original)
    bad = ReturnedQuality.model_validate({**quality, "text_checks": [], "residual": {"checks": [0.2, 1.1], "issues": []}})
    with pytest.raises(ValueError, match="字幕内容"):
        validate_render_receipt(job, {**asset, "has_audio": False}, bad, original)


def test_crop_in_both_background_and_foreground_survives_reopen_and_changes_cache(app_dir, tmp_path):
    from erp_web.services.video_jobs import _wait

    ctx = get_context()
    store = VideoJobStore(ctx.paths.data_dir)
    product, _ = seed_video(ctx, videos=0, images=1)
    row = product["source"]["image_pool"][0]
    path = Path(row["path"])
    image = Image.new("RGB", (640, 640), "blue")
    ImageDraw.Draw(image).rectangle((0, 0, 639, 311), fill="red")
    image.save(path)
    original = path.read_bytes()
    row["content_sha256"] = hashlib.sha256(original).hexdigest()
    ctx.products.save_product(product)
    crop = dict(image_id=row["id"], x=0, y=0.5, w=1, h=0.5)
    body = dict(product_id="ice", image_ids=[row["id"]], image_crops=[crop],
                audio_mode="mute", motion="static", seconds_per_image=1.5)
    with connected_video_client(ctx, tmp_path / "device") as calls:
        task = manual_result(ctx, body, "slideshow")
        job = _wait(store, task["task_id"], 15)
        assert job["status"] == "completed", job.get("reason")
        params = VideoProjectParameters(product_id="ice", project_id=job["project_id"])
        view = project_view(ctx, params)
        assert view["project"]["options"]["image_crops"] == [crop]
        assert view["project"]["quality"]["image_crops"] == [crop]
        with Image.open(video_path(ctx.paths.data_dir / "videos", job["video_id"], poster=True)) as poster:
            # 上半部分的红色若残留在模糊背景，顶边一定会出现红色。
            for y in (5, poster.height // 2):
                red, _, blue = poster.convert("RGB").getpixel((poster.width // 2, y))
                assert blue > red + 100
        assert manual_result(ctx, body, "slideshow")["task"]["reused"]
        edited = manual_result(ctx, {**body, "parent_id": job["project_id"], "image_crops": []}, "slideshow")
        other = _wait(store, edited["task_id"], 15)
        assert other["status"] == "completed" and other["video_id"] != job["video_id"]
        assert calls == ["video.render", "video.render"]
    assert path.read_bytes() == original


def test_stale_desktop_ignoring_crops_cannot_adopt(app_dir, tmp_path):
    from erp_web.services.draft_video_jobs import prepare_videos
    from erp_web.services.video_jobs import _wait

    ctx = get_context()
    seed_video(ctx, videos=0, images=1)
    item = DraftVideoItem(draft_id="ice-draft", image_ids=["ice-0"], audio_mode="mute",
                          image_crops=[dict(image_id="ice-0", x=0, y=.2, w=1, h=.8)])
    task, = prepare_videos(ctx, [item], operation_key="stale")

    def omit_crop(report):
        report["result"]["quality"].pop("image_crops")

    with connected_video_client(ctx, tmp_path / "device", before_report=omit_crop):
        result = _wait(VideoJobStore(ctx.paths.data_dir), task["task_id"], 15)
    assert result["status"] == "failed" and "裁剪" in result["reason"]
    assert not ctx.products.draft_record("ice-draft")["video_asset_ids"]
    assert not ctx.products.find_indexed_product("ice")["source"].get("video_pool")
