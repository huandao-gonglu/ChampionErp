"""账号视频文件寻址与分片接收。仅暂存原始输入，禁止探测、解码或转码。"""
import hashlib
import json
from pathlib import Path
import re
import threading
import time

from erp_shared.video_contracts import CHUNK_BYTES, MAX_VIDEO_BYTES
from erp_web.product_model.video_model import VIDEO_ID

_locks = [threading.Lock() for _ in range(32)]


def video_path(root: Path, digest: str, *, poster: bool = False) -> Path:
    if not VIDEO_ID.fullmatch(digest):
        raise ValueError("视频编号无效")
    return root / digest[:2] / (digest + (".jpg" if poster else ".mp4"))


def receive_chunk(root: Path, body: dict, chunk: bytes) -> Path | None:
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
    identity = hashlib.sha256(json.dumps([body["product_id"], upload_id, filename, size, body.get("bgm_id"), body.get("audio_mode")]).encode()).hexdigest()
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
        return path
