"""视频画面二次编辑（打码遮罩 / 边缘裁剪 / 字幕叠加）与商品图集动态合成视频。"""
from __future__ import annotations

import io
import math
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

MAX_VIDEO_MASKS = 60
MAX_VIDEO_SEGMENTS = 60
MAX_VIDEO_SUBTITLES = 60
MAX_COMPOSE_IMAGES = 12
MIN_COMPOSE_IMAGES = 1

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
_DEFAULT_FONT_PATH = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "NotoSansCJKsc-Regular.otf"
_FALLBACK_FONT_PATHS = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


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


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    cleaned = color.lstrip("#")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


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


def _enable_expr(start_sec: float | None, end_sec: float | None) -> str:
    if start_sec is not None and end_sec is not None:
        return f"gte(t,{start_sec:.3f})*lt(t,{end_sec:.3f})"
    if start_sec is not None:
        return f"gte(t,{start_sec:.3f})"
    if end_sec is not None:
        return f"lt(t,{end_sec:.3f})"
    return ""


def _load_subtitle_font(pixel_size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [str(_DEFAULT_FONT_PATH), *_FALLBACK_FONT_PATHS]
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, pixel_size)
            except OSError:
                continue
    return ImageFont.load_default()


def _measure_text_width(draw: ImageDraw.ImageDraw, text: str, font: Any) -> float:
    if not text:
        return 0.0
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(bbox[2] - bbox[0])


def _wrap_subtitle_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    max_width: float,
    max_lines: int = 4,
) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines():
        para = paragraph.strip()
        if not para:
            continue
        # 优先按空格分词（适配俄语/西语/英语），遇到超长词或连续中文按字符切分。
        tokens = re.findall(r"\S+\s*", para)
        current = ""
        for token in tokens:
            candidate = (current + token).rstrip()
            if current and _measure_text_width(draw, candidate, font) > max_width:
                lines.append(current.rstrip())
                current = ""
                if len(lines) >= max_lines:
                    return lines
            if _measure_text_width(draw, (current + token).rstrip(), font) <= max_width:
                current += token
            else:
                # 单个词或中文连续句超过行宽，按字符切分
                for ch in token:
                    if current and _measure_text_width(draw, (current + ch).rstrip(), font) > max_width:
                        lines.append(current.rstrip())
                        current = ch.lstrip()
                        if len(lines) >= max_lines:
                            return lines
                    else:
                        current += ch
        if current.strip():
            lines.append(current.strip())
        if len(lines) >= max_lines:
            break
    return lines[:max_lines] or [text[:40]]


def _layout_subtitle_in_box(
    draw: ImageDraw.ImageDraw,
    text: str,
    start_font_px: int,
    max_text_width: float,
    max_text_height: float | None,
) -> tuple[Any, int, list[tuple[str, float, float]], int, float]:
    font_px = start_font_px
    while True:
        font = _load_subtitle_font(font_px)
        lines = _wrap_subtitle_lines(draw, text, font, max(48.0, max_text_width), max_lines=6)
        line_gap = max(4, int(round(font_px * 0.22)))
        metrics: list[tuple[str, float, float]] = []
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font, stroke_width=2)
            lw = float(bbox[2] - bbox[0])
            lh = float(max(font_px, bbox[3] - bbox[1]))
            metrics.append((line, lw, lh))
        total_h = sum(m[2] for m in metrics) + line_gap * max(0, len(metrics) - 1)
        if max_text_height is None or total_h <= max_text_height or font_px <= 16:
            return font, font_px, metrics, line_gap, total_h
        font_px = max(16, int(round(font_px * 0.86)))


