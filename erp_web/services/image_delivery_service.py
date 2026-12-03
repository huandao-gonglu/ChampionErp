"""发布图片的唯一交付边界：外部直链与当前默认 S3 目标。"""
from __future__ import annotations

from copy import deepcopy
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from threading import BoundedSemaphore, local
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from erp_web.context import AppPaths
from erp_web.product_model import draft_image_asset_ids, normalize_image_pool
from erp_web.product_model.sku_model import selected_skus
from erp_web.product_model.sku_image_model import sku_image_asset
from erp_web.schemas.image_hosting import DeliveredImage, ImageHostingError
from erp_web.services.image_hosting_config import config_version, default_profile, target_fingerprint, validate_public_url
from erp_web.services.image_content import MAX_IMAGE_BYTES, image_content, read_image_file
from erp_web.services.s3_image_storage import S3ImageStorage
from erp_web.services.image_source import source_image_path
from erp_web.services.watermark_assets import publication_image
from erp_web.services.watermark_service import has_watermark_content, watermark_fingerprint, watermark_settings


# 所有素材准备请求共用传输上限；每个线程单独装配 SDK 客户端。
IMAGE_DELIVERY_WORKERS = 4
_delivery_slots = BoundedSemaphore(IMAGE_DELIVERY_WORKERS)


@dataclass(frozen=True)
class ImageDeliveryProblem:
    asset_id: str
    code: str
    message: str
    next_action: str


@dataclass
class ImageInspectionCache:
    """仅在一次发布校验中复用同一资产的检查；下次校验必须重新读取。"""
    profile: dict | None = field(default=None, repr=False)
    results: dict[str, tuple[dict, ImageDeliveryProblem | None]] = field(default_factory=dict)
    watermark: dict | None = field(default=None, repr=False)
    watermark_fp: str | None = field(default=None, repr=False)
    normalized_pool_source: list | None = field(default=None, repr=False)
    normalized_pool: list[dict] | None = field(default=None, repr=False)
    pool_ids: set[str] | None = field(default=None, repr=False)


class ImageHttpsProvider(Protocol):
    name: str

    def deliver(self, *, source_path: Path | None, storage_key: str, content_sha256: str) -> DeliveredImage: ...


def build_image_https_provider(profile: dict) -> ImageHttpsProvider:
    # 第一版只有一个托管适配器；外部直链是素材来源，不能注册为托管类型。
    return S3ImageStorage(profile)


