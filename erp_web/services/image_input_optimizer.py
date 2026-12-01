"""生图参考素材预处理：保留素材池无损原图，仅压缩发送副本以降低多跳传输与代理耗时。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

MAX_RAW_IMAGE_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_EDGE = 1280
DEFAULT_JPEG_QUALITY = 88
PASSTHROUGH_BYTES_THRESHOLD = 250 * 1024
_SUPPORTED_MIMES = {"image/png", "image/jpeg", "image/webp"}


def optimize_reference_image(
    path: Path,
    *,
    max_edge: int = DEFAULT_MAX_EDGE,
    quality: int = DEFAULT_JPEG_QUALITY,
) -> tuple[bytes, str]:
    """返回适合直接送给生图模型/Canvas 的图片字节与 MIME，绝不修改磁盘原文件。"""
    if not path.is_file():
        raise ValueError("参考素材文件不存在。")
    size = path.stat().st_size
    if size <= 0 or size > MAX_RAW_IMAGE_BYTES:
        raise ValueError("参考素材为空或超过 20 MB。")

    raw = path.read_bytes()
    with Image.open(BytesIO(raw)) as opened:
        original_format = opened.format
        mime = Image.MIME.get(original_format, "")
        if mime not in _SUPPORTED_MIMES:
            raise ValueError("参考素材仅支持 PNG、JPEG 和 WebP 格式。")
        image = ImageOps.exif_transpose(opened)
        width, height = image.size
        # 已足够紧凑且尺寸合规的图片原样直通，免去重复编解码损耗。
        if max(width, height) <= max_edge and len(raw) <= PASSTHROUGH_BYTES_THRESHOLD:
            return raw, mime
        if max(width, height) > max_edge:
            scale = max_edge / float(max(width, height))
            resized_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
            image = image.resize(resized_size, Image.Resampling.LANCZOS)
        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, (255, 255, 255))
            canvas.paste(rgba, mask=rgba.split()[-1])
            rgb = canvas
        elif image.mode != "RGB":
            rgb = image.convert("RGB")
        else:
            rgb = image
        buffer = BytesIO()
        rgb.save(buffer, format="JPEG", quality=quality, optimize=True)
        compressed = buffer.getvalue()

    if len(compressed) < len(raw) or max(width, height) > max_edge:
        return compressed, "image/jpeg"
    return raw, mime


def aspect_ratio_value(aspect_ratio: str) -> float | None:
    text = str(aspect_ratio or "").strip()
    if ":" not in text:
        return None
    left, right = text.split(":", 1)
    if not (left.isdigit() and right.isdigit()):
        return None
    w, h = int(left), int(right)
    if w <= 0 or h <= 0:
        return None
    return w / float(h)


def source_image_aspect_ratio(path: Path | None) -> float | None:
    """读取本地图片实际宽高比（考虑 EXIF 方向）；读取失败返回 None。"""
    if path is None or not path.is_file():
        return None
    try:
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened)
            w, h = image.size
            if w > 0 and h > 0:
                return w / float(h)
    except Exception:
        return None
    return None


def expand_clean_studio_image_to_square(
    raw_bytes: bytes,
    *,
    mime: str = "image/jpeg",
    min_border_luma: float = 220.0,
    max_border_std: float = 18.0,
    quality: int = 92,
) -> tuple[bytes, int, int, bool]:
    """将干净亮色影棚竖图（如 3:4）按行平滑延展左右边缘至 1:1 方图，无硬接缝且不裁切主体。

    若图片已是方图/横图，或左右边缘并非均匀亮色影棚底（避免误伤深色/复杂背景图），原样返回。
    """
    if not raw_bytes:
        return raw_bytes, 0, 0, False
    with Image.open(BytesIO(raw_bytes)) as opened:
        image = ImageOps.exif_transpose(opened)
        width, height = image.size
        if width <= 0 or height <= 0 or width >= height:
            return raw_bytes, width, height, False
        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, (255, 255, 255))
            rgb.paste(rgba, mask=rgba.split()[-1])
        elif image.mode != "RGB":
            rgb = image.convert("RGB")
        else:
            rgb = image.copy()

    px = rgb.load()
    strip_w = min(4, width)
    left_raw: list[tuple[float, float, float]] = []
    right_raw: list[tuple[float, float, float]] = []
    left_lumas: list[float] = []
    right_lumas: list[float] = []
    for y in range(height):
        lr = sum(px[x, y][0] for x in range(strip_w)) / strip_w
        lg = sum(px[x, y][1] for x in range(strip_w)) / strip_w
        lb = sum(px[x, y][2] for x in range(strip_w)) / strip_w
        rr = sum(px[width - 1 - x, y][0] for x in range(strip_w)) / strip_w
        rg = sum(px[width - 1 - x, y][1] for x in range(strip_w)) / strip_w
        rb = sum(px[width - 1 - x, y][2] for x in range(strip_w)) / strip_w
        left_raw.append((lr, lg, lb))
        right_raw.append((rr, rg, rb))
        left_lumas.append(0.299 * lr + 0.587 * lg + 0.114 * lb)
        right_lumas.append(0.299 * rr + 0.587 * rg + 0.114 * rb)

    def _median_and_std(values: list[float]) -> tuple[float, float]:
        ordered = sorted(values)
        median = ordered[len(ordered) // 2]
        mean = sum(values) / len(values)
        var = sum((v - mean) ** 2 for v in values) / len(values)
        return median, var ** 0.5

    l_med, l_std = _median_and_std(left_lumas)
    r_med, r_std = _median_and_std(right_lumas)
    if min(l_med, r_med) < min_border_luma or max(l_std, r_std) > max_border_std:
        return raw_bytes, width, height, False

    def _vertical_smooth(rows: list[tuple[float, float, float]], radius: int = 7) -> list[tuple[int, int, int]]:
        n_rows = len(rows)
        out: list[tuple[int, int, int]] = []
        for y in range(n_rows):
            lo = max(0, y - radius)
            hi = min(n_rows, y + radius + 1)
            cnt = hi - lo
            out.append((
                int(round(sum(rows[i][0] for i in range(lo, hi)) / cnt)),
                int(round(sum(rows[i][1] for i in range(lo, hi)) / cnt)),
                int(round(sum(rows[i][2] for i in range(lo, hi)) / cnt)),
            ))
        return out

    left_smooth = _vertical_smooth(left_raw)
    right_smooth = _vertical_smooth(right_raw)
    side = height
    left_pad = (side - width) // 2
    right_pad = side - width - left_pad

    canvas = Image.new("RGB", (side, side), (255, 255, 255))
    canvas.paste(rgb, (left_pad, 0))
    cpx = canvas.load()
    for y in range(height):
        l_col = left_smooth[y]
        r_col = right_smooth[y]
        for x in range(left_pad):
            cpx[x, y] = l_col
        for x in range(right_pad):
            cpx[left_pad + width + x, y] = r_col

    fmt = {"image/png": "PNG", "image/webp": "WEBP"}.get(mime.split(";", 1)[0].strip().lower(), "JPEG")
    buffer = BytesIO()
    if fmt == "PNG":
        canvas.save(buffer, format="PNG", optimize=True)
    elif fmt == "WEBP":
        canvas.save(buffer, format="WEBP", quality=quality)
    else:
        canvas.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue(), side, side, True


__all__ = [
    "DEFAULT_JPEG_QUALITY",
    "DEFAULT_MAX_EDGE",
    "MAX_RAW_IMAGE_BYTES",
    "PASSTHROUGH_BYTES_THRESHOLD",
    "aspect_ratio_value",
    "expand_clean_studio_image_to_square",
    "optimize_reference_image",
    "source_image_aspect_ratio",
]
