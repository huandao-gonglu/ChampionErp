"""桌面解码后的抽查。返回可追溯时间点和图片位置，不把帧数据带入业务消息。"""
from __future__ import annotations

from itertools import groupby
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from erp_shared.video_contracts import SLIDE_JITTER_LIMIT_PX
from erp_shared.video_edit import COMPOSE_ASPECT_RATIOS, slide_timing
from .edit import _hex_to_rgb, _prepare_slide_image, _remap_subtitle_for_crop, _slide_crop, render_subtitle
from .tools import run_media


def _samples(path: Path, positions, width=144, height=144):
    indexes = sorted(set(positions))
    if not indexes:
        return {}
    # 把相邻帧合成区间，避免多镜头质检时超出 FFmpeg 表达式嵌套上限。
    ranges = []
    for _, group in groupby(enumerate(indexes), key=lambda pair: pair[1] - pair[0]):
        run = [index for _, index in group]
        ranges.append(f"between(n,{run[0]},{run[-1]})" if len(run) > 1 else f"eq(n,{run[0]})")
    select = "+".join(ranges)
    result = run_media(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file", "-f", "mov",
                        "-i", str(path), "-vf", f"select='{select}',scale={width}:{height}:flags=area",
                        "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"], timeout=600)
    if len(result.stdout) != len(indexes) * width * height * 3:
        raise ValueError("无法读取全部质检关键帧")
    frames = np.frombuffer(result.stdout, np.uint8).reshape(len(indexes), height, width, 3)
    return dict(zip(indexes, frames, strict=True))


def _distance(a, b) -> float:
    return round(float(np.mean(np.abs(a.astype(np.float32) - b))), 2)


def _issue(quality, time, reason, **fields):
    quality["review_points"].append({"time": round(time, 3), "reason": reason, **fields})
    quality["passed"] = False
    quality.setdefault("reason", reason)


def _motion_jitter(frames, dimensions) -> float | None:
    """跟踪同一批角点，衡量连续帧是否反复停跳或回摆。低纹理图不作推断。"""
    gray = [cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) for frame in frames]
    middle = gray[len(gray) // 2]
    points = cv2.goodFeaturesToTrack(middle, 80, 0.02, 6, blockSize=5)
    if points is None or len(points) < 8:
        return None
    tracked = []
    valid = np.ones(len(points), dtype=bool)
    for frame in gray:
        positions, status, _ = cv2.calcOpticalFlowPyrLK(
            middle, frame, points, None, winSize=(13, 13), maxLevel=0,
            criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 15, 0.0005),
        )
        valid &= status.ravel().astype(bool)
        tracked.append(positions[:, 0])
    if valid.sum() < 8:
        return None
    # 先按原画幅还原位移，再取各点变化的中位数，降低局部纹理和编码噪声的影响。
    velocity = np.diff(np.asarray(tracked)[:, valid], axis=0) * np.asarray(dimensions) / middle.shape[::-1]
    changes = np.median(np.diff(velocity, axis=0), axis=1)
    return round(float(np.percentile(np.max(np.abs(changes), axis=1), 90)), 3)


