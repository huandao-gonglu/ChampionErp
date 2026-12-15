"""商品视频背景音乐双库管理：系统内置（默认+管理员共享上传）与当前账号历史上传。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BUILTIN_BGM_DIR = Path(__file__).resolve().parents[1] / "assets" / "bgm"
MAX_BGM_BYTES = 20 * 1024 * 1024
MIN_BGM_DURATION = 1.0
MAX_BGM_DURATION = 600.0
ALLOWED_AUDIO_SUFFIXES = frozenset({".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac"})
BUILTIN_BGM_ID = re.compile(r"^builtin:([a-z0-9][a-z0-9_-]{0,63})$")
SHARED_BGM_ID = re.compile(r"^shared:([a-f0-9]{64})$")
USER_BGM_ID = re.compile(r"^user:([a-f0-9]{64})$")

_index_lock = threading.Lock()
_audio_slots = threading.BoundedSemaphore(2)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_bgm_name(filename: str) -> str:
    raw = Path(str(filename or "")).stem
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", raw).strip(" .")
    return (cleaned or "自定义音乐")[:80]


def _stored_audio_path(root: Path, digest: str) -> Path:
    return root / digest[:2] / f"{digest}.mp3"


def _index_path(root: Path) -> Path:
    return root / "index.json"


def _read_index(root: Path) -> list[dict[str, Any]]:
    path = _index_path(root)
    if not path.is_file():
        return []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(loaded, list):
        return []
    return [item for item in loaded if isinstance(item, dict)]


def _write_index(root: Path, rows: list[dict[str, Any]]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    target = _index_path(root)
    fd, tmp_name = tempfile.mkstemp(prefix=".index-", suffix=".json", dir=root)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _list_indexed_bgms(
    root: Path | None,
    *,
    id_pattern: re.Pattern[str],
    source: str,
    removable: bool,
) -> list[dict[str, Any]]:
    if root is None:
        return []
    resolved_root = root.resolve()
    with _index_lock:
        rows = _read_index(root)
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        bgm_id = str(row.get("id") or "").strip()
        match = id_pattern.fullmatch(bgm_id)
        if not match or bgm_id in seen:
            continue
        file_path = _stored_audio_path(root, match.group(1)).resolve()
        if not file_path.is_relative_to(resolved_root) or not file_path.is_file():
            continue
        seen.add(bgm_id)
        try:
            duration = round(float(row.get("duration") or 0), 2)
        except (TypeError, ValueError):
            duration = 0.0
        result.append({
            "id": bgm_id,
            "name": str(row.get("name") or "自定义音乐").strip()[:80],
            "source": source,
            "removable": removable,
            "duration": duration,
            "size_bytes": file_path.stat().st_size,
            "created_at": str(row.get("created_at") or ""),
        })
    return result


def list_builtin_bgms(*, shared_root: Path | None = None, builtin_dir: Path | None = None) -> list[dict[str, Any]]:
    shared_items = _list_indexed_bgms(shared_root, id_pattern=SHARED_BGM_ID, source="builtin", removable=True)
    base = (builtin_dir or BUILTIN_BGM_DIR).resolve()
    manifest_path = base / "manifest.json"
    bundled: list[dict[str, Any]] = []
    if manifest_path.is_file():
        try:
            raw_items = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw_items = []
        if isinstance(raw_items, list):
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                slug = str(entry.get("slug") or "").strip()
                filename = Path(str(entry.get("filename") or "")).name
                if not slug or not filename or not BUILTIN_BGM_ID.fullmatch(f"builtin:{slug}"):
                    continue
                file_path = (base / filename).resolve()
                if not file_path.is_relative_to(base) or not file_path.is_file():
                    continue
                try:
                    duration = round(float(entry.get("duration") or 0), 2)
                except (TypeError, ValueError):
                    duration = 0.0
                bundled.append({
                    "id": f"builtin:{slug}",
                    "name": str(entry.get("name") or slug).strip()[:80],
                    "source": "builtin",
                    "removable": False,
                    "duration": duration,
                    "size_bytes": file_path.stat().st_size,
                    "created_at": "",
                })
    return [*shared_items, *bundled]


def list_history_bgms(root: Path) -> list[dict[str, Any]]:
    return _list_indexed_bgms(root, id_pattern=USER_BGM_ID, source="history", removable=True)


def list_bgm_library(
    root: Path,
    *,
    shared_root: Path | None = None,
    builtin_dir: Path | None = None,
) -> dict[str, Any]:
    builtin = list_builtin_bgms(shared_root=shared_root, builtin_dir=builtin_dir)
    history = list_history_bgms(root)
    return {
        "builtin": builtin,
        "history": history,
        "items": [*builtin, *history],
    }


def resolve_bgm_path(
    root: Path,
    bgm_id: str,
    *,
    shared_root: Path | None = None,
    builtin_dir: Path | None = None,
) -> tuple[Path, str]:
    key = str(bgm_id or "").strip()
    builtin_match = BUILTIN_BGM_ID.fullmatch(key)
    if builtin_match:
        base = (builtin_dir or BUILTIN_BGM_DIR).resolve()
        manifest_path = base / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("内置背景音乐不存在，请重新选择")
        try:
            entries = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("内置背景音乐配置读取失败") from exc
        slug = builtin_match.group(1)
        matched = next((item for item in entries if isinstance(item, dict) and str(item.get("slug") or "") == slug), None)
        if not matched:
            raise ValueError("内置背景音乐不存在，请重新选择")
        filename = Path(str(matched.get("filename") or "")).name
        file_path = (base / filename).resolve()
        if not file_path.is_relative_to(base) or not file_path.is_file():
            raise ValueError("内置背景音乐文件缺失")
        return file_path, str(matched.get("name") or slug).strip()[:80]

    shared_match = SHARED_BGM_ID.fullmatch(key)
    if shared_match:
        if shared_root is None:
            raise ValueError("内置背景音乐不存在或已删除，请重新选择")
        resolved_shared = shared_root.resolve()
        file_path = _stored_audio_path(shared_root, shared_match.group(1)).resolve()
        if not file_path.is_relative_to(resolved_shared) or not file_path.is_file():
            raise ValueError("内置背景音乐不存在或已删除，请重新选择")
        with _index_lock:
            rows = _read_index(shared_root)
        matched = next((item for item in rows if str(item.get("id") or "") == key), None)
        name = str((matched or {}).get("name") or "系统内置音乐").strip()[:80]
        return file_path, name

    user_match = USER_BGM_ID.fullmatch(key)
    if user_match:
        resolved_root = root.resolve()
        file_path = _stored_audio_path(root, user_match.group(1)).resolve()
        if not file_path.is_relative_to(resolved_root) or not file_path.is_file():
            raise ValueError("历史背景音乐不存在或已删除，请重新选择")
        with _index_lock:
            rows = _read_index(root)
        matched = next((item for item in rows if str(item.get("id") or "") == key), None)
        name = str((matched or {}).get("name") or "自定义音乐").strip()[:80]
        return file_path, name

    raise ValueError("背景音乐编号无效，请重新选择")


def _probe_and_normalize_audio(src_path: Path, dest_mp3: Path) -> float:
    try:
        with _audio_slots:
            raw = subprocess.run(
                [
                    "ffprobe",
                    "-v", "error",
                    "-protocol_whitelist", "file",
                    "-i", str(src_path),
                    "-select_streams", "a",
                    "-show_entries", "format=duration:stream=codec_type",
                    "-of", "json",
                ],
                check=True,
                capture_output=True,
                timeout=20,
            )
            info = json.loads(raw.stdout)
            streams = [s for s in (info.get("streams") or []) if isinstance(s, dict) and s.get("codec_type") == "audio"]
            if not streams:
                raise ValueError("未检测到有效音频流，请上传有效的音频文件")
            duration = float((info.get("format") or {}).get("duration"))
            if not (math.isfinite(duration) and MIN_BGM_DURATION <= duration <= MAX_BGM_DURATION):
                raise ValueError("背景音乐时长需为 1 秒至 10 分钟")
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v", "error",
                    "-protocol_whitelist", "file",
                    "-i", str(src_path),
                    "-vn",
                    "-map", "0:a:0",
                    "-c:a", "libmp3lame",
                    "-b:a", "128k",
                    "-ar", "44100",
                    "-ac", "2",
                    "-y", str(dest_mp3),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            out_probe = subprocess.run(
                [
                    "ffprobe",
                    "-v", "error",
                    "-protocol_whitelist", "file",
                    "-i", str(dest_mp3),
                    "-show_entries", "format=duration",
                    "-of", "json",
                ],
                check=True,
                capture_output=True,
                timeout=20,
            )
            out_duration = float((json.loads(out_probe.stdout).get("format") or {}).get("duration"))
            if not (math.isfinite(out_duration) and MIN_BGM_DURATION <= out_duration <= MAX_BGM_DURATION):
                raise ValueError("背景音乐转码后时长异常，请检查音频文件")
            return round(out_duration, 2)
    except FileNotFoundError as exc:
        raise ValueError("音频服务缺少 FFmpeg 或 ffprobe，请联系管理员安装") from exc
    except ValueError:
        raise
    except (subprocess.SubprocessError, KeyError, TypeError, ValueError, OSError) as exc:
        raise ValueError("无法读取音频文件，请上传完整的 MP3 / M4A / WAV / AAC / OGG 音频") from exc


def _store_bgm_in_root(
    target_root: Path,
    raw_bytes: bytes,
    filename: str,
    *,
    prefix: str,
    source: str,
) -> dict[str, Any]:
    if not raw_bytes or len(raw_bytes) > MAX_BGM_BYTES:
        raise ValueError("背景音乐大小需在 1 字节至 20 MB 之间")
    safe_filename = Path(str(filename or "")).name
    suffix = Path(safe_filename).suffix.lower()
    if not safe_filename or len(safe_filename) > 240 or suffix not in ALLOWED_AUDIO_SUFFIXES:
        raise ValueError("仅支持 MP3、M4A、WAV、AAC、OGG、FLAC 格式的背景音乐")

    staging = target_root / ".uploads"
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging) as tmp:
        src = Path(tmp) / f"source{suffix}"
        out = Path(tmp) / "normalized.mp3"
        src.write_bytes(raw_bytes)
        duration = _probe_and_normalize_audio(src, out)
        with out.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        target = _stored_audio_path(target_root, digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(out, target)
        size_bytes = target.stat().st_size

    bgm_id = f"{prefix}:{digest}"
    entry = {
        "id": bgm_id,
        "name": _clean_bgm_name(safe_filename),
        "source": source,
        "removable": True,
        "duration": duration,
        "size_bytes": size_bytes,
        "created_at": _utc_now(),
    }
    with _index_lock:
        rows = [row for row in _read_index(target_root) if str(row.get("id") or "") != bgm_id]
        rows.insert(0, entry)
        _write_index(target_root, rows)
    return entry


def save_uploaded_bgm(
    root: Path,
    raw_bytes: bytes,
    filename: str,
    *,
    shared_root: Path | None = None,
    builtin_dir: Path | None = None,
) -> dict[str, Any]:
    entry = _store_bgm_in_root(root, raw_bytes, filename, prefix="user", source="history")
    return {"bgm_id": entry["id"], "item": entry, **list_bgm_library(root, shared_root=shared_root, builtin_dir=builtin_dir)}


def save_shared_bgm(
    shared_root: Path,
    raw_bytes: bytes,
    filename: str,
    *,
    user_root: Path | None = None,
    builtin_dir: Path | None = None,
) -> dict[str, Any]:
    entry = _store_bgm_in_root(shared_root, raw_bytes, filename, prefix="shared", source="builtin")
    library = (
        list_bgm_library(user_root, shared_root=shared_root, builtin_dir=builtin_dir)
        if user_root is not None
        else {"builtin": list_builtin_bgms(shared_root=shared_root, builtin_dir=builtin_dir), "history": [], "items": list_builtin_bgms(shared_root=shared_root, builtin_dir=builtin_dir)}
    )
    return {"bgm_id": entry["id"], "item": entry, **library}


def remove_user_bgm(
    root: Path,
    bgm_id: str,
    *,
    shared_root: Path | None = None,
    builtin_dir: Path | None = None,
) -> dict[str, Any]:
    key = str(bgm_id or "").strip()
    if BUILTIN_BGM_ID.fullmatch(key) or SHARED_BGM_ID.fullmatch(key):
        raise ValueError("系统内置背景音乐不可删除")
    match = USER_BGM_ID.fullmatch(key)
    if not match:
        raise ValueError("背景音乐编号无效")
    target = _stored_audio_path(root, match.group(1))
    with _index_lock:
        rows = [row for row in _read_index(root) if str(row.get("id") or "") != key]
        _write_index(root, rows)
        target.unlink(missing_ok=True)
    return list_bgm_library(root, shared_root=shared_root, builtin_dir=builtin_dir)


def remove_shared_bgm(
    shared_root: Path,
    bgm_id: str,
    *,
    user_root: Path | None = None,
    builtin_dir: Path | None = None,
) -> dict[str, Any]:
    key = str(bgm_id or "").strip()
    if BUILTIN_BGM_ID.fullmatch(key):
        raise ValueError("系统默认内置背景音乐不可删除")
    match = SHARED_BGM_ID.fullmatch(key)
    if not match:
        raise ValueError("系统背景音乐编号无效")
    target = _stored_audio_path(shared_root, match.group(1))
    with _index_lock:
        rows = [row for row in _read_index(shared_root) if str(row.get("id") or "") != key]
        _write_index(shared_root, rows)
        target.unlink(missing_ok=True)
    if user_root is not None:
        return list_bgm_library(user_root, shared_root=shared_root, builtin_dir=builtin_dir)
    builtin = list_builtin_bgms(shared_root=shared_root, builtin_dir=builtin_dir)
    return {"builtin": builtin, "history": [], "items": builtin}


__all__ = [
    "ALLOWED_AUDIO_SUFFIXES",
    "BUILTIN_BGM_DIR",
    "BUILTIN_BGM_ID",
    "MAX_BGM_BYTES",
    "SHARED_BGM_ID",
    "USER_BGM_ID",
    "list_bgm_library",
    "list_builtin_bgms",
    "list_history_bgms",
    "remove_shared_bgm",
    "remove_user_bgm",
    "resolve_bgm_path",
    "save_shared_bgm",
    "save_uploaded_bgm",
]
