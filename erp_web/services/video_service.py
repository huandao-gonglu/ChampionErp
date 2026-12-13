"""当前账号空间内的 MP4 分片接收、探测及原子入库。"""
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from fractions import Fraction
from pathlib import Path

from erp_web.product_model.video_model import MAX_VIDEO_BYTES, VIDEO_ID
from erp_web.schemas.product import VideoAsset

CHUNK_BYTES = 5 * 1024 * 1024
_locks = [threading.Lock() for _ in range(32)]
_probe_slots = threading.BoundedSemaphore(2)


def video_path(root: Path, digest: str, *, poster: bool = False) -> Path:
    if not VIDEO_ID.fullmatch(digest):
        raise ValueError("视频编号无效")
    return root / digest[:2] / (digest + (".jpg" if poster else ".mp4"))


def probe_video(path: Path, poster: Path, filename: str, digest: str) -> VideoAsset:
    # 只启用本地 MP4 解复用器，不解析外部播放列表。
    source = ["-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", str(path)]
    try:
        with _probe_slots:
            raw = subprocess.run(
                ["ffprobe", *source, "-select_streams", "v", "-show_entries",
                 "format=duration:stream=width,height,avg_frame_rate,codec_name,color_transfer",
                 "-of", "json"], check=True, capture_output=True, timeout=20,
            )
            info = json.loads(raw.stdout)
            if len(info.get("streams", [])) != 1:
                raise ValueError("请上传仅包含一个视频流的 MP4")
            stream = info["streams"][0]
            width, height = int(stream["width"]), int(stream["height"])
            fps = float(Fraction(stream["avg_frame_rate"]))
            duration = float(info["format"]["duration"])
            if stream["codec_name"] != "h264" or stream.get("color_transfer") in {"smpte2084", "arib-std-b67"}:
                raise ValueError("请上传 H.264 编码的非 HDR 视频")
            if not (0 < min(width, height) and 1080 <= max(width, height) <= 1920):
                raise ValueError("视频长边需为 1080 至 1920 像素")
            if not (20 <= fps <= 30 and math.isfinite(duration) and 0 < duration <= 1200):
                raise ValueError("视频需要 20 至 30 帧/秒，时长不超过 20 分钟")
            subprocess.run(["ffmpeg", "-nostdin", *source, "-frames:v", "1", "-vf",
                            "scale=480:480:force_original_aspect_ratio=decrease", "-y", str(poster)],
                           check=True, capture_output=True, timeout=30)
            if not poster.stat().st_size:
                raise ValueError("视频封面生成失败")
    except FileNotFoundError as exc:
        raise ValueError("视频服务缺少 FFmpeg 或 ffprobe，请联系管理员安装") from exc
    except (subprocess.SubprocessError, KeyError, ZeroDivisionError, OverflowError, OSError) as exc:
        raise ValueError("无法读取视频，请检查 MP4 是否完整、可播放") from exc
    return VideoAsset(id=digest, filename=filename, size_bytes=path.stat().st_size, width=width,
                      height=height, duration=duration, fps=fps, codec="h264")


def receive_chunk(root: Path, body: dict, chunk: bytes) -> VideoAsset | None:
    upload_id, offset, size = body["upload_id"], body["offset"], body["size_bytes"]
    filename = Path(body["filename"]).name
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not filename.lower().endswith(".mp4") or len(filename) > 240:
        raise ValueError("上传标识或 MP4 文件名无效")
    if not 0 < size <= MAX_VIDEO_BYTES or not 0 <= offset < size or offset % CHUNK_BYTES or len(chunk) != min(CHUNK_BYTES, size - offset):
        raise ValueError("视频分片大小或位置无效")
    if offset == 0 and chunk[4:8] != b"ftyp":
        raise ValueError("请选择有效的 MP4 文件")
    staging = root / ".uploads"
    staging.mkdir(parents=True, exist_ok=True)
    identity = hashlib.sha256(json.dumps([body["product_id"], upload_id, filename, size]).encode()).hexdigest()
    path = staging / (identity + ".part")
    if offset == 0:
        for old in staging.glob("*.part"):
            try:
                if old.stat().st_mtime < time.time() - 86400:
                    old.unlink()
            except FileNotFoundError:
                pass
    with _locks[int(identity[:2], 16) % len(_locks)]:
        if offset and not path.exists():
            raise FileNotFoundError("分片已过期或最后一片已被接收")
        with path.open("a+b") as f:
            if f.tell() == offset:
                f.write(chunk)
            elif f.tell() >= offset + len(chunk):
                f.seek(offset)
                if f.read(len(chunk)) != chunk:
                    raise ValueError("分片内容不一致，请重新上传")
            else:
                raise ValueError("视频分片不连续，请重新上传")
        if offset + len(chunk) < size:
            return None
        try:
            with path.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            target = video_path(root, digest)
            target.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=staging) as tmp:
                poster = Path(tmp) / "poster.jpg"
                asset = probe_video(path, poster, filename, digest)
                os.replace(poster, video_path(root, digest, poster=True))
                os.replace(path, target)
            return asset
        finally:
            path.unlink(missing_ok=True)