def render_subtitle_overlay_png(
    subtitle: dict[str, Any],
    width: int,
    height: int,
    dest_path: Path,
) -> None:
    """使用 Pillow 将单条字幕渲染为透明底 PNG，支持精确画布矩形区域与多语言排版。"""
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    short_edge = min(width, height)
    scale_map = {"small": 0.036, "medium": 0.048, "large": 0.062}
    base_font_px = max(20, min(96, int(round(short_edge * scale_map.get(subtitle["font_size"], 0.048)))))

    bg_style = subtitle["bg_style"]
    bg_r, bg_g, bg_b = _hex_to_rgb(subtitle["bg_color"])
    bg_a = int(round(max(0.0, min(1.0, float(subtitle["bg_opacity"]))) * 255))
    text_r, text_g, text_b = _hex_to_rgb(subtitle["text_color"])

    has_rect = (
        subtitle.get("x") is not None
        and subtitle.get("y") is not None
        and subtitle.get("w") is not None
        and subtitle.get("h") is not None
    )

    if has_rect:
        left_x = int(round(max(0.0, float(subtitle["x"]) * width)))
        top_y = int(round(max(0.0, float(subtitle["y"]) * height)))
        box_w = max(40, int(round(float(subtitle["w"]) * width)))
        box_h = max(28, int(round(float(subtitle["h"]) * height)))
        right_x = min(width, left_x + box_w)
        bottom_y = min(height, top_y + box_h)
        box_w = max(40, right_x - left_x)
        box_h = max(28, bottom_y - top_y)

        if bg_style == "outline":
            # 无底描边译文不受原单行中文字幕扁框高度压迫，围绕原框中心适度放宽排版区以保持外语双行字号清晰
            cx = (left_x + right_x) / 2.0
            cy = (top_y + bottom_y) / 2.0
            margin_x = max(16, int(round(width * 0.04)))
            margin_y = max(12, int(round(height * 0.03)))
            layout_w = min(width - margin_x * 2, max(box_w, int(round(width * 0.84))))
            layout_h = min(height - margin_y * 2, max(box_h, int(round(short_edge * 0.16))))
            layout_left = int(round(max(margin_x, min(width - margin_x - layout_w, cx - layout_w / 2.0))))
            layout_top = int(round(max(margin_y, min(height - margin_y - layout_h, cy - layout_h / 2.0))))
            pad_x = max(8, min(20, int(round(layout_w * 0.03))))
            pad_y = max(4, min(14, int(round(layout_h * 0.08))))
            font, font_px, line_metrics, line_gap, total_text_h = _layout_subtitle_in_box(
                draw,
                subtitle["text"],
                base_font_px,
                max(64.0, layout_w - pad_x * 2),
                max(28.0, layout_h - pad_y * 2),
            )
            stroke_w = max(2, int(round(font_px * 0.09)))
            shadow_offset = max(2, int(round(font_px * 0.055)))
            cursor_y = layout_top + max(pad_y, (layout_h - total_text_h) / 2.0)
            for line, lw, lh in line_metrics:
                tx = int(round(layout_left + max(pad_x, (layout_w - lw) / 2.0)))
                ty = int(round(cursor_y))
                draw.text(
                    (tx + shadow_offset, ty + shadow_offset),
                    line,
                    font=font,
                    fill=(0, 0, 0, 155),
                )
                draw.text(
                    (tx, ty),
                    line,
                    font=font,
                    fill=(text_r, text_g, text_b, 255),
                    stroke_width=stroke_w,
                    stroke_fill=(15, 15, 15, 245),
                )
                cursor_y += lh + line_gap
            canvas.save(dest_path, format="PNG", optimize=False)
            return

        pad_x = max(10, min(28, int(round(box_w * 0.05))))
        pad_y = max(6, min(20, int(round(box_h * 0.12))))
        font, font_px, line_metrics, line_gap, total_text_h = _layout_subtitle_in_box(
            draw,
            subtitle["text"],
            min(base_font_px, max(16, int(round(box_h * 0.62)))),
            max(48.0, box_w - pad_x * 2),
            max(20.0, box_h - pad_y * 2),
        )

        if bg_style == "solid_bar":
            draw.rectangle([left_x, top_y, right_x, bottom_y], fill=(bg_r, bg_g, bg_b, bg_a))
        elif bg_style == "bar":
            radius = max(6, min(18, int(round(min(box_w, box_h) * 0.16))))
            draw.rounded_rectangle([left_x, top_y, right_x, bottom_y], radius=radius, fill=(bg_r, bg_g, bg_b, bg_a))

        stroke_w = max(1, int(round(font_px * 0.03)))
        stroke_alpha = 130
        cursor_y = top_y + max(pad_y, (box_h - total_text_h) / 2.0)
        for line, lw, lh in line_metrics:
            tx = int(round(left_x + max(pad_x, (box_w - lw) / 2.0)))
            ty = int(round(cursor_y))
            draw.text(
                (tx, ty),
                line,
                font=font,
                fill=(text_r, text_g, text_b, 255),
                stroke_width=stroke_w,
                stroke_fill=(15, 15, 15, stroke_alpha),
            )
            cursor_y += lh + line_gap

        canvas.save(dest_path, format="PNG", optimize=False)
        return

    horiz_margin = max(24, int(round(width * 0.05)))
    pad_x = max(18, int(round(base_font_px * 0.55)))
    pad_y = max(12, int(round(base_font_px * 0.36)))
    font, font_px, line_metrics, line_gap, total_text_h = _layout_subtitle_in_box(
        draw,
        subtitle["text"],
        base_font_px,
        max(120.0, width - horiz_margin * 2 - pad_x * 2),
        None,
    )

    max_line_w = max(m[1] for m in line_metrics)
    box_h = total_text_h + pad_y * 2

    if subtitle.get("y") is not None:
        center_y = height * float(subtitle["y"])
    elif subtitle["position"] == "top":
        center_y = max(box_h / 2 + height * 0.05, height * 0.12)
    elif subtitle["position"] == "center":
        center_y = height * 0.5
    else:
        center_y = min(height - box_h / 2 - height * 0.05, height * 0.87)

    top_y = int(round(max(8.0, min(height - box_h - 8.0, center_y - box_h / 2.0))))
    bottom_y = int(round(min(height - 4.0, top_y + box_h)))

    if bg_style == "solid_bar":
        draw.rectangle([0, top_y, width, bottom_y], fill=(bg_r, bg_g, bg_b, bg_a))
    elif bg_style == "bar":
        box_w = min(width - horiz_margin * 2, max_line_w + pad_x * 2)
        left_x = int(round((width - box_w) / 2.0))
        right_x = int(round(left_x + box_w))
        radius = max(8, int(round(font_px * 0.28)))
        draw.rounded_rectangle([left_x, top_y, right_x, bottom_y], radius=radius, fill=(bg_r, bg_g, bg_b, bg_a))

    stroke_w = max(2, int(round(font_px * 0.075))) if bg_style == "outline" else max(1, int(round(font_px * 0.03)))
    stroke_alpha = 235 if bg_style == "outline" else 130

    cursor_y = top_y + pad_y
    for line, lw, lh in line_metrics:
        tx = int(round((width - lw) / 2.0))
        draw.text(
            (tx, int(round(cursor_y))),
            line,
            font=font,
            fill=(text_r, text_g, text_b, 255),
            stroke_width=stroke_w,
            stroke_fill=(0, 0, 0, stroke_alpha),
        )
        cursor_y += lh + line_gap

    canvas.save(dest_path, format="PNG", optimize=False)


