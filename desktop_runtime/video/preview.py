"""仅对授权候选抽取带时间标注的小样，选片之后才处理原片。"""
from __future__ import annotations

import hashlib
from pathlib import Path

from PIL import Image, ImageDraw

from desktop_runtime.operation import check_cancellation
from . import engine
from .edit import _load_subtitle_font
from .quality import _samples


def preview_candidates(work: Path, folder: Path, urls: list[str], inputs: dict) -> list[dict]:
    if not urls or len(urls) > 20:
        raise ValueError("候选视频数量无效")
    rows = []
    font = _load_subtitle_font(16)
    for i, url in enumerate(urls):
        check_cancellation()
        if url:
            source = work / "candidate.mp4"
            engine.download_source_video(url, source)
        else:
            source = inputs[f"source_{i}"]
        info = engine._inspect_media(source)
        fps, duration = info["fps"], info["duration"]
        if not 0 < fps <= 240:
            raise ValueError(f"第 {i + 1} 个候选视频无法确定帧率")
        last = max(0, int(fps * duration) - 2)
        count = 9 if duration >= 15 else 6
        positions = [int(last * (j + 0.5) / count) for j in range(count)]
        width, height = info["width"], info["height"]
        scale = min(240 / width, 200 / height)
        frames = _samples(source, positions, max(2, round(width * scale)), max(2, round(height * scale)))
        sheet = Image.new("RGB", (720, 224 * (count // 3)), (22, 24, 28))
        draw = ImageDraw.Draw(sheet)
        for j, position in enumerate(positions):
            x, y = j % 3 * 240, j // 3 * 224
            frame = Image.fromarray(frames[position])
            sheet.paste(frame, (x + (240 - frame.width) // 2, y + (200 - frame.height) // 2))
            draw.text((x + 8, y + 200), f"{position / fps:.2f} s", fill="white", font=font)
        sheet.save(folder / f"preview_{i}", "JPEG", quality=87)
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        rows.append({"sha256": digest, "duration": duration, "times": [round(n / fps, 3) for n in positions]})
    return rows
