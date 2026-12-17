"""供本机 OCR 和视觉读取共用的远程原图副本，不改写商品图池。"""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
import time

from erp_web.product_model.common import SOURCE_IMAGE_ORIGINS
from erp_web.schemas.external_requests import ExternalRequestBlocked, ExternalRequestNotSent
from erp_web.schemas.image_hosting import ImageHostingError
from .image_content import image_content, read_image_file
from .image_source import read_source_image, source_image_path

# 同一工作区的页面和对话可能同时取图。只串行化相同地址附近的下载，不持有商品锁。
_DOWNLOAD_LOCKS = tuple(Lock() for _ in range(64))
_CACHE_SECONDS = 3600
_ORIGINS = SOURCE_IMAGE_ORIGINS | {"local_upload"}


def source_url(item: dict) -> str:
    if any(item.get(k) for k in (
        "watermark_fingerprint", "delivery_provider", "storage_key", "hosting_profile_id", "delivery_fingerprint",
    )):
        return item.get("watermark_source_url") or ""
    return item.get("url") or item.get("preview_url") or ""


def is_original(item: dict) -> bool:
    return (item.get("origin") in _ORIGINS and not item.get("derived_from_id")
            and item.get("status") not in {"empty", "pending", "failed", "error"})


class SkuOriginals:
    def __init__(self, paths):
        self.root = paths.app_dir
        self._directory = paths.images_dir / "sku-originals"

    def _base(self, item: dict) -> Path | None:
        url = source_url(item)
        if (not is_original(item) or item.get("path") or not url.startswith(("https://", "http://"))):
            return None
        key = sha256(url.encode()).hexdigest()
        return self._directory / key[:2] / key

    def cached(self, item: dict) -> Path | None:
        base = self._base(item)
        if base:
            for ext in (".jpg", ".png", ".webp"):
                path = base.with_suffix(ext)
                try:
                    if time.time() - path.stat().st_mtime <= _CACHE_SECONDS:
                        return path
                except FileNotFoundError:
                    continue
        return None

    def digest(self, item: dict) -> str:
        """写入和恢复时只能命中当前副本，禁止在商品锁内发网络请求。"""
        try:
            # 本地原件可能已重新编码。与 OCR 一致，按实际读取的字节核对历史回执。
            path = source_image_path(self.root, item)
            if not path:
                if item.get("path"):
                    return ""
                if item.get("content_sha256"):
                    return item["content_sha256"]
                path = self.cached(item)
            if path:
                return sha256(read_image_file(path)).hexdigest()
        except (OSError, ValueError, ImageHostingError):
            pass
        return ""

    def fetch(self, item: dict, timeout: float) -> tuple[bytes, str]:
        path = source_image_path(self.root, item)
        base = None if path else self._base(item)
        if not base:
            data = read_source_image(path, source_url(item), account_id="product-image-read",
                                     timeout=timeout, allow_query=True)
            digest, _, mime = image_content(data)
            if not path and item.get("content_sha256") and item["content_sha256"] != digest:
                raise ImageHostingError("IMAGE_CHANGED", "远程原图已变更，请重新采集。")
            return data, mime
        lock = _DOWNLOAD_LOCKS[int(base.name[:2], 16) % len(_DOWNLOAD_LOCKS)]
        deadline = time.monotonic() + timeout
        if not lock.acquire(timeout=timeout):
            raise TimeoutError("获取原图超时")
        try:
            cached = self.cached(item)
            if cached:
                try:
                    data = read_image_file(cached)
                    digest, _, mime = image_content(data)
                    if not item.get("content_sha256") or item["content_sha256"] == digest:
                        return data, mime
                except (OSError, ImageHostingError):
                    pass
            data = read_source_image(None, source_url(item), account_id="product-image-read",
                                     timeout=max(.01, deadline - time.monotonic()), allow_query=True)
            digest, ext, mime = image_content(data)
            if item.get("content_sha256") and item["content_sha256"] != digest:
                raise ImageHostingError("IMAGE_CHANGED", "远程原图已变更，请重新采集。")
            base.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temp = NamedTemporaryFile(dir=base.parent, delete=False)
            pending = Path(temp.name)
            try:
                with temp:
                    temp.write(data)
                pending.replace(base.with_suffix("." + ext))
            finally:
                pending.unlink(missing_ok=True)
            return data, mime
        finally:
            lock.release()

    def prepare(self, product: dict, sku_ids: list[str]) -> int:
        """仅由页面显式请求当前 SKU 所绑定的原图，客户端不能指定下载地址。"""
        bound = {s["id"]: s.get("image_asset_id") for s in product["sku_items"] if not s.get("bundle_components")}
        if not set(sku_ids) <= bound.keys():
            raise ValueError("商品规格已变更，请刷新。")
        wanted = {bound[sid] for sid in sku_ids} - {None, ""}
        pool = {}
        for item in product["source"]["image_pool"]:
            aid = item["id"]
            if aid in wanted:
                pool[aid] = item if aid not in pool else None
        items = [item for item in pool.values() if item and self._base(item)]
        deadline = time.monotonic() + 20

        def load(item):
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or source_image_path(self.root, item):
                    return False
                self.fetch(item, min(remaining, 10))
                return True
            except (ImageHostingError, OSError, ExternalRequestBlocked, ExternalRequestNotSent):
                return False

        with ThreadPoolExecutor(max_workers=6) as workers:
            futures = [workers.submit(copy_context().run, load, item) for item in items]
            return sum(f.result() for f in futures)