def _remap_subtitle_for_crop(subtitle: dict[str, Any], crop: dict[str, float] | None) -> dict[str, Any] | None:
    """将原视频坐标系下的字幕矩形精确映射到裁剪后的画面坐标系。"""
    if not crop:
        return subtitle
    if (
        subtitle.get("x") is None
        or subtitle.get("y") is None
        or subtitle.get("w") is None
        or subtitle.get("h") is None
    ):
        return subtitle
    cl = crop["left"]
    ct = crop["top"]
    cw = max(0.05, 1.0 - crop["left"] - crop["right"])
    ch = max(0.05, 1.0 - crop["top"] - crop["bottom"])

    sx1 = float(subtitle["x"])
    sy1 = float(subtitle["y"])
    sx2 = sx1 + float(subtitle["w"])
    sy2 = sy1 + float(subtitle["h"])

    # 与裁剪保留区求交并归一化到裁剪后画幅
    ix1 = max(cl, min(cl + cw, sx1))
    iy1 = max(ct, min(ct + ch, sy1))
    ix2 = max(cl, min(cl + cw, sx2))
    iy2 = max(ct, min(ct + ch, sy2))
    if (ix2 - ix1) / cw < 0.02 or (iy2 - iy1) / ch < 0.02:
        return None
    return {
        **subtitle,
        "x": round((ix1 - cl) / cw, 4),
        "y": round((iy1 - ct) / ch, 4),
        "w": round((ix2 - ix1) / cw, 4),
        "h": round((iy2 - iy1) / ch, 4),
    }


