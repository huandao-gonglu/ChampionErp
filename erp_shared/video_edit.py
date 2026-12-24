"""手动编辑、自动制作与本机执行器共同使用的参数校验、裁剪和时间轴规则。"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from .video_contracts import MAX_COMPOSE_IMAGES, MAX_SUBTITLES, SlideCrop, check_slide_crops

MAX_VIDEO_MASKS = MAX_SUBTITLES
MAX_VIDEO_SEGMENTS = 60
MAX_VIDEO_SUBTITLES = MAX_SUBTITLES

VIDEO_MASK_STYLES = frozenset({"inpaint", "blur", "mosaic", "solid", "delogo"})
VIDEO_SUBTITLE_ERASE_MODES = frozenset({"blur", "inpaint", "mosaic", "solid", "delogo", "none"})
VIDEO_SUBTITLE_POSITIONS = frozenset({"bottom", "center", "top"})
VIDEO_SUBTITLE_FONT_SIZES = frozenset({"small", "medium", "large"})
VIDEO_SUBTITLE_BG_STYLES = frozenset({"bar", "solid_bar", "outline"})
COMPOSE_ASPECT_RATIOS: dict[str, tuple[int, int]] = {
    "1:1": (1080, 1080),
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
}
COMPOSE_TRANSITIONS = frozenset({"fade", "slideleft", "wipeleft", "none"})
COMPOSE_MOTIONS = frozenset({"ken_burns", "zoom_in", "static"})
COMPOSE_FIT_MODES = frozenset({"blur_fill", "white_pad", "cover"})

_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _finite_float(raw: Any, name: str) -> float:
    if isinstance(raw, bool):
        raise ValueError(f"{name} 必须是有效数字")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是有效数字") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数字")
    return value


def _optional_time(raw: Any, name: str) -> float | None:
    if raw is None or raw == "":
        return None
    value = _finite_float(raw, name)
    if value < 0 or value > 1200:
        raise ValueError(f"{name} 需在 0 至 1200 秒之间")
    return round(value, 3)


def _normalize_hex_color(raw: Any, default: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    match = _HEX_COLOR_RE.fullmatch(text)
    if not match:
        raise ValueError("颜色值格式无效，请使用 #RRGGBB")
    return f"#{match.group(1).upper()}"


@dataclass(frozen=True)
class VideoCut:
    """原片中按顺序保留的帧范围，左闭右开。字幕、打码和配乐使用剪辑后的时间。"""

    ranges: tuple[tuple[int, int], ...]
    fps: float

    @property
    def duration(self) -> float:
        return sum(end - start for start, end in self.ranges) / self.fps

    @property
    def joins(self) -> frozenset[int]:
        """成片中每个非连续片段的首帧。禁止无痕修补跨越剪辑接缝。"""
        offset = 0
        joins = set()
        for start, end in self.ranges[:-1]:
            offset += end - start
            joins.add(offset)
        return frozenset(joins)

    def video_filter(self) -> str:
        # 先按播放器同一帧率建立时间基，再筛选帧，避免多次拼接累计时间误差。
        keep = "+".join(f"between(n,{start},{end - 1})" for start, end in self.ranges)
        return f"fps={self.fps:.9f}:start_time=0,select='{keep}',setpts=N"

    def audio_filter(self, source: str) -> str:
        # 原声按样本切分。短音轨补静音，避免原声不足时提前截断混音。
        rate = 44100
        count = len(self.ranges)
        last = round(self.ranges[-1][1] * rate / self.fps)
        outputs = "".join(f"[raw{i}]" for i in range(count))
        parts = [f"[{source}]aresample={rate}:async=1:first_pts=0,apad=whole_len={last},asplit={count}{outputs}"]
        for i, (start, end) in enumerate(self.ranges):
            begin = round(start * rate / self.fps)
            stop = round(end * rate / self.fps)
            parts.append(f"[raw{i}]atrim=start_sample={begin}:end_sample={stop},asetpts=PTS-STARTPTS[part{i}]")
        inputs = "".join(f"[part{i}]" for i in range(count))
        parts.append(f"{inputs}concat=n={count}:v=0:a=1[cut_audio]")
        return ";".join(parts)


def normalize_video_segments(raw: Any, *, duration: float, fps: float) -> VideoCut | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_VIDEO_SEGMENTS:
        raise ValueError(f"请保留 1 至 {MAX_VIDEO_SEGMENTS} 个视频片段")
    if not 20 <= fps <= 30:
        raise ValueError("无法按源视频帧率剪辑，请重新导入视频")
    total = max(1, math.floor(duration * fps + 0.5))
    ranges: list[tuple[int, int]] = []
    for idx, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 个视频片段格式无效")
        start, end = item.get("start_frame"), item.get("end_frame")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= total:
            raise ValueError(f"第 {idx} 个视频片段帧范围无效")
        if ranges and start < ranges[-1][1]:
            raise ValueError("视频片段须按原片顺序排列且不能重叠")
        if ranges and start == ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], end)
        else:
            ranges.append((start, end))
    if ranges == [(0, total)]:
        raise ValueError("分割未改变视频内容，请删除不需要的片段")
    return VideoCut(tuple(ranges), fps)


def normalize_video_masks(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("打码区域参数格式无效")
    if len(raw) > MAX_VIDEO_MASKS:
        raise ValueError(f"单次最多设置 {MAX_VIDEO_MASKS} 个打码遮罩区域")
    result: list[dict[str, Any]] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 个打码区域格式无效")
        style = str(item.get("style") or "inpaint").strip().lower()
        if style not in VIDEO_MASK_STYLES:
            raise ValueError(f"第 {idx} 个打码样式不支持，仅支持周围像素补齐、高斯模糊、马赛克、纯色遮罩或去水印")
        x = _finite_float(item.get("x"), f"第 {idx} 个区域的 x")
        y = _finite_float(item.get("y"), f"第 {idx} 个区域的 y")
        w = _finite_float(item.get("w"), f"第 {idx} 个区域的宽度")
        h = _finite_float(item.get("h"), f"第 {idx} 个区域的高度")
        if x < -0.001 or y < -0.001 or x >= 0.99 or y >= 0.99:
            raise ValueError(f"第 {idx} 个打码区域位置超出画面范围")
        x = max(0.0, min(0.99, x))
        y = max(0.0, min(0.99, y))
        w = min(max(w, 0.0), 1.0 - x)
        h = min(max(h, 0.0), 1.0 - y)
        if w < 0.01 or h < 0.01:
            raise ValueError(f"第 {idx} 个打码区域过小")

        strength_raw = item.get("strength", 2)
        try:
            strength = int(strength_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {idx} 个打码强度无效") from exc
        strength = max(1, min(3, strength))

        opacity = 0.78
        if item.get("opacity") not in (None, ""):
            opacity = _finite_float(item.get("opacity"), f"第 {idx} 个区域的透明度")
            opacity = max(0.1, min(1.0, opacity))
        color = _normalize_hex_color(item.get("color"), "#000000")

        start_sec = _optional_time(item.get("start_sec"), f"第 {idx} 个区域的开始时间")
        end_sec = _optional_time(item.get("end_sec"), f"第 {idx} 个区域的结束时间")
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValueError(f"第 {idx} 个打码区域的结束时间必须大于开始时间")

        result.append({
            "x": round(x, 4),
            "y": round(y, 4),
            "w": round(w, 4),
            "h": round(h, 4),
            "style": style,
            "strength": strength,
            "color": color,
            "opacity": round(opacity, 3),
            "start_sec": start_sec,
            "end_sec": end_sec,
        })
    return result


def normalize_video_crop(raw: Any) -> dict[str, float] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("画面裁剪参数格式无效")
    crop: dict[str, float] = {}
    for side, label in (("top", "顶部"), ("bottom", "底部"), ("left", "左侧"), ("right", "右侧")):
        val = raw.get(side, 0.0)
        num = 0.0 if val in (None, "") else _finite_float(val, f"{label}裁剪比例")
        if num < 0.0 or num > 0.79:
            raise ValueError(f"{label}裁剪比例需在 0% 至 79% 之间")
        crop[side] = round(num, 4)
    if crop["top"] + crop["bottom"] > 0.80:
        raise ValueError("上下合计裁剪比例不能超过 80%（至少保留 20% 画面高度）")
    if crop["left"] + crop["right"] > 0.80:
        raise ValueError("左右合计裁剪比例不能超过 80%（至少保留 20% 画面宽度）")
    if max(crop.values()) < 0.001:
        return None
    return crop


def normalize_video_subtitles(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("字幕参数格式无效")
    if len(raw) > MAX_VIDEO_SUBTITLES:
        raise ValueError(f"单次最多添加 {MAX_VIDEO_SUBTITLES} 条字幕")
    result: list[dict[str, Any]] = []
    for idx, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 条字幕格式无效")
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if len(text) > 200:
            raise ValueError(f"第 {idx} 条字幕不能超过 200 个字符")
        position = str(item.get("position") or "bottom").strip().lower()
        if position not in VIDEO_SUBTITLE_POSITIONS:
            raise ValueError(f"第 {idx} 条字幕位置无效")
        font_size = str(item.get("font_size") or "medium").strip().lower()
        if font_size not in VIDEO_SUBTITLE_FONT_SIZES:
            raise ValueError(f"第 {idx} 条字幕字号无效")
        bg_style = str(item.get("bg_style") or "outline").strip().lower()
        if bg_style not in VIDEO_SUBTITLE_BG_STYLES:
            raise ValueError(f"第 {idx} 条字幕样式无效")
        erase_mode = str(item.get("erase_mode") or "none").strip().lower()
        if erase_mode not in VIDEO_SUBTITLE_ERASE_MODES:
            raise ValueError(f"第 {idx} 条字幕原字消除方式无效")

        has_rect = item.get("w") not in (None, "") and item.get("h") not in (None, "")
        rect_x: float | None = None
        rect_y: float | None = None
        rect_w: float | None = None
        rect_h: float | None = None
        if has_rect:
            rx = _finite_float(item.get("x", 0.0), f"第 {idx} 条字幕区域 x")
            ry = _finite_float(item.get("y", 0.0), f"第 {idx} 条字幕区域 y")
            rw = _finite_float(item.get("w"), f"第 {idx} 条字幕区域宽度")
            rh = _finite_float(item.get("h"), f"第 {idx} 条字幕区域高度")
            if rx < -0.001 or ry < -0.001 or rx >= 0.97 or ry >= 0.97:
                raise ValueError(f"第 {idx} 条字幕区域位置超出画面范围")
            rx = max(0.0, min(0.96, rx))
            ry = max(0.0, min(0.96, ry))
            rw = min(max(rw, 0.0), 1.0 - rx)
            rh = min(max(rh, 0.0), 1.0 - ry)
            if rw < 0.04 or rh < 0.03:
                raise ValueError(f"第 {idx} 条字幕区域过小")
            rect_x, rect_y, rect_w, rect_h = round(rx, 4), round(ry, 4), round(rw, 4), round(rh, 4)
        elif item.get("y") not in (None, ""):
            custom_y = _finite_float(item.get("y"), f"第 {idx} 条字幕纵向位置")
            if custom_y < 0.05 or custom_y > 0.95:
                raise ValueError(f"第 {idx} 条字幕纵向位置需在 5% 至 95% 之间")
            rect_y = round(custom_y, 4)

        text_color = _normalize_hex_color(item.get("text_color"), "#FFFFFF")
        bg_color = _normalize_hex_color(item.get("bg_color"), "#000000")
        default_opacity = 0.94 if bg_style == "solid_bar" else 0.72
        bg_opacity = default_opacity
        if item.get("bg_opacity") not in (None, ""):
            bg_opacity = max(0.2, min(1.0, _finite_float(item.get("bg_opacity"), f"第 {idx} 条字幕底色透明度")))

        start_sec = _optional_time(item.get("start_sec"), f"第 {idx} 条字幕开始时间")
        end_sec = _optional_time(item.get("end_sec"), f"第 {idx} 条字幕结束时间")
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValueError(f"第 {idx} 条字幕的结束时间必须大于开始时间")

        result.append({
            "text": text,
            "position": position,
            "x": rect_x,
            "y": rect_y,
            "w": rect_w,
            "h": rect_h,
            "font_size": font_size,
            "bg_style": bg_style,
            "erase_mode": erase_mode,
            "text_color": text_color,
            "bg_color": bg_color,
            "bg_opacity": round(bg_opacity, 3),
            "start_sec": start_sec,
            "end_sec": end_sec,
        })
    return result


def has_visual_edits(
    masks: list[dict[str, Any]],
    crop: dict[str, float] | None,
    subtitles: list[dict[str, Any]],
) -> bool:
    return bool(masks) or bool(crop) or bool(subtitles)


def normalize_compose_options(raw: dict[str, Any]) -> dict[str, Any]:
    aspect_ratio = str(raw.get("aspect_ratio") or "1:1").strip()
    if aspect_ratio not in COMPOSE_ASPECT_RATIOS:
        raise ValueError("画幅仅支持 1:1、9:16 或 16:9")

    sec_raw = raw.get("seconds_per_image", 3.0)
    seconds_per_image = _finite_float(sec_raw, "单图展示时长")
    if seconds_per_image < 1.5 or seconds_per_image > 8.0:
        raise ValueError("单图展示时长需在 1.5 至 8 秒之间")

    transition = str(raw.get("transition") or "fade").strip().lower()
    if transition not in COMPOSE_TRANSITIONS:
        raise ValueError("转场效果仅支持淡入淡出、左滑、擦除或无转场")

    motion = str(raw.get("motion") or "ken_burns").strip().lower()
    if motion not in COMPOSE_MOTIONS:
        raise ValueError("运镜效果仅支持智能推拉摇移、缓慢放大或静止")

    fit_mode = str(raw.get("fit_mode") or "blur_fill").strip().lower()
    if fit_mode not in COMPOSE_FIT_MODES:
        raise ValueError("画面适配模式仅支持模糊背景填充、纯白留边或铺满裁切")

    audio_mode = str(raw.get("audio_mode") or "mute").strip().lower()
    if audio_mode not in {"mute", "replace_bgm"}:
        raise ValueError("图集合成视频的音频仅支持静音或背景音乐")

    subtitles = normalize_video_subtitles(raw.get("subtitles"))
    title_overlay = str(raw.get("title_overlay") or "").strip()
    if title_overlay and not subtitles:
        subtitles = normalize_video_subtitles([{"text": title_overlay, "position": "bottom", "bg_style": "bar"}])

    filename = str(raw.get("filename") or "").strip()[:180]
    framing = {}
    if raw.get("image_crops") is not None:
        crops, ids = raw["image_crops"], raw.get("image_ids", [])
        if not isinstance(crops, list) or len(crops) > MAX_COMPOSE_IMAGES or not isinstance(ids, list):
            raise ValueError("图集裁剪需要有序图片和裁剪列表")
        regions = [SlideCrop.model_validate(row) for row in crops]
        check_slide_crops(ids, regions)
        if regions:
            framing = {"image_ids": ids, "image_crops": [region.model_dump() for region in regions]}
    return {
        **framing,
        "aspect_ratio": aspect_ratio,
        "dimensions": COMPOSE_ASPECT_RATIOS[aspect_ratio],
        "seconds_per_image": round(seconds_per_image, 2),
        "transition": transition,
        "motion": motion,
        "fit_mode": fit_mode,
        "audio_mode": audio_mode,
        "subtitles": subtitles,
        "filename": filename,
    }


def slide_timing(count: int, duration: float, transition: str, fps: int = 25) -> tuple[int, int, int]:
    frames = int(duration * fps + 0.5)
    overlap = fps // 2 if count > 1 and transition != "none" else 0
    return frames, overlap, count * frames - (count - 1) * overlap
