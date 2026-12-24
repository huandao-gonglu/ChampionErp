"""无网络与持久化依赖的图片字节校验、格式、内容身份与联系表拼图。"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from erp_web.schemas.image_hosting import ImageHostingError

MAX_IMAGE_BYTES = 20 * 1024 * 1024
_FORMATS = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}


@dataclass(frozen=True)
class ContactSheetTile:
    index: int
    asset_id: str
    data: bytes
    tag: str = ""


def _load_contact_sheet_font(size: int = 15):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _ascii_header_label(tile: ContactSheetTile, max_chars: int = 38) -> str:
    prefix = f"#{tile.index:02d}"
    tag = "".join(ch for ch in tile.tag if 32 <= ord(ch) <= 126).strip()
    asset = "".join(ch for ch in tile.asset_id if 32 <= ord(ch) <= 126).strip()
    parts = [prefix]
    if tag:
        parts.append(f"[{tag}]")
    if asset:
        parts.append(asset)
    text = " ".join(parts)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "~"


def _to_rgb_white_bg(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[-1])
        return canvas
    return image.convert("RGB")


def _draw_position_guides(draw, left, top, width, height, font):
    """刻度放在缩略图外，表示去除网格和留白后的单图百分比。"""
    ink = (37, 75, 132)
    for amount in range(0, 101, 10):
        x = left + round((width - 1) * amount / 100)
        y = top + round((height - 1) * amount / 100)
        draw.line((x, top - 6, x, top - 1), fill=ink)
        draw.line((left - 6, y, left - 1, y), fill=ink)
        if amount % 20 == 0:
            if width >= 160:
                draw.text((x, top - 14), str(amount), anchor="mm", font=font, fill=ink)
            if height >= 160:
                draw.text((left - 8, y), str(amount), anchor="rm", font=font, fill=ink)


def build_contact_sheets(
    tiles: Sequence[ContactSheetTile],
    *,
    per_sheet: int = 16,
    columns: int = 4,
    tile_size: int = 360,
    header_height: int = 28,
    gutter: int = 8,
    quality: int = 82,
    position_guides: bool = False,
) -> list[bytes]:
    """将多张商品原图拼成带编号和素材 ID 标题栏的 JPEG 联系表，供视觉模型一次快筛。"""

    if not tiles:
        return []
    safe_per_sheet = max(1, int(per_sheet))
    safe_columns = max(1, int(columns))
    font = _load_contact_sheet_font(15)
    scale_font = _load_contact_sheet_font(13) if position_guides else None
    extent = tile_size - (68 if position_guides else 4)
    cell_w = tile_size
    cell_h = tile_size + header_height
    sheets: list[bytes] = []

    for start in range(0, len(tiles), safe_per_sheet):
        batch = tiles[start : start + safe_per_sheet]
        cols = min(safe_columns, len(batch))
        rows = math.ceil(len(batch) / cols)
        sheet_w = gutter + cols * (cell_w + gutter)
        sheet_h = gutter + rows * (cell_h + gutter)
        sheet = Image.new("RGB", (sheet_w, sheet_h), (243, 244, 246))
        draw = ImageDraw.Draw(sheet)

        for offset, tile in enumerate(batch):
            row = offset // cols
            col = offset % cols
            x0 = gutter + col * (cell_w + gutter)
            y0 = gutter + row * (cell_h + gutter)
            # 单元格外框与白底，便于模型区分各编号图块边界。
            draw.rectangle(
                [x0, y0, x0 + cell_w - 1, y0 + cell_h - 1],
                fill=(255, 255, 255),
                outline=(209, 213, 219),
            )
            draw.rectangle(
                [x0, y0, x0 + cell_w - 1, y0 + header_height - 1],
                fill=(17, 24, 39),
            )
            draw.text(
                (x0 + 6, y0 + 5),
                _ascii_header_label(tile),
                fill=(255, 255, 255),
                font=font,
            )
            with Image.open(io.BytesIO(tile.data)) as raw_image:
                rgb = _to_rgb_white_bg(ImageOps.exif_transpose(raw_image))
                thumb = ImageOps.contain(rgb, (extent, extent), Image.Resampling.LANCZOS)
            px = x0 + (cell_w - thumb.width) // 2
            py = y0 + header_height + (tile_size - thumb.height) // 2
            sheet.paste(thumb, (px, py))
            if position_guides:
                _draw_position_guides(draw, px, py, thumb.width, thumb.height, scale_font)

        output = io.BytesIO()
        sheet.save(output, format="JPEG", quality=quality, optimize=True)
        sheets.append(output.getvalue())
    return sheets


def image_content(data: bytes) -> tuple[str, str, str]:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ImageHostingError("IMAGE_SOURCE_MISSING", "图片为空或超过 20 MiB 上限", "导入有效图片后重新准备")
    try:
        with Image.open(io.BytesIO(data)) as image:
            kind = _FORMATS[image.format]
            if image.width * image.height > 40_000_000:
                raise ValueError("图片尺寸超过安全上限")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except Exception:
        raise ImageHostingError("IMAGE_SOURCE_MISSING", "图片内容损坏或格式不受支持（支持 JPEG、PNG、WebP）", "重新导入有效图片") from None
    return hashlib.sha256(data).hexdigest(), *kind


def read_image_file(path: Path) -> bytes:
    with path.open("rb") as stream:
        return stream.read(MAX_IMAGE_BYTES + 1)


__all__ = [
    "ContactSheetTile",
    "MAX_IMAGE_BYTES",
    "build_contact_sheets",
    "image_content",
    "read_image_file",
]
