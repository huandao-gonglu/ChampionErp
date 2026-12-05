"""媒体资产入库优化、本地 WebP 缩略图与 S3 preview/ 异步同步的单一 owner。

设计边界：
- 本地磁盘原图是唯一事实源；本地 `.thumbs/` 与 S3 `preview/` 均为可随时丢弃与重建的派生缓存。
- 严禁反向依赖 ``erp_web.runtime_units``；共享 S3 配置只通过当前上下文的 ``ConfigStore.shared_config`` 只读获取。
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import hashlib
import io
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import threading
import time
from typing import Any, Callable
import urllib.parse

from erp_web.release_guard import release_guard
from erp_web.schemas.image_hosting import ImageHostingError
from erp_web.services.image_hosting_config import (
    PREVIEW_VARIANTS,
    default_profile,
    preview_storage_key,
    public_url,
    target_fingerprint,
)
from erp_web.services.local_urls import file_url
from erp_web.services.s3_image_storage import S3ImageStorage

try:
    from PIL import Image, ImageOps
except Exception:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

THUMBS_DIR_NAME = ".thumbs"
# (max_side_px, webp_quality)
PREVIEW_VARIANT_SPECS: dict[str, tuple[int, int]] = {
    "thumb": (320, 82),
    "preview": (960, 85),
}
_JPEG_STORAGE_QUALITY = 92
_MAX_SHA_CACHE_ENTRIES = 8192
_PREVIEW_SYNC_WORKERS = 4
_SYNC_FAILURE_COOLDOWN_SECONDS = 60.0

_sha_cache_lock = threading.Lock()
_sha_cache: OrderedDict[tuple[str, int, int], str] = OrderedDict()

_variant_locks_guard = threading.Lock()
_variant_locks: dict[tuple[str, str, str], tuple[threading.Lock, int]] = {}

_sync_state_lock = threading.Lock()
_sync_executor: ThreadPoolExecutor | None = None
_inflight_sync: set[tuple[str, str, str, str]] = set()
_failed_sync_until: dict[tuple[str, str, str, str], float] = {}
_preview_sync_epoch = 0


def preview_sync_epoch() -> int:
    """进程内单调递增的 S3 预览图同步代次（O(1) 无磁盘 I/O，用于刷新列表 ETag）。"""
    return _preview_sync_epoch


def shared_s3_profile_from_config(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """从已读取的共享 app_config 中提取默认 S3 配置，避免调用方重复读盘。"""
    if not isinstance(config, dict):
        return None
    try:
        return default_profile(config)
    except (ImageHostingError, Exception):
        return None


def _normalized_suffix(suffix: str) -> str:
    text = str(suffix or "").strip().lower()
    if text and not text.startswith("."):
        text = f".{text}"
    if text == ".jpe":
        return ".jpg"
    return text or ".png"


def _has_effective_alpha(img: Any) -> bool:
    mode = str(getattr(img, "mode", "") or "")
    info = getattr(img, "info", {}) or {}
    if mode in {"RGBA", "LA", "PA"}:
        alpha = img.getchannel("A")
        extrema = alpha.getextrema()
        return bool(extrema and extrema[0] < 255)
    if "transparency" in info:
        rgba = img.convert("RGBA")
        extrema = rgba.getchannel("A").getextrema()
        return bool(extrema and extrema[0] < 255)
    return False


def normalize_image_bytes_for_storage(raw: bytes, suffix: str) -> tuple[bytes, str]:
    """入库前去除无透明通道 PNG 的无意义体积膨胀，保留含真实透明通道的 PNG。"""
    normalized_ext = _normalized_suffix(suffix)
    if not raw or Image is None:
        return raw, normalized_ext
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            fmt = str(opened.format or "").upper()
            if fmt != "PNG":
                return raw, normalized_ext
            opened.load()
            if _has_effective_alpha(opened):
                return raw, ".png"
            transposed = ImageOps.exif_transpose(opened) if ImageOps is not None else opened
            rgb = transposed.convert("RGB")
            out = io.BytesIO()
            rgb.save(out, format="JPEG", quality=_JPEG_STORAGE_QUALITY, optimize=True)
            jpeg_bytes = out.getvalue()
            # 仅当转为 JPEG 确实减小体积时才替换，避免对极小/纯色 PNG 做变大且有损的负优化。
            if jpeg_bytes and len(jpeg_bytes) < len(raw):
                return jpeg_bytes, ".jpg"
    except Exception:
        return raw, normalized_ext
    return raw, normalized_ext


def file_content_sha256(path: Path) -> str:
    """计算本地文件 SHA256，并按 (path, mtime_ns, size) 做轻量内存缓存。"""
    resolved = path.resolve()
    stat = resolved.stat()
    cache_key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    with _sha_cache_lock:
        cached = _sha_cache.get(cache_key)
        if cached is not None:
            _sha_cache.move_to_end(cache_key)
            return cached
    hasher = hashlib.sha256()
    with resolved.open("rb") as stream:
        while chunk := stream.read(256 * 1024):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    with _sha_cache_lock:
        _sha_cache[cache_key] = digest
        _sha_cache.move_to_end(cache_key)
        while len(_sha_cache) > _MAX_SHA_CACHE_ENTRIES:
            _sha_cache.popitem(last=False)
    return digest


def _resolve_images_dir(source_path: Path, *, images_dir: Path | None = None, app_dir: Path | str | None = None) -> Path:
    if images_dir is not None:
        return Path(images_dir).resolve()
    if app_dir is not None:
        return (Path(app_dir) / "data" / "images").resolve()
    resolved = source_path.resolve()
    for parent in resolved.parents:
        if parent.name == "images" and parent.parent.name == "data":
            return parent
    from erp_web.context import peek_context

    ctx = peek_context()
    if ctx is not None:
        return ctx.paths.images_dir.resolve()
    return resolved.parent


def local_variant_path(images_dir: Path, digest: str, variant: str) -> Path:
    if variant not in PREVIEW_VARIANTS:
        raise ValueError(f"Unsupported preview variant: {variant}")
    return images_dir / THUMBS_DIR_NAME / digest[:2] / f"{digest}_{variant}.webp"


def _acquire_variant_lock(key: tuple[str, str, str]) -> threading.Lock:
    with _variant_locks_guard:
        entry = _variant_locks.get(key)
        if entry is None:
            lock = threading.Lock()
            _variant_locks[key] = (lock, 1)
        else:
            lock, count = entry
            _variant_locks[key] = (lock, count + 1)
        return lock


def _release_variant_lock(key: tuple[str, str, str]) -> None:
    with _variant_locks_guard:
        entry = _variant_locks.get(key)
        if entry is None:
            return
        lock, count = entry
        if count <= 1:
            _variant_locks.pop(key, None)
        else:
            _variant_locks[key] = (lock, count - 1)


def _encode_webp_variant(source_path: Path, max_side: int, quality: int) -> bytes:
    if Image is None:
        raise RuntimeError("Pillow is not available")
    with Image.open(source_path) as opened:
        opened.load()
        transposed = ImageOps.exif_transpose(opened) if ImageOps is not None else opened
        mode = "RGBA" if _has_effective_alpha(transposed) else "RGB"
        converted = transposed.convert(mode)
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
        converted.thumbnail((max_side, max_side), resample)
        buf = io.BytesIO()
        converted.save(buf, format="WEBP", quality=quality, method=4)
        return buf.getvalue()


def ensure_local_variant(
    source_path: Path,
    variant: str,
    *,
    images_dir: Path | None = None,
    app_dir: Path | str | None = None,
    digest: str = "",
) -> tuple[Path, str]:
    """确保指定档位的本地 WebP 缩略图存在（原子写入 + 并发去重锁）。"""
    if variant not in PREVIEW_VARIANT_SPECS:
        raise ValueError(f"Unsupported preview variant: {variant}")
    resolved_source = Path(source_path).resolve()
    root = _resolve_images_dir(resolved_source, images_dir=images_dir, app_dir=app_dir)
    sha = digest or file_content_sha256(resolved_source)
    target = local_variant_path(root, sha, variant)
    if target.is_file() and target.stat().st_size > 0:
        return target, sha

    lock_key = (str(root), sha, variant)
    lock = _acquire_variant_lock(lock_key)
    try:
        with lock:
            if target.is_file() and target.stat().st_size > 0:
                return target, sha
            max_side, quality = PREVIEW_VARIANT_SPECS[variant]
            payload = _encode_webp_variant(resolved_source, max_side, quality)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = ""
            try:
                with NamedTemporaryFile(
                    dir=target.parent,
                    prefix=f".{sha[:12]}_{variant}_",
                    suffix=".tmp",
                    delete=False,
                ) as tmp:
                    tmp_path = tmp.name
                    tmp.write(payload)
                os.replace(tmp_path, target)
                tmp_path = ""
            finally:
                if tmp_path:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            return target, sha
    finally:
        _release_variant_lock(lock_key)


def _sync_marker_path(images_dir: Path, profile: dict[str, Any], digest: str, variant: str) -> Path:
    fp = target_fingerprint(profile)
    return images_dir / THUMBS_DIR_NAME / f".synced_{fp[:12]}" / digest[:2] / f"{digest}_{variant}"


def is_preview_synced(images_dir: Path, profile: dict[str, Any], digest: str, variant: str) -> bool:
    if variant not in PREVIEW_VARIANTS or not digest:
        return False
    return _sync_marker_path(images_dir, profile, digest, variant).is_file()


def mark_preview_synced(images_dir: Path, profile: dict[str, Any], digest: str, variant: str) -> None:
    global _preview_sync_epoch
    marker = _sync_marker_path(images_dir, profile, digest, variant)
    marker.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ""
    try:
        with NamedTemporaryFile(
            dir=marker.parent,
            prefix=f".{digest[:12]}_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(b"1")
        os.replace(tmp_path, marker)
        tmp_path = ""
        with _sync_state_lock:
            _preview_sync_epoch += 1
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def current_shared_s3_profile() -> dict[str, Any] | None:
    """只读读取当前账号可见的管理员共享默认 S3 配置；未配置时返回 None。"""
    from erp_web.context import peek_context

    ctx = peek_context()
    if ctx is None or ctx.closed:
        return None
    try:
        config = ctx.config.shared_config.load_app_config()
        return default_profile(config)
    except (ImageHostingError, Exception):
        return None


def _get_sync_executor() -> ThreadPoolExecutor:
    global _sync_executor
    with _sync_state_lock:
        if _sync_executor is None:
            _sync_executor = ThreadPoolExecutor(
                max_workers=_PREVIEW_SYNC_WORKERS,
                thread_name_prefix="image-preview-sync",
            )
        return _sync_executor


def _default_preview_uploader(profile: dict[str, Any], data: bytes, digest: str, variant: str) -> str:
    return S3ImageStorage(profile).deliver_preview(data, digest=digest, variant=variant)


def schedule_preview_sync(
    source_path: Path,
    variant: str,
    *,
    images_dir: Path | None = None,
    app_dir: Path | str | None = None,
    digest: str = "",
    profile: dict[str, Any] | None = None,
    uploader: Callable[[dict[str, Any], bytes, str, str], str] = _default_preview_uploader,
) -> bool:
    """将指定缩略图异步推送到默认共享 S3 preview/；未配置 S3 或正在发布排空时静默跳过。"""
    if variant not in PREVIEW_VARIANTS:
        return False
    active_profile = profile if profile is not None else current_shared_s3_profile()
    if not active_profile:
        return False
    if not release_guard.accepting():
        return False

    resolved_source = Path(source_path).resolve()
    root = _resolve_images_dir(resolved_source, images_dir=images_dir, app_dir=app_dir)
    try:
        sha = digest or file_content_sha256(resolved_source)
    except OSError:
        return False
    if is_preview_synced(root, active_profile, sha, variant):
        return False

    fp = target_fingerprint(active_profile)
    sync_key = (str(root), fp, sha, variant)
    now = time.monotonic()
    with _sync_state_lock:
        if sync_key in _inflight_sync:
            return False
        cooldown_until = _failed_sync_until.get(sync_key, 0.0)
        if cooldown_until > now:
            return False
        _inflight_sync.add(sync_key)

    def _worker() -> None:
        from erp_web.context import peek_context

        try:
            ctx = peek_context()
            if ctx is not None and ctx.closed:
                return
            if not resolved_source.is_file():
                return
            thumb_path, actual_sha = ensure_local_variant(
                resolved_source, variant, images_dir=root, digest=sha,
            )
            if actual_sha != sha:
                return
            data = thumb_path.read_bytes()
            uploader(active_profile, data, sha, variant)
            mark_preview_synced(root, active_profile, sha, variant)
            with _sync_state_lock:
                _failed_sync_until.pop(sync_key, None)
        except Exception as exc:
            logger.debug("异步同步 S3 预览图跳过/失败 variant=%s sha=%s: %s", variant, sha[:12], exc)
            with _sync_state_lock:
                _failed_sync_until[sync_key] = time.monotonic() + _SYNC_FAILURE_COOLDOWN_SECONDS
        finally:
            with _sync_state_lock:
                _inflight_sync.discard(sync_key)

    try:
        executor = _get_sync_executor()
        release_guard.submit("图片批次", executor.submit, copy_context().run, _worker)
        return True
    except Exception:
        with _sync_state_lock:
            _inflight_sync.discard(sync_key)
        return False


def prepare_stored_image(
    app_dir: Path | str,
    dest_path: Path,
    *,
    profile: dict[str, Any] | None = None,
) -> str:
    """图片落盘后一次性生成 thumb / preview 本地 WebP 缩略图并触发异步 S3 同步。"""
    resolved = Path(dest_path).resolve()
    if not resolved.is_file():
        return ""
    try:
        digest = file_content_sha256(resolved)
    except OSError:
        return ""
    images_dir = (Path(app_dir) / "data" / "images").resolve()
    active_profile = profile if profile is not None else current_shared_s3_profile()
    for variant in ("thumb", "preview"):
        try:
            ensure_local_variant(resolved, variant, images_dir=images_dir, digest=digest)
        except Exception as exc:
            logger.debug("生成本地缩略图失败 path=%s variant=%s: %s", resolved.name, variant, exc)
            continue
        if active_profile:
            schedule_preview_sync(
                resolved,
                variant,
                images_dir=images_dir,
                digest=digest,
                profile=active_profile,
            )
    return digest


def extract_local_path_from_ref(value: str, app_dir: Path | str | None = None) -> Path | None:
    """从本地路径或 `/file?path=...` 引用中解析位于当前空间内的有效文件路径。"""
    text = str(value or "").strip()
    if not text:
        return None
    raw_path = ""
    if text.startswith("/file?"):
        parsed = urllib.parse.urlsplit(text)
        raw_path = urllib.parse.unquote(urllib.parse.parse_qs(parsed.query).get("path", [""])[0]).strip()
    elif text.lower().startswith(("http://", "https://", "data:", "blob:", "ml-id:")):
        return None
    else:
        parsed = urllib.parse.urlparse(text)
        if parsed.scheme and len(parsed.scheme) > 1:
            return None
        raw_path = text
    if not raw_path:
        return None
    from erp_web.services.workspace_files import owned_path

    candidate = Path(raw_path)
    if not candidate.is_absolute():
        if app_dir is not None:
            candidate = Path(app_dir) / candidate
        else:
            from erp_web.context import peek_context

            ctx = peek_context()
            if ctx is not None:
                candidate = ctx.paths.app_dir / candidate
    try:
        resolved = owned_path(candidate, app_dir=app_dir)
    except Exception:
        return None
    return resolved if resolved and resolved.is_file() else None


def resolve_display_urls(
    source_path: Path,
    *,
    images_dir: Path | None = None,
    app_dir: Path | str | None = None,
    s3_profile: dict[str, Any] | None = None,
    trigger_sync: bool = True,
) -> dict[str, str]:
    """为本地图片生成多档位 URL（CDN 优先 + 本地兜底），数据库不持久化任何 CDN 域名。"""
    resolved = Path(source_path).resolve()
    root = _resolve_images_dir(resolved, images_dir=images_dir, app_dir=app_dir)
    if not resolved.is_file() or not resolved.is_relative_to(root):
        raw_url = file_url(resolved)
        return {
            "thumb_url": raw_url,
            "preview_url": raw_url,
            "original_url": raw_url,
            "fallback_thumb_url": raw_url,
            "fallback_preview_url": raw_url,
            "content_sha256": "",
        }
    digest = file_content_sha256(resolved)
    version = digest[:12]
    original_url = file_url(resolved, v=version)
    fallback_thumb_url = file_url(resolved, variant="thumb", v=version)
    fallback_preview_url = file_url(resolved, variant="preview", v=version)

    thumb_url = fallback_thumb_url
    preview_url = fallback_preview_url
    if s3_profile:
        if is_preview_synced(root, s3_profile, digest, "thumb"):
            thumb_url = public_url(s3_profile, preview_storage_key(s3_profile, digest, "thumb"))
        elif trigger_sync:
            schedule_preview_sync(resolved, "thumb", images_dir=root, digest=digest, profile=s3_profile)
        if is_preview_synced(root, s3_profile, digest, "preview"):
            preview_url = public_url(s3_profile, preview_storage_key(s3_profile, digest, "preview"))
        elif trigger_sync:
            schedule_preview_sync(resolved, "preview", images_dir=root, digest=digest, profile=s3_profile)

    return {
        "thumb_url": thumb_url,
        "preview_url": preview_url,
        "original_url": original_url,
        "fallback_thumb_url": fallback_thumb_url,
        "fallback_preview_url": fallback_preview_url,
        "content_sha256": digest,
    }


__all__ = [
    "PREVIEW_VARIANT_SPECS",
    "THUMBS_DIR_NAME",
    "current_shared_s3_profile",
    "ensure_local_variant",
    "extract_local_path_from_ref",
    "file_content_sha256",
    "is_preview_synced",
    "local_variant_path",
    "mark_preview_synced",
    "normalize_image_bytes_for_storage",
    "prepare_stored_image",
    "preview_sync_epoch",
    "resolve_display_urls",
    "schedule_preview_sync",
    "shared_s3_profile_from_config",
]