def _check_slides(movie, asset, options, images, work, quality):
    width, height = COMPOSE_ASPECT_RATIOS[options["aspect_ratio"]]
    fps = 25
    count = len(images)
    frames, overlap, total = slide_timing(count, options["seconds_per_image"], options["transition"])
    if (asset["width"], asset["height"]) != (width, height) or abs(asset["fps"] - fps) > 0.01:
        raise ValueError("图集输出画幅或帧率不符")
    if quality["frames"] != total or abs(asset["duration"] - total / fps) > 1.5 / fps:
        raise ValueError("图集时长与实际帧率、图片数或转场重叠不符")
    last = quality["frames"] - 1
    centers = [i * (frames - overlap) + frames // 2 for i in range(count)]
    changes = [i * (frames - overlap) + overlap // 2 for i in range(1, count)] if overlap else []
    # 与原有抽帧共用一次解码，窗口只落在单张图片内，避开两端转场。
    radius = min(6, (frames - 1) // 2 - overlap) if options["motion"] != "static" else 0
    windows = [range(center - radius, center + radius + 1) for center in centers]
    samples = _samples(movie, [0, *changes, last, *(i for window in windows for i in window)])
    if radius:
        jitter = [_motion_jitter([samples[i] for i in window], (width, height)) for window in windows]
        quality["motion_jitter"] = jitter
        for i, value in enumerate(jitter):
            if value is not None and value > SLIDE_JITTER_LIMIT_PX:
                _issue(quality, centers[i] / fps, "图集运镜疑似抖动", position=i + 1)
    refs = []
    for i, raw in enumerate(images):
        path = work / f"sample-{i}.jpg"
        w, h = _prepare_slide_image(raw, (width, height), fit_mode=options["fit_mode"],
                                    oversample=0.35, dest_path=path, crop=_slide_crop(options, i))
        if options["fit_mode"] == "cover":
            ratio = w * height / (h * width)
            if min(ratio, 1 / ratio) < 0.90:
                _issue(quality, i * (frames - overlap) / fps, "铺满画幅可能裁掉商品或文字", position=i + 1)
        with Image.open(path) as im:
            ref = np.asarray(im.resize((144, 144), Image.Resampling.LANCZOS))
        if any(_distance(previous, ref) < 2.0 for previous in refs):
            _issue(quality, centers[i] / fps, "与前面图片过于相似", position=i + 1)
        refs.append(ref)
    matches = []
    for frame, index in [(0, 0), *zip(centers, range(count)), (last, count - 1)]:
        distances = [_distance(samples[frame], other) for other in refs]
        best = distances[index]
        matches.append({"time": round(frame / fps, 3), "position": index + 1, "difference": best})
        if best > 42 or best > min(distances) + 3:
            _issue(quality, frame / fps, "图片身份、顺序或边缘显示需核对", position=index + 1)
    for index, frame in enumerate(changes):
        current = samples[frame]
        a, b = samples[centers[index]], samples[centers[index + 1]]
        if options["transition"] == "fade":
            expected = (a.astype(np.float32) + b) / 2
            invalid = _distance(current, expected) > 32
        else:
            invalid = min(_distance(current, a), _distance(current, b)) < 0.3 and _distance(a, b) > 8
        if invalid:
            _issue(quality, frame / fps, "转场画面异常", position=index + 2)
    if options.get("image_crops"):
        quality["image_crops"] = options["image_crops"]
    quality.update(slides=matches, transitions=[i / fps for i in changes], expected_frames=total,
                   overlap_frames=overlap, fit_mode=options["fit_mode"])


def _check_source(movie, asset, options, source, quality):
    fps = asset["fps"]
    cut = options.get("segments", [])
    expected = (sum(row["end_frame"] - row["start_frame"] for row in cut) if cut
                else round(source["duration"] * source["fps"]))
    if abs(quality["frames"] / fps - expected / source["fps"]) > 1.5 / fps:
        _issue(quality, 0, "成片与原片保留时段的长度不一致")
    quality["expected_frames"] = expected
    regions = [*options.get("masks", []), *options.get("subtitles", [])]
    if not regions:
        return
    last = quality["frames"] - 1
    points = set()
    centers = []
    for row in regions:
        start, end = row.get("start_sec") or 0, row.get("end_sec") or (last + 1) / fps
        if not 0 <= start < end <= (last + 2) / fps:
            _issue(quality, start, "遮罩或字幕时段超出成片")
            continue
        center = min(last, int((start + end) * fps / 2))
        centers.append((center, row))
        for point in (round(start * fps), center, round(end * fps) - 1):
            points.update(k for k in (point - 1, point, point + 1) if 0 <= k <= last)
    samples = _samples(movie, points, 96, 96)
    flicker_checks = 0
    for index in sorted(points):
        if index - 1 not in samples or index + 1 not in samples:
            continue
        a, b, c = (samples[k] for k in (index - 1, index, index + 1))
        # 只记录两侧画面稳定、当前帧孤立跳变的情况，切镜不计入异常。
        flicker_checks += 1
        if _distance(a, c) < 10 and min(_distance(a, b), _distance(b, c)) > 36:
            _issue(quality, index / fps, "疑似单帧闪烁")
    verify = options.get("verify", [])
    for row in verify:
        if not any(abs((region.get("start_sec") or 0) - row["startSec"]) <= 0.001
                   and abs((region.get("end_sec") or 0) - row["endSec"]) <= 0.001
                   and all(abs((region.get(k) or 0) - row[k]) < 0.001 for k in ("x", "y", "w", "h"))
                   for region in regions):
            _issue(quality, row["startSec"], "字幕区域或时段没有完整覆盖")
    quality.update(timeline_checks=[round(frame / fps, 3) for frame, _ in centers],
                   flicker_checks=flicker_checks, subtitle_count=len(options.get("subtitles", [])))


def _check_subtitles(movie, asset, options, quality):
    """在各段中点核对实际字形和位置。预乘透明度给出任意背景下的像素亮度上下界。"""
    width, height, fps = asset["width"], asset["height"], asset["fps"]
    scale = min(1, 540 / max(width, height))
    size = round(width * scale), round(height * scale)
    last = quality["frames"] - 1
    subtitles = options["subtitles"]
    centers = [min(last, int(((s.get("start_sec") or 0) + (s.get("end_sec") or (last + 1) / fps)) * fps / 2))
               for s in subtitles]
    samples = _samples(movie, centers, *size)
    checks = []
    for position, (raw, index) in enumerate(zip(subtitles, centers, strict=True), 1):
        sub = _remap_subtitle_for_crop(raw, options.get("crop"))
        time = round(index / fps, 3)
        if not sub:
            _issue(quality, time, "字幕落在裁剪区域之外")
            continue
        image = render_subtitle(sub, width, height).convert("RGBa").resize(size, Image.Resampling.LANCZOS)
        overlay = np.asarray(image, dtype=np.float32)
        alpha = overlay[..., 3]
        minimum = overlay[..., :3]
        target = np.array(_hex_to_rgb(sub["text_color"]), dtype=np.float32)
        ink = (alpha > 180) & (np.abs(minimum - alpha[..., None] * (target / 255)).mean(axis=2) < 68)
        sample = samples[index].astype(np.float32)
        error = np.maximum(minimum - sample, sample - minimum - (255 - alpha[..., None]))
        # 白字与浅色地面本身也可能相似。连同笔画附近的描边或底色检查，不能用整幅背景稀释差异。
        surround = (cv2.dilate(ink.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0) & ~ink & (alpha > 90)
        mismatch = np.maximum(0, error)
        difference = round(float(mismatch[ink].mean()), 2) if ink.any() else 255
        if surround.any():
            difference = max(difference, round(float(mismatch[surround].mean()), 2))
        checks.append({"time": time, "position": position, "difference": difference})
        if difference > 40 or (index / fps + .001 < (sub.get("start_sec") or 0)):
            _issue(quality, time, "未能核对该时段的字幕字形或位置")
    quality["text_checks"] = checks


def review_render(movie, asset, options, quality, work, *, source=None, images=None):
    if images is not None:
        _check_slides(movie, asset, options, images, work, quality)
    elif source:
        _check_source(movie, asset, options, source, quality)
    if options.get("subtitles"):
        _check_subtitles(movie, asset, options, quality)
