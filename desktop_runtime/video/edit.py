"""视频画面二次编辑（打码遮罩 / 边缘裁剪 / 字幕叠加）与商品图集动态合成视频。"""
from __future__ import annotations

import io
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from erp_shared.video_contracts import MAX_COMPOSE_IMAGES, MIN_COMPOSE_IMAGES
from erp_shared.video_edit import VideoCut, slide_timing
from .tools import asset_path, run_media

_DEFAULT_FONT_PATH = asset_path("fonts", "NotoSansCJKsc-Regular.otf")
_FALLBACK_FONT_PATHS = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    cleaned = color.lstrip("#")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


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
            if _measure_text_width(draw, (current + token).rstrip(), font) <= max_width:
                current += token
            else:
                # 单个词或中文连续句超过行宽，按字符切分
                for ch in token:
                    if current and _measure_text_width(draw, (current + ch).rstrip(), font) > max_width:
                        lines.append(current.rstrip())
                        current = ch.lstrip()
                    else:
                        current += ch
        if current.strip():
            lines.append(current.strip())
    return lines or [text]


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
        lines = _wrap_subtitle_lines(draw, text, font, max(48.0, max_text_width - 4))
        line_gap = max(4, int(round(font_px * 0.22)))
        metrics: list[tuple[str, float, float]] = []
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font, stroke_width=2)
            lw = float(bbox[2] - bbox[0])
            lh = float(max(font_px, bbox[3] - bbox[1]))
            metrics.append((line, lw, lh))
        total_h = sum(m[2] for m in metrics) + line_gap * max(0, len(metrics) - 1)
        if (len(lines) <= 6 and (max_text_height is None or total_h <= max_text_height)
                and all(width <= max_text_width + 2 for _, width, _ in metrics)):
            return font, font_px, metrics, line_gap, total_h
        if font_px <= 16:
            raise ValueError("字幕超出可用排版区域，请缩短译文或扩大字幕区域")
        font_px = max(16, int(round(font_px * 0.86)))


def render_subtitle_overlay_png(
    subtitle: dict[str, Any],
    width: int,
    height: int,
    dest_path: Path,
) -> None:
    render_subtitle(subtitle, width, height).save(dest_path, format="PNG", optimize=False)


def render_subtitle(subtitle: dict[str, Any], width: int, height: int) -> Image.Image:
    """渲染透明图层。导出与本机成片抽检共用同一排版。"""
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
                ty = int(round(cursor_y)) - draw.textbbox((0, 0), line, font=font)[1]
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
            return canvas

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
            ty = int(round(cursor_y)) - draw.textbbox((0, 0), line, font=font)[1]
            draw.text(
                (tx, ty),
                line,
                font=font,
                fill=(text_r, text_g, text_b, 255),
                stroke_width=stroke_w,
                stroke_fill=(15, 15, 15, stroke_alpha),
            )
            cursor_y += lh + line_gap

        return canvas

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

    return canvas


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


def _slide_crop(options: dict, index: int) -> dict | None:
    if not options.get("image_crops"):
        return None
    key = options["image_ids"][index]
    return next((crop for crop in options["image_crops"] if crop["image_id"] == key), None)


def _prepare_slide_image(
    raw_bytes: bytes,
    target_size: tuple[int, int],
    *,
    fit_mode: str,
    oversample: float,
    dest_path: Path,
    crop: dict | None = None,
) -> tuple[int, int]:
    tw, th = target_size
    cw = max(2, int(round(tw * oversample / 2.0)) * 2)
    ch = max(2, int(round(th * oversample / 2.0)) * 2)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            img = ImageOps.exif_transpose(opened)
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            src = img
    except Exception as exc:
        raise ValueError("存在无法解析的商品图片，请更换图片后重试") from exc

    # 先按原图比例取景，前景与模糊背景共用同一范围，避免被排除的文字再次入画。
    if crop:
        x, y = crop["x"], crop["y"]
        box = (round(x * src.width), round(y * src.height),
               round((x + crop["w"]) * src.width), round((y + crop["h"]) * src.height))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            raise ValueError("图集裁剪区域太小，请保留更多商品画面")
        src = src.crop(box)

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
        # 为推拉摇移保留安全边距，避免商品边缘或图中文字在运动中出画。
        fg = ImageOps.contain(src, (round(cw * 0.94), round(ch * 0.94)), method=Image.Resampling.LANCZOS)
        ox = (cw - fg.width) // 2
        oy = (ch - fg.height) // 2
        if fg.mode == "RGBA":
            bg.paste(fg, (ox, oy), mask=fg.split()[3])
        else:
            bg.paste(fg, (ox, oy))
        canvas = bg

    canvas.save(dest_path, format="JPEG", quality=94, optimize=False)
    return src.size


def _slide_motion_filter(motion: str, index: int, frames: int) -> str:
    """在输出画幅上按浮点坐标采样，避免 zoompan 把慢速运镜截断到偶数像素。"""
    progress = f"on/{frames - 1}"
    direction = 0 if motion == "zoom_in" else index % 4
    if direction == 0:
        zoom = f"(1+0.05*{progress})"
    elif direction == 1:
        zoom = f"(1.05-0.05*{progress})"
    else:
        zoom = "1.028"

    def bounds(size: str, pan: bool) -> tuple[str, str]:
        # 取景框四角沿同一条直线运动，宽高比不变。平移从一端走到另一端。
        origin = f"({size}-{size}/{zoom})*" + (progress if pan else "0.5")
        return origin, f"{origin}+{size}/{zoom}"

    left, right = bounds("W", direction == 2)
    top, bottom = bounds("H", direction == 3)
    return (
        f"perspective=x0={left}:y0={top}:x1={right}:y1={top}:"
        f"x2={left}:y2={bottom}:x3={right}:y3={bottom}:"
        "sense=source:eval=frame:interpolation=cubic"
    )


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

    frames, overlap, total = slide_timing(count, dur, transition, fps)
    dur, td, total_duration = frames / fps, overlap / fps, total / fps
    with tempfile.TemporaryDirectory(dir=dest_path.parent, prefix="compose_vid_") as tmp:
        tmp_dir = Path(tmp)
        input_args: list[str] = []
        filter_parts: list[str] = []

        for idx, raw in enumerate(image_bytes_list):
            slide_path = tmp_dir / f"slide_{idx}.jpg"
            _prepare_slide_image(raw, (tw, th), fit_mode=fit_mode, oversample=1, dest_path=slide_path,
                                 crop=_slide_crop(options, idx))
            input_args.extend(["-framerate", str(fps), "-protocol_whitelist", "file", "-i", str(slide_path)])
            # 仅解码一次静态底图。循环帧共享输入，运镜仍由同一个 FFmpeg 进程完成。
            filters = ["format=yuv420p", f"loop=loop={frames - 1}:size=1:start=0"]
            if motion != "static":
                filters.append(_slide_motion_filter(motion, idx, frames))
            filter_parts.append(f"[{idx}:v]{','.join(filters)},setsar=1,settb=AVTB[s{idx}]")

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
                run_media(cmd, check=True, capture_output=True, timeout=300)
        except FileNotFoundError as exc:
            raise ValueError("本机视频组件缺失，请重新安装桌面客户端") from exc
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError("图集合成视频失败，请检查所选图片或调整参数后重试") from exc