def _write_feathered_alpha_mask(
    mw: int,
    mh: int,
    dx: int,
    dy: int,
    dw: int,
    dh: int,
    feather_radius: int,
    dest_path: Path,
) -> None:
    """生成边缘平滑渐变羽化的灰度蒙版 PNG，消除补齐/模糊区域的生硬矩形切边。"""
    mask_img = Image.new("L", (mw, mh), 0)
    mdraw = ImageDraw.Draw(mask_img)
    radius = max(4, min(14, int(round(min(dw, dh) * 0.16))))
    mdraw.rounded_rectangle([dx, dy, dx + dw, dy + dh], radius=radius, fill=255)
    if feather_radius > 0:
        mask_img = mask_img.filter(ImageFilter.GaussianBlur(radius=feather_radius))
    mask_img.save(dest_path, format="PNG", optimize=False)


def build_video_edit_filter_graph(
    *,
    in_width: int,
    in_height: int,
    target_dimensions_fn: Any,
    masks: list[dict[str, Any]],
    crop: dict[str, float] | None,
    subtitles: list[dict[str, Any]],
    tmp_dir: Path,
    hdr: bool,
    first_subtitle_input_index: int,
    cut: VideoCut | None = None,
) -> tuple[str, list[str], list[Path], tuple[int, int]]:
    """构建 FFmpeg filter_complex 画面处理图，并返回最终输出流标签与所有辅助图层路径。"""
    parts: list[str] = []
    extra_input_args: list[str] = []
    extra_asset_paths: list[Path] = []
    next_inp_idx = first_subtitle_input_index
    cur = "0:v"
    if cut:
        parts.append(f"[{cur}]{cut.video_filter()}[cut_video]")
        cur = "cut_video"

    # 合并非 inpaint 的打码区域与字幕自带的原字遮挡区域（inpaint 由 video_inpaint_service 在前期无痕修补）
    erase_jobs: list[dict[str, Any]] = [
        mask for mask in masks if str(mask.get("style") or "").strip().lower() != "inpaint"
    ]
    for sub in subtitles:
        erase_mode = str(sub.get("erase_mode") or "none").strip().lower()
        if (
            erase_mode in {"blur", "mosaic", "solid", "delogo"}
            and sub.get("x") is not None
            and sub.get("y") is not None
            and sub.get("w") is not None
            and sub.get("h") is not None
        ):
            erase_jobs.append({
                "x": float(sub["x"]),
                "y": float(sub["y"]),
                "w": float(sub["w"]),
                "h": float(sub["h"]),
                "style": erase_mode,
                "strength": 2,
                "color": str(sub.get("bg_color") or "#000000"),
                "opacity": 0.92 if erase_mode == "solid" else 0.82,
                "start_sec": sub.get("start_sec"),
                "end_sec": sub.get("end_sec"),
            })

    # 1. 打码 / 羽化高斯模糊 / 遮罩（按原视频坐标系定位）
    for idx, mask in enumerate(erase_jobs):
        px = max(0, min(in_width - 4, int(round(mask["x"] * in_width))))
        py = max(0, min(in_height - 4, int(round(mask["y"] * in_height))))
        pw = max(4, min(in_width - px, int(round(mask["w"] * in_width))))
        ph = max(4, min(in_height - py, int(round(mask["h"] * in_height))))
        pw = max(4, (pw // 2) * 2)
        ph = max(4, (ph // 2) * 2)
        px = max(0, min(in_width - pw, (px // 2) * 2))
        py = max(0, min(in_height - ph, (py // 2) * 2))

        enable = _enable_expr(mask["start_sec"], mask["end_sec"])
        enable_opt = f":enable='{enable}'" if enable else ""
        nxt = f"vm{idx}"
        style = mask["style"]
        strength = int(mask["strength"])

        if style == "solid":
            hex_rgb = mask["color"].lstrip("#")
            parts.append(
                f"[{cur}]drawbox=x={px}:y={py}:w={pw}:h={ph}:color=0x{hex_rgb}@{mask['opacity']:.2f}:t=fill{enable_opt}[{nxt}]"
            )
        elif style == "delogo":
            dx = max(1, min(in_width - 5, px))
            dy = max(1, min(in_height - 5, py))
            dw = max(4, min(in_width - 1 - dx, pw))
            dh = max(4, min(in_height - 1 - dy, ph))
            if enable:
                parts.append(
                    f"[{cur}]split=2[dlb{idx}][dlt{idx}];"
                    f"[dlt{idx}]delogo=x={dx}:y={dy}:w={dw}:h={dh}[dlf{idx}];"
                    f"[dlb{idx}][dlf{idx}]overlay=0:0{enable_opt}[{nxt}]"
                )
            else:
                parts.append(f"[{cur}]delogo=x={dx}:y={dy}:w={dw}:h={dh}[{nxt}]")
        elif style == "mosaic":
            block = {1: 12, 2: 20, 3: 32}.get(strength, 20)
            sw = max(2, pw // block)
            sh = max(2, ph // block)
            parts.append(
                f"[{cur}]split=2[mb{idx}][mc{idx}];"
                f"[mc{idx}]crop={pw}:{ph}:{px}:{py},scale={sw}:{sh}:flags=area,scale={pw}:{ph}:flags=neighbor[mo{idx}];"
                f"[mb{idx}][mo{idx}]overlay={px}:{py}{enable_opt}[{nxt}]"
            )
        else:  # blur（带边缘柔和羽化的高斯模糊）
            pad = max(6, min(14, int(round(min(pw, ph) * 0.14))))
            mx = max(0, ((px - pad) // 2) * 2)
            my = max(0, ((py - pad) // 2) * 2)
            mx2 = min(in_width, ((px + pw + pad + 1) // 2) * 2)
            my2 = min(in_height, ((py + ph + pad + 1) // 2) * 2)
            mw = max(12, ((mx2 - mx) // 2) * 2)
            mh = max(12, ((my2 - my) // 2) * 2)
            mx = max(0, min(in_width - mw, mx))
            my = max(0, min(in_height - mh, my))
            dx = max(0, min(mw - 4, px - mx))
            dy = max(0, min(mh - 4, py - my))
            dw = max(4, min(mw - dx, pw))
            dh = max(4, min(mh - dy, ph))

            feather_path = tmp_dir / f"feather_blur_{idx}.png"
            feather_r = max(3, min(7, pad // 2))
            _write_feathered_alpha_mask(mw, mh, dx, dy, dw, dh, feather_r, feather_path)
            extra_asset_paths.append(feather_path)
            extra_input_args.extend(["-protocol_whitelist", "file", "-i", str(feather_path)])
            mask_inp_idx = next_inp_idx
            next_inp_idx += 1

            sigma = {1: 10, 2: 18, 3: 28}.get(strength, 18)
            parts.append(
                f"[{cur}]split=2[bb{idx}][bc{idx}];"
                f"[bc{idx}]crop={mw}:{mh}:{mx}:{my},gblur=sigma={sigma}:steps=2,format=rgba[bo{idx}];"
                f"[{mask_inp_idx}:v]format=gray[ba{idx}];"
                f"[bo{idx}][ba{idx}]alphamerge=eof_action=repeat:shortest=0[bf{idx}];"
                f"[bb{idx}][bf{idx}]overlay={mx}:{my}:format=auto{enable_opt}[{nxt}]"
            )
        cur = nxt

    # 2. 安全边缘裁剪
    cur_w, cur_h = in_width, in_height
    if crop:
        cx = max(0, (int(round(crop["left"] * in_width)) // 2) * 2)
        cy = max(0, (int(round(crop["top"] * in_height)) // 2) * 2)
        cw = max(32, (int(round((1.0 - crop["left"] - crop["right"]) * in_width)) // 2) * 2)
        ch = max(32, (int(round((1.0 - crop["top"] - crop["bottom"]) * in_height)) // 2) * 2)
        cw = min(cw, ((in_width - cx) // 2) * 2)
        ch = min(ch, ((in_height - cy) // 2) * 2)
        if cw < 32 or ch < 32:
            raise ValueError("裁剪后画面尺寸过小，请缩小裁剪比例")
        parts.append(f"[{cur}]crop={cw}:{ch}:{cx}:{cy}[vcrop]")
        cur = "vcrop"
        cur_w, cur_h = cw, ch

    # 3. 合规尺寸缩放与色彩空间转换
    tw, th = target_dimensions_fn(cur_w, cur_h)
    norm_chain: list[str] = []
    if (tw, th) != (cur_w, cur_h):
        norm_chain.append(f"scale={tw}:{th}:flags=lanczos")
    norm_chain.append("setsar=1")
    if hdr:
        norm_chain.append("colorspace=all=bt709:iall=bt2020:fast=1")
    parts.append(f"[{cur}]{','.join(norm_chain)}[vnorm]")
    cur = "vnorm"

    # 4. Pillow 渲染字幕图层并用 overlay 叠加（若有裁剪，自动将原画布字幕矩形重映射到裁切后画幅）
    for idx, raw_sub in enumerate(subtitles):
        sub = _remap_subtitle_for_crop(raw_sub, crop)
        if sub is None:
            continue
        png_path = tmp_dir / f"subtitle_{idx}.png"
        render_subtitle_overlay_png(sub, tw, th, png_path)
        extra_asset_paths.append(png_path)
        extra_input_args.extend(["-protocol_whitelist", "file", "-i", str(png_path)])
        inp_idx = next_inp_idx
        next_inp_idx += 1
        enable = _enable_expr(sub["start_sec"], sub["end_sec"])
        enable_opt = f":enable='{enable}'" if enable else ""
        nxt = f"vsub{idx}"
        parts.append(f"[{cur}][{inp_idx}:v]overlay=0:0:format=auto{enable_opt}[{nxt}]")
        cur = nxt

    parts.append(f"[{cur}]format=yuv420p[vout]")
    return ";".join(parts), extra_input_args, extra_asset_paths, (tw, th)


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
    return {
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


def _prepare_slide_image(
    raw_bytes: bytes,
    target_size: tuple[int, int],
    *,
    fit_mode: str,
    oversample: float,
    dest_path: Path,
) -> None:
    tw, th = target_size
    cw = max(2, int(round(tw * oversample / 2.0)) * 2)
    ch = max(2, int(round(th * oversample / 2.0)) * 2)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            img = ImageOps.exif_transpose(opened)
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            src = img.copy()
    except Exception as exc:
        raise ValueError("存在无法解析的商品图片，请更换图片后重试") from exc

    if fit_mode == "cover":
        if src.mode == "RGBA":
            bg = Image.new("RGB", src.size, (255, 255, 255))
            bg.paste(src, mask=src.split()[3])
            src_rgb = bg
        else:
            src_rgb = src
        canvas = ImageOps.fit(src_rgb, (cw, ch), method=Image.Resampling.LANCZOS)
    elif fit_mode == "white_pad":
        canvas = Image.new("RGB", (cw, ch), (255, 255, 255))
        pad_w = max(2, int(round(cw * 0.94)))
        pad_h = max(2, int(round(ch * 0.94)))
        fg = ImageOps.contain(src, (pad_w, pad_h), method=Image.Resampling.LANCZOS)
        ox = (cw - fg.width) // 2
        oy = (ch - fg.height) // 2
        if fg.mode == "RGBA":
            canvas.paste(fg, (ox, oy), mask=fg.split()[3])
        else:
            canvas.paste(fg, (ox, oy))
    else:  # blur_fill
        if src.mode == "RGBA":
            base_rgb = Image.new("RGB", src.size, (245, 245, 245))
            base_rgb.paste(src, mask=src.split()[3])
        else:
            base_rgb = src
        bg = ImageOps.fit(base_rgb, (cw, ch), method=Image.Resampling.BILINEAR)
        blur_radius = max(18, min(cw, ch) // 34)
        bg = bg.filter(ImageFilter.GaussianBlur(radius=blur_radius))
        bg = ImageEnhance.Brightness(bg).enhance(0.84)
        fg = ImageOps.contain(src, (cw, ch), method=Image.Resampling.LANCZOS)
        ox = (cw - fg.width) // 2
        oy = (ch - fg.height) // 2
        if fg.mode == "RGBA":
            bg.paste(fg, (ox, oy), mask=fg.split()[3])
        else:
            bg.paste(fg, (ox, oy))
        canvas = bg

    canvas.save(dest_path, format="JPEG", quality=94, optimize=False)


def render_composed_images_mp4(
    image_bytes_list: list[bytes],
    dest_path: Path,
    options: dict[str, Any],
    *,
    bgm_path: Path | None,
    bgm_audio_filter_fn: Any,
    transcode_slots: Any,
) -> None:
    """将多张商品图合成 H.264 / 25fps / bt709 合规 MP4。"""
    count = len(image_bytes_list)
    if count < MIN_COMPOSE_IMAGES or count > MAX_COMPOSE_IMAGES:
        raise ValueError(f"请选择 {MIN_COMPOSE_IMAGES} 至 {MAX_COMPOSE_IMAGES} 张图片合成视频")

    tw, th = options["dimensions"]
    fps = 25
    dur = float(options["seconds_per_image"])
    motion = options["motion"]
    transition = options["transition"]
    fit_mode = options["fit_mode"]
    audio_mode = options["audio_mode"]
    subtitles = options["subtitles"]

    if audio_mode == "replace_bgm" and (bgm_path is None or not bgm_path.is_file()):
        raise ValueError("请选择有效的背景音乐")

    td = min(0.5, round(dur / 3.0, 2)) if (count >= 2 and transition != "none") else 0.0
    total_duration = round(count * dur - max(0, count - 1) * td, 3)
    frames = max(fps, int(round(dur * fps)))
    denom = max(1, frames - 1)
    oversample = 1.0 if motion == "static" else 1.25

    with tempfile.TemporaryDirectory(prefix="compose_vid_") as tmp:
        tmp_dir = Path(tmp)
        input_args: list[str] = []
        filter_parts: list[str] = []

        for idx, raw in enumerate(image_bytes_list):
            slide_path = tmp_dir / f"slide_{idx}.jpg"
            _prepare_slide_image(raw, (tw, th), fit_mode=fit_mode, oversample=oversample, dest_path=slide_path)
            if motion == "static":
                input_args.extend([
                    "-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}",
                    "-protocol_whitelist", "file", "-i", str(slide_path),
                ])
                filter_parts.append(
                    f"[{idx}:v]scale={tw}:{th}:flags=lanczos,setsar=1,fps={fps},settb=AVTB,format=yuv420p[s{idx}]"
                )
            else:
                input_args.extend(["-protocol_whitelist", "file", "-i", str(slide_path)])
                if motion == "zoom_in" or (motion == "ken_burns" and idx % 4 == 0):
                    z_expr = f"1+0.10*min(1,on/{denom})"
                    x_expr = "iw/2-(iw/zoom/2)"
                    y_expr = "ih/2-(ih/zoom/2)"
                elif idx % 4 == 1:
                    z_expr = f"max(1,1.10-0.10*min(1,on/{denom}))"
                    x_expr = "iw/2-(iw/zoom/2)"
                    y_expr = "ih/2-(ih/zoom/2)"
                elif idx % 4 == 2:
                    z_expr = "1.08"
                    x_expr = f"(iw-iw/zoom)*min(1,on/{denom})"
                    y_expr = "ih/2-(ih/zoom/2)"
                else:
                    z_expr = "1.08"
                    x_expr = "iw/2-(iw/zoom/2)"
                    y_expr = f"(ih-ih/zoom)*min(1,on/{denom})"
                filter_parts.append(
                    f"[{idx}:v]zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={tw}x{th}:fps={fps},"
                    f"setsar=1,fps={fps},settb=AVTB,format=yuv420p[s{idx}]"
                )

        if count == 1:
            cur = "s0"
        elif transition == "none":
            concat_inputs = "".join(f"[s{i}]" for i in range(count))
            filter_parts.append(f"{concat_inputs}concat=n={count}:v=1:a=0[vcat]")
            cur = "vcat"
        else:
            cur = "s0"
            for idx in range(1, count):
                offset = max(0.1, round(idx * (dur - td), 3))
                nxt = f"vx{idx}"
                filter_parts.append(
                    f"[{cur}][s{idx}]xfade=transition={transition}:duration={td:.3f}:offset={offset:.3f}[{nxt}]"
                )
                cur = nxt

        next_input_index = count
        audio_args: list[str] = ["-an"]
        if audio_mode == "replace_bgm" and bgm_path is not None:
            input_args.extend(["-stream_loop", "-1", "-protocol_whitelist", "file", "-i", str(bgm_path)])
            bgm_idx = next_input_index
            next_input_index += 1
            audio_args = [
                "-map", f"{bgm_idx}:a:0",
                "-af", bgm_audio_filter_fn(total_duration),
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                "-t", f"{total_duration:.3f}",
            ]

        for s_idx, sub in enumerate(subtitles):
            png_path = tmp_dir / f"compose_sub_{s_idx}.png"
            render_subtitle_overlay_png(sub, tw, th, png_path)
            input_args.extend(["-protocol_whitelist", "file", "-i", str(png_path)])
            inp_idx = next_input_index
            next_input_index += 1
            enable = _enable_expr(sub["start_sec"], sub["end_sec"])
            enable_opt = f":enable='{enable}'" if enable else ""
            nxt = f"vcsub{s_idx}"
            filter_parts.append(f"[{cur}][{inp_idx}:v]overlay=0:0:format=auto{enable_opt}[{nxt}]")
            cur = nxt

        filter_parts.append(f"[{cur}]format=yuv420p[vout]")

        cmd = [
            "ffmpeg",
            "-nostdin",
            "-v", "error",
            *input_args,
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vout]",
            "-r", str(fps),
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "veryfast",
            "-crf", "23",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
            "-colorspace", "bt709",
            *audio_args,
            "-t", f"{total_duration:.3f}",
            "-movflags", "+faststart",
            "-y", str(dest_path),
        ]
        try:
            with transcode_slots:
                subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        except FileNotFoundError as exc:
            raise ValueError("视频服务缺少 FFmpeg 或 ffprobe，请联系管理员安装") from exc
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError("图集合成视频失败，请检查所选图片或调整参数后重试") from exc


__all__ = [
    "COMPOSE_ASPECT_RATIOS",
    "COMPOSE_FIT_MODES",
    "COMPOSE_MOTIONS",
    "COMPOSE_TRANSITIONS",
    "MAX_COMPOSE_IMAGES",
    "MAX_VIDEO_MASKS",
    "MAX_VIDEO_SUBTITLES",
    "MIN_COMPOSE_IMAGES",
    "VIDEO_MASK_STYLES",
    "VIDEO_SUBTITLE_BG_STYLES",
    "VIDEO_SUBTITLE_ERASE_MODES",
    "VIDEO_SUBTITLE_FONT_SIZES",
    "VIDEO_SUBTITLE_POSITIONS",
    "build_video_edit_filter_graph",
    "VideoCut",
    "has_visual_edits",
    "normalize_compose_options",
    "normalize_video_crop",
    "normalize_video_masks",
    "normalize_video_segments",
    "normalize_video_subtitles",
    "render_composed_images_mp4",
    "render_subtitle_overlay_png",
]
