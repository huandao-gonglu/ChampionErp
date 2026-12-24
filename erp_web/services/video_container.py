"""仅核对 MP4 容器索引和桌面回执，不解码、不启动外部程序。"""
from __future__ import annotations

from collections.abc import Iterator
from hashlib import file_digest
from math import isfinite
from pathlib import Path
from struct import unpack_from, error as StructError

from PIL import Image

from erp_shared.video_contracts import MAX_VIDEO_BYTES, SLIDE_JITTER_LIMIT_PX, ReturnedQuality
from erp_shared.video_edit import COMPOSE_ASPECT_RATIOS, slide_timing


def digest_of(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _boxes(data: memoryview) -> Iterator[tuple[bytes, memoryview]]:
    pos = 0
    count = 0
    while pos < len(data):
        size, name = unpack_from(">I4s", data, pos)
        head = 8
        if size == 1:
            size, = unpack_from(">Q", data, pos + 8)
            head = 16
        elif size == 0:
            size = len(data) - pos
        count += 1
        if count > 4096 or size < head or pos + size > len(data):
            raise ValueError("MP4 容器结构无效")
        yield name, data[pos + head:pos + size]
        pos += size


def _box(data: memoryview, name: bytes) -> memoryview:
    matches = [content for key, content in _boxes(data) if key == name]
    if len(matches) != 1:
        raise ValueError("MP4 容器缺少或重复必要字段")
    return matches[0]


def _duration(header: memoryview) -> tuple[int, float]:
    if header[0] not in (0, 1):
        raise ValueError("MP4 时间索引无效")
    scale, duration = unpack_from(">IQ", header, 20) if header[0] else unpack_from(">II", header, 12)
    return scale, duration / scale


def _movie_header(path: Path) -> memoryview:
    """只载入容器索引，跳过媒体字节。大文件并发回传时不在内存复制整片。"""
    end = path.stat().st_size
    movie = None
    media = False
    with path.open("rb") as stream:
        for _ in range(4096):
            start = stream.tell()
            if start == end:
                break
            size, name = unpack_from(">I4s", stream.read(8))
            if not start and name != b"ftyp":
                raise ValueError("MP4 文件头无效")
            if size == 1:
                size, = unpack_from(">Q", stream.read(8))
            elif size == 0:
                size = end - start
            length = start + size - stream.tell()
            if length < 0 or start + size > end:
                raise ValueError("MP4 容器长度无效")
            if name == b"moov":
                if movie is not None or not 0 < length <= 16 * 1024 * 1024:
                    raise ValueError("MP4 索引重复或体积异常")
                movie = memoryview(stream.read(length))
            else:
                if name == b"mdat" and length:
                    media = True
                stream.seek(start + size)
        if not media or movie is None or stream.tell() != end:
            raise ValueError("MP4 文件头或媒体内容缺失")
    return movie


def _video_index(path: Path) -> dict:
    moov = _movie_header(path)
    _, duration = _duration(_box(moov, b"mvhd"))
    tracks = [_box(track, b"mdia") for key, track in _boxes(moov) if key == b"trak"]
    kinds = [bytes(_box(track, b"hdlr")[8:12]) for track in tracks]
    if kinds.count(b"vide") != 1 or kinds.count(b"soun") > 1:
        raise ValueError("视频或音频轨道数量不正确")
    video = tracks[kinds.index(b"vide")]
    scale, _ = _duration(_box(video, b"mdhd"))
    table = _box(_box(video, b"minf"), b"stbl")
    entries = list(_boxes(_box(table, b"stsd")[8:]))
    if len(entries) != 1 or entries[0][0] not in (b"avc1", b"avc3"):
        raise ValueError("MP4 的视频轨道必须为 H.264")
    width, height = unpack_from(">HH", entries[0][1], 24)
    times = _box(table, b"stts")
    count, = unpack_from(">I", times, 4)
    if not 0 < count <= 40_000 or len(times) != 8 + count * 8:
        raise ValueError("视频帧时间索引无效")
    samples, ticks = 0, 0
    for i in range(count):
        frames, interval = unpack_from(">II", times, 8 + i * 8)
        samples += frames
        ticks += frames * interval
    fps = samples * scale / ticks
    if (not 20 <= fps <= 30 or not 0 < duration <= 1200 or not 1080 <= max(width, height) <= 1920
            or not min(width, height) or not 0 < samples <= 36_002):
        raise ValueError("视频画幅、帧率或时长不合规")
    return {"width": width, "height": height, "duration": duration, "fps": fps, "codec": "h264",
            "has_audio": b"soun" in kinds, "frames": samples}


def validate_returned_video(path: Path, poster: Path, asset: dict, quality: dict) -> dict:
    size = path.stat().st_size
    if not 0 < size <= MAX_VIDEO_BYTES or size != asset.get("size_bytes") or digest_of(path) != asset.get("id"):
        raise ValueError("视频文件和内容摘要不一致")
    try:
        index = _video_index(path)
        if any(asset.get(k) != index[k] for k in ("width", "height", "codec")):
            raise ValueError("视频轨道与桌面回执不一致")
        for k, delta in (("duration", 0.05), ("fps", 0.01)):
            if not isfinite(asset[k]) or abs(asset[k] - index[k]) > delta:
                raise ValueError("视频时长或帧率与回执不一致")
        if (quality.get("decoded") is not True or quality.get("has_audio") is not index["has_audio"]
                or quality.get("frames") != index["frames"]):
            raise ValueError("视频解码、帧数或音轨回执不一致")
        if not 0 < poster.stat().st_size <= 2_000_000:
            raise ValueError("视频封面体积异常")
        with Image.open(poster) as image:
            if image.format != "JPEG" or max(image.size) > 480:
                raise ValueError("视频封面格式或尺寸错误")
            image.verify()
        if not poster.read_bytes().endswith(b"\xff\xd9"):
            raise ValueError("视频封面不完整")
    except (StructError, IndexError, ZeroDivisionError, KeyError, OSError, TypeError) as exc:
        raise ValueError("视频或封面结构损坏，无法核对回执") from exc
    return index


def validate_render_receipt(job: dict, index: dict, check: ReturnedQuality, source: Path | None) -> None:
    """校验只能来自当前任务的时长、图序、字形和残字抽查记录，不在服务端解码。"""
    options, fps = job["options"], index["fps"]
    mode = options["audio_mode"]
    if mode == "keep":
        if source is None:
            raise ValueError("缺少保留音轨的原片")
        try:
            audio = _video_index(source)["has_audio"]
        except (StructError, IndexError, ZeroDivisionError, OSError) as exc:
            raise ValueError("无法核对原片音轨") from exc
    else:
        audio = mode != "mute"
    if audio != index["has_audio"]:
        raise ValueError("成片音轨与任务目标不一致")
    if images := job.get("images"):
        if [crop.model_dump() for crop in check.image_crops] != options.get("image_crops", []):
            raise ValueError("桌面回执与图集裁剪范围不符，请核对桌面客户端版本")
        count = len(images)
        if options["motion"] != "static":
            if len(check.motion_jitter) != count:
                raise ValueError("缺少图集运镜检查，请更新桌面客户端后重试")
            if check.passed and any(v is not None and v > SLIDE_JITTER_LIMIT_PX for v in check.motion_jitter):
                raise ValueError("图集运镜检查与质检结论不一致")
        frames, overlap, total = slide_timing(count, options["seconds_per_image"], options["transition"])
        positions = [1, *range(1, count + 1), count]
        samples = [0, *(i * (frames - overlap) + frames // 2 for i in range(count)), total - 1]
        transitions = [(i * (frames - overlap) + overlap // 2) / 25 for i in range(1, count)] if overlap else []
        if ((index["width"], index["height"]) != COMPOSE_ASPECT_RATIOS[options["aspect_ratio"]]
                or abs(fps - 25) > .01 or check.frames != total or check.expected_frames != total
                or abs(index["duration"] - total / 25) > 1.5 / 25 or check.overlap_frames != overlap
                or check.fit_mode != options["fit_mode"] or check.transitions != transitions
                or [s.position for s in check.slides] != positions
                or [s.time for s in check.slides] != [index / 25 for index in samples]
                or (check.passed and any(s.difference > 42 for s in check.slides))):
            raise ValueError("图集顺序、画幅、时长或转场抽查与任务不一致")
    elif not job.get("source_id"):
        raise ValueError("视频任务缺少来源")
    elif check.passed:
        source_info = job["timeline"]
        segments = options.get("segments")
        duration = (sum(s["end_frame"] - s["start_frame"] for s in segments) / source_info["fps"]
                    if segments else source_info["duration"])
        regions = [*options.get("masks", []), *options.get("subtitles", [])]
        if (abs(check.frames / fps - duration) > 2 / fps or len(check.timeline_checks) != len(regions)
                or any(not (row.get("start_sec") or 0) - 1 / fps <= point < (row.get("end_sec") or index["duration"]) + .001
                       for row, point in zip(regions, check.timeline_checks))
                or (regions and not check.flicker_checks) or check.subtitle_count != len(options.get("subtitles", []))):
            raise ValueError("成片时长或时段抽查不完整")
        if job.get("verify_original"):
            track = job["ocr"]
            rows = [track["segments"][i] for i in track["trusted"]]
            checks = check.residual.checks if check.residual else []
            if (len(checks) != len(rows) or len(rows) != job["processed_count"]
                    or any(not row["startSec"] <= point < row["endSec"] for row, point in zip(rows, checks))):
                raise ValueError("未完成全部原字残留抽查")
    if check.passed:
        subtitles = options.get("subtitles", [])
        if len(check.text_checks) != len(subtitles) or any(
            item.position != i or item.difference > 40
            or not (sub.get("start_sec") or 0) - .001 <= item.time < (sub.get("end_sec") or index["duration"]) + .001
            for i, (item, sub) in enumerate(zip(check.text_checks, subtitles), 1)
        ):
            raise ValueError("字幕内容或时段抽查不完整")