class ImageDeliveryService:
    def __init__(self, paths: AppPaths, config_loader: Callable[[], dict], provider_factory=build_image_https_provider):
        self.paths = paths
        self.config_loader = config_loader
        self.provider_factory = provider_factory

    def current_profile(self) -> dict:
        return default_profile(self.config_loader())

    def inspect_mercado_sources(self, product: dict) -> list[ImageDeliveryProblem]:
        """预检只核验 Mercado 源图可读性；不要求提前上传或校验水印交付态。"""
        watermark = watermark_settings(self.config_loader())
        fingerprint = watermark_fingerprint(watermark)
        pool = normalize_image_pool(product.get("source", {}).get("image_pool", []))
        ids = self._target_asset_ids(product, pool, "mercadolibre")
        problems = []
        for item in pool:
            if item["id"] not in ids:
                continue
            path = self._source_path(item)
            previous = item.get("platform_uploads", {}).get("mercadolibre", {})
            try:
                if path is not None:
                    with path.open("rb") as stream:
                        if not stream.read(1) or path.stat().st_size > MAX_IMAGE_BYTES:
                            raise ImageHostingError("IMAGE_SOURCE_MISSING", "图片为空或超过 20 MiB 上限", "导入有效图片后重试")
                    continue
                if not fingerprint and not previous.get("watermark_fingerprint"):
                    continue
                if previous.get("watermark_fingerprint", "") != fingerprint:
                    raise ImageHostingError("IMAGE_SOURCE_MISSING", "原图不存在，无法更新水印，请重新导入原图")
            except (ImageHostingError, OSError) as exc:
                problems.append(ImageDeliveryProblem(item["id"], getattr(exc, "code", "IMAGE_SOURCE_MISSING"), str(exc), getattr(exc, "next_action", "重新导入图片")))
        return problems

    def _source_path(self, item: dict) -> Path | None:
        return source_image_path(self.paths.app_dir, item)

    @staticmethod
    def _target_asset_ids(product: dict, pool: list[dict], platform: str) -> set[str]:
        draft = product.get("drafts", {}).get(platform, {})
        ids = set(draft_image_asset_ids(draft.get("images")))
        for fact, _ in selected_skus(product, draft):
            asset = sku_image_asset(product, fact)
            if asset:
                ids.add(str(asset["id"]))
        if ids:
            return ids
        candidates = [item for item in pool if not item.get("platforms") or platform in item["platforms"]]
        selected = [item for item in candidates if item.get("selected")]
        return {item["id"] for item in selected or candidates}

    @staticmethod
    def _external(item: dict) -> bool:
        # 有本地源身份或托管标记的 URL 属于项目管理的交付结果。
        return bool(str(item.get("url") or "").startswith(("http://", "https://"))
                    and not any(item.get(field) for field in ("path", "storage_key", "delivery_provider", "hosting_profile_id", "delivery_fingerprint")))

    def _inspect_image(self, item: dict, cache: ImageInspectionCache) -> None:
        if cache.watermark is None:
            cache.watermark = watermark_settings(self.config_loader())
            cache.watermark_fp = watermark_fingerprint(cache.watermark)
        watermark = cache.watermark
        fingerprint_watermark = cache.watermark_fp or ""
        if self._external(item) and not has_watermark_content(watermark):
            validate_public_url(item["url"])
            return
        path = self._source_path(item)
        if str(item.get("url") or "").startswith(("data:", "blob:", "ml-id:")) and path is None:
            raise ImageHostingError("IMAGE_NOT_PUBLIC", "该图片地址不能直接用于平台发布", "导入有效本地图片后重试")
        if cache.profile is None:
            cache.profile = self.current_profile()
        profile = cache.profile
        fingerprint = target_fingerprint(profile)
        same_target = (item.get("delivery_provider") == "s3_compatible" and item.get("hosting_profile_id") == profile["id"]
                       and item.get("delivery_fingerprint") == fingerprint)
        remote_source = item.get("watermark_source_url") or (item.get("url") if self._external(item) else "")
        if path is None and not same_target and not remote_source:
            raise ImageHostingError("IMAGE_SOURCE_MISSING", "源图片不存在，无法使用当前托管目标发布", "重新导入源图片")
        if remote_source and path is None:
            validate_public_url(remote_source)
            return
        if path is None and item.get("watermark_fingerprint", "") != fingerprint_watermark:
            raise ImageHostingError("IMAGE_SOURCE_MISSING", "原图不存在，无法更新水印，请重新导入原图")
        if path is not None:
            # 预检只检查可读性与大小；完整解码、水印合成与上传在真正发布提交时统一执行。
            with path.open("rb") as stream:
                if not stream.read(1) or path.stat().st_size > MAX_IMAGE_BYTES:
                    raise ImageHostingError("IMAGE_SOURCE_MISSING", "图片为空或超过 20 MiB 上限", "导入有效图片后重试")
            return
        if not (item.get("storage_key") and item.get("content_sha256")):
            raise ImageHostingError("IMAGE_SOURCE_MISSING", "源图片与可复用交付记录均不存在")

    def inspect_product(self, product: dict, platform: str, *, cache: ImageInspectionCache | None = None) -> list[ImageDeliveryProblem]:
        """预检源图可读性、外链合法性与默认 S3 托管配置；不要求提前打水印或上传，全程无网络。"""
        cache = cache if cache is not None else ImageInspectionCache()
        raw_pool = product.get("source", {}).get("image_pool", [])
        if (
            isinstance(raw_pool, list)
            and cache.normalized_pool is not None
            and cache.normalized_pool_source is raw_pool
        ):
            pool = cache.normalized_pool
            pool_ids = cache.pool_ids if cache.pool_ids is not None else {item["id"] for item in pool}
        else:
            pool = normalize_image_pool(raw_pool)
            pool_ids = {item["id"] for item in pool}
            if isinstance(raw_pool, list):
                cache.normalized_pool_source = raw_pool
                cache.normalized_pool = pool
                cache.pool_ids = pool_ids
        ids = self._target_asset_ids(product, pool, platform)
        problems = []
        for item in pool:
            if item["id"] not in ids:
                continue
            key = item["id"]
            cached = cache.results.get(key)
            if cached is not None and (cached[0] is item or cached[0] == item):
                problem = cached[1]
            else:
                problem = None
                try:
                    self._inspect_image(item, cache)
                except (ImageHostingError, OSError) as exc:
                    problem = ImageDeliveryProblem(item["id"], getattr(exc, "code", "IMAGE_SOURCE_MISSING"), str(exc), getattr(exc, "next_action", "重新导入图片"))
                cache.results[key] = (item if pool is cache.normalized_pool else deepcopy(item), problem)
            if problem is not None:
                problems.append(problem)
        for asset_id in sorted(ids - pool_ids):
            problems.append(ImageDeliveryProblem(asset_id, "IMAGE_SOURCE_MISSING", "草稿引用的图片不在图片池中", "从图片池重新选择图片"))
        return problems

    def prepare_product(self, product: dict, platform: str) -> dict:
        watermark = watermark_settings(self.config_loader())
        fingerprint_watermark = watermark_fingerprint(watermark)
        prepared = deepcopy(product)
        pool = normalize_image_pool(prepared.get("source", {}).get("image_pool", []))
        ids = self._target_asset_ids(prepared, pool, platform)
        pending_items = []
        for item in pool:
            if item["id"] not in ids:
                continue
            if self._external(item) and not has_watermark_content(watermark):
                validate_public_url(item["url"])
            else:
                pending_items.append(item)
        if not pending_items:
            prepared.setdefault("source", {})["image_pool"] = pool
            return prepared
        profile = self.current_profile()
        providers = local()

        def deliver(item: dict) -> dict:
            with _delivery_slots:
                if not hasattr(providers, "provider"):
                    providers.provider = self.provider_factory(profile)
                source_path = self._source_path(item)
                remote_source = str(item.get("watermark_source_url") or (item.get("url") if self._external(item) else "") or "")
                if has_watermark_content(watermark) or (item.get("watermark_fingerprint") and remote_source):
                    with publication_image(source_path, remote_source, watermark) as (target, source_sha):
                        delivered = providers.provider.deliver(source_path=target, storage_key="", content_sha256="")
                        if delivered.content_sha256 != image_content(read_image_file(target))[0]:
                            raise ImageHostingError("IMAGE_DELIVERY_STALE", "水印交付内容不一致，请重新发布")
                    return {**delivered.fields(), "watermark_fingerprint": fingerprint_watermark,
                            "delivery_source_sha256": source_sha, "watermark_source_url": remote_source}
                if item.get("watermark_fingerprint") and source_path is None:
                    raise ImageHostingError("IMAGE_SOURCE_MISSING", "原图不存在，无法移除水印，请重新导入原图")
                before_sha256 = image_content(read_image_file(source_path))[0] if source_path else ""
                if source_path is None:
                    if item.get("hosting_profile_id") != profile["id"] or item.get("delivery_fingerprint") != target_fingerprint(profile):
                        raise ImageHostingError("IMAGE_SOURCE_MISSING", "源图片不存在，不能切换托管目标")
                delivered = providers.provider.deliver(source_path=source_path, storage_key=str(item.get("storage_key") or ""), content_sha256=str(item.get("content_sha256") or ""))
                if source_path is not None and (before_sha256 != delivered.content_sha256 or image_content(read_image_file(source_path))[0] != delivered.content_sha256):
                    raise ImageHostingError("IMAGE_DELIVERY_STALE", "上传期间源图片内容已变化，请重新发布")
                fields = delivered.fields()
                if item.get("watermark_fingerprint"):
                    fields.update(watermark_fingerprint="", delivery_source_sha256="", watermark_source_url="")
                return fields

        # 只保留至多四个在途任务；发生错误后不再派发剩余图片。
        # 返回前等待已发出的请求结束，原请求审计上下文传入每个工作线程。
        items = iter(pending_items)
        with ThreadPoolExecutor(max_workers=IMAGE_DELIVERY_WORKERS, thread_name_prefix="image-delivery") as executor:
            pending = {}
            def submit_next() -> None:
                item = next(items, None)
                if item is not None:
                    pending[executor.submit(copy_context().run, deliver, item)] = item
            for _ in range(IMAGE_DELIVERY_WORKERS):
                submit_next()
            try:
                while pending:
                    completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                    results = [(future, future.result()) for future in completed]
                    for future, fields in results:
                        item = pending.pop(future)
                        item.update(fields)
                        item.pop("delivery_error", None)
                    for _ in completed:
                        submit_next()
            except BaseException:
                for future in pending:
                    future.cancel()
                raise
        try:
            if watermark_fingerprint(watermark_settings(self.config_loader())) != fingerprint_watermark:
                raise ImageHostingError("IMAGE_DELIVERY_STALE", "上传期间水印设置已变化，请重新发布")
            current = self.current_profile()
            if current["id"] != profile["id"] or config_version(current) != config_version(profile):
                raise ImageHostingError("IMAGE_DELIVERY_STALE", "上传期间托管配置已变化，请重新发布")
        except ImageHostingError:
            raise ImageHostingError("IMAGE_DELIVERY_STALE", "上传期间图片托管或水印设置已变化，请重新发布") from None
        prepared.setdefault("source", {})["image_pool"] = pool
        return prepared


__all__ = ["ImageDeliveryService", "ImageDeliveryProblem", "ImageHttpsProvider", "build_image_https_provider"]
