# -*- coding: utf-8 -*-
from __future__ import annotations

import copy
import hashlib
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.product_model import (
    SOURCE_IMAGE_ORIGINS,
    image_pool_refs,
    normalize_image_pool,
)
from erp_web.product_model.common import normalize_list
from erp_web.marketplace_registry import marketplace_spec
from erp_web.schemas.publish import (
    format_pending_asset_ref,
    is_pending_asset_ref,
    parse_pending_asset_ref,
)
from erp_web.services import image_media_service
from erp_web.services.local_urls import file_url

_UNSET = object()


if TYPE_CHECKING:
    from erp_web.context import AppPaths


def _runtime_paths(paths: AppPaths | None = None) -> AppPaths:
    """Resolve paths lazily so importing this dependency-light module stays inert."""

    if paths is not None:
        return paths
    from erp_web.context import get_context

    return get_context().paths


def image_items_from_paths(paths: list[str]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for raw_path in paths:
        path = Path(raw_path)
        if not path.exists() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        items.append(
            {
                "name": path.name,
                "path": str(path),
                "folder": str(path.parent),
                "url": f"/file?path={urllib.parse.quote(str(path), safe='')}",
                "size": f"{max(1, path.stat().st_size // 1024)} KB",
                "time": time.strftime("%m/%d %H:%M", time.localtime(path.stat().st_mtime)),
            }
        )
    return items


def image_files(folder: Path, recursive: bool = False) -> list[dict[str, str]]:
    if not folder.exists():
        return []
    paths = folder.rglob("*") if recursive else folder.iterdir()
    items: list[dict[str, str]] = []
    for path in paths:
        if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        items.append(
            {
                "name": path.name,
                "path": str(path),
                "folder": str(path.parent),
                "url": f"/file?path={urllib.parse.quote(str(path), safe='')}",
                "size": f"{max(1, path.stat().st_size // 1024)} KB",
                "time": time.strftime("%m/%d %H:%M", time.localtime(path.stat().st_mtime)),
            }
        )
    return sorted(items, key=lambda item: Path(item["path"]).stat().st_mtime, reverse=True)


def _is_web_image_ref(value: str) -> bool:
    lowered = value.strip().lower()
    return lowered.startswith(("http://", "https://", "data:", "blob:", "/file?", "ml-id:"))


def _is_local_image_ref(value: str) -> bool:
    value = value.strip()
    if not value or _is_web_image_ref(value):
        return False
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme and len(parsed.scheme) > 1:
        return False
    return bool(Path(value).suffix or "\\" in value or "/" in value or Path(value).is_absolute())


def _resolve_local_image_ref(value: str, app_dir: Path | None = None) -> Path | None:
    value = value.strip()
    if not _is_local_image_ref(value):
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = (app_dir or _runtime_paths().app_dir) / candidate
    from erp_web.services.workspace_files import owned_path
    return owned_path(candidate)


def _display_image_ref(value: str, app_dir: Path | None = None) -> str:
    value = value.strip()
    if not value:
        return ""
    if value.startswith("/file?"):
        return value
    if value.lower().startswith(("http://", "https://", "data:", "blob:", "ml-id:")):
        return value
    candidate = _resolve_local_image_ref(value, app_dir)
    if candidate and candidate.exists() and candidate.is_file():
        return file_url(candidate)
    return ""


def _display_image_variants(
    value: str,
    app_dir: Path | None = None,
    *,
    s3_profile: Any = _UNSET,
    trigger_sync: bool = True,
) -> dict[str, str]:
    """将本地路径或 `/file?path=...` 解析为多档位 URL（CDN 优先 + 本地兜底）。"""
    text = str(value or "").strip()
    if not text:
        return {
            "thumb_url": "",
            "preview_url": "",
            "original_url": "",
            "fallback_thumb_url": "",
            "fallback_preview_url": "",
            "content_sha256": "",
        }
    local_candidate = image_media_service.extract_local_path_from_ref(text, app_dir)
    if local_candidate is not None:
        profile = (
            image_media_service.current_shared_s3_profile()
            if s3_profile is _UNSET
            else s3_profile
        )
        return image_media_service.resolve_display_urls(
            local_candidate,
            app_dir=app_dir,
            s3_profile=profile,
            trigger_sync=trigger_sync,
        )
    fallback = _display_image_ref(text, app_dir)
    return {
        "thumb_url": fallback,
        "preview_url": fallback,
        "original_url": fallback,
        "fallback_thumb_url": fallback,
        "fallback_preview_url": fallback,
        "content_sha256": "",
    }


def _pool_display_item(
    item: dict[str, Any],
    app_dir: Path | None = None,
    *,
    s3_profile: Any = _UNSET,
) -> dict[str, Any]:
    raw_preview = str(item.get("preview_url") or "").strip()
    path = str(item.get("path") or "").strip()
    url = str(item.get("url") or "").strip()
    variants = {"thumb_url": "", "preview_url": "", "original_url": "", "fallback_thumb_url": "", "fallback_preview_url": "", "content_sha256": ""}
    for candidate_ref in (path, raw_preview, url):
        if not candidate_ref:
            continue
        resolved = _display_image_variants(candidate_ref, app_dir, s3_profile=s3_profile)
        if resolved["preview_url"] or resolved["original_url"]:
            variants = resolved
            break
    display_ref = variants["preview_url"] or variants["original_url"]
    has_local_ref = any(_is_local_image_ref(value) for value in (path, raw_preview, url))
    status = str(item.get("status") or "ready")
    note = str(item.get("note") or "")
    if has_local_ref and not display_ref and status == "ready":
        status = "missing_file"
        note = note or "文件不存在或路径错误"
    content_sha256 = str(item.get("content_sha256") or variants["content_sha256"] or "")
    return {
        "id": str(item.get("id") or ""),
        "path": path,
        "url": display_ref,
        "thumb_url": variants["thumb_url"],
        "preview_url": display_ref,
        "original_url": variants["original_url"] or display_ref,
        "fallback_thumb_url": variants["fallback_thumb_url"],
        "fallback_preview_url": variants["fallback_preview_url"],
        "origin": str(item.get("origin") or "source"),
        "derived_from_id": str(item.get("derived_from_id") or ""),
        "source_asset_id": str(item.get("source_asset_id") or ""),
        "target_language": str(item.get("target_language") or ""),
        "provider": str(item.get("provider") or ""),
        "usage": str(item.get("usage") or "detail"),
        "platforms": list(item.get("platforms") or []),
        "is_main": bool(item.get("is_main")),
        "selected": bool(item.get("selected")),
        "order": int(item.get("order") or 0),
        "status": status,
        "note": note,
        "storage_key": str(item.get("storage_key") or ""),
        "content_sha256": content_sha256,
        "delivery_provider": str(item.get("delivery_provider") or ""),
        "delivery_error": str(item.get("delivery_error") or ""),
        "width_px": item.get("width_px") or item.get("width"),
        "height_px": item.get("height_px") or item.get("height"),
        "size_label": str(item.get("size_label") or item.get("dimensions") or item.get("size") or ""),
    }


def _local_path_from_image_item(item: dict[str, Any]) -> Path | None:
    for key in ("path", "url", "preview_url"):
        value = str(item.get(key) or "").strip()
        if not value:
            continue
        if value.startswith("/file?"):
            parsed = urllib.parse.urlparse(value)
            path = urllib.parse.parse_qs(parsed.query).get("path", [""])[0]
            if path:
                from erp_web.services.workspace_files import owned_path
                candidate = owned_path(path)
                if candidate.exists():
                    return candidate
        if value.startswith("file:"):
            from erp_web.services.workspace_files import owned_path
            candidate = owned_path(urllib.parse.urlparse(value).path)
            if candidate.exists():
                return candidate
        if not value.startswith(("http://", "https://", "ml-id:")):
            from erp_web.services.workspace_files import owned_path
            candidate = owned_path(value)
            if candidate.exists():
                return candidate
    return None


def _read_image_dimensions_from_path(path: Path | None) -> tuple[int | None, int | None, str]:
    if not path or not path.exists() or not path.is_file():
        return None, None, "local image file not found"
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
            return int(width), int(height), ""
    except Exception as exc:
        return None, None, f"image size unavailable: {exc}"


def enrich_image_pool_item_dimensions(item: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(item)
    existing_width = normalized.get("width_px") or normalized.get("width")
    existing_height = normalized.get("height_px") or normalized.get("height")
    if existing_width and existing_height:
        normalized["width_px"] = existing_width
        normalized["height_px"] = existing_height
        normalized["size_label"] = normalized.get("size_label") or f"{existing_width}x{existing_height}"
        return normalized
    path = _local_path_from_image_item(normalized)
    width, height, note = _read_image_dimensions_from_path(path)
    if width and height:
        normalized["width_px"] = width
        normalized["height_px"] = height
        normalized["size_label"] = f"{width}x{height}"
    else:
        normalized["size_label"] = normalized.get("size_label") or "unknown"
        if note:
            existing_note = str(normalized.get("note") or "")
            normalized["note"] = existing_note if note in existing_note else (f"{existing_note}; {note}".strip("; "))
    return normalized


def enrich_product_image_dimensions(product: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(product or {})
    source = normalized.get("source") if isinstance(normalized.get("source"), dict) else {}
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    if pool:
        source["image_pool"] = normalize_image_pool(
            [enrich_image_pool_item_dimensions(item) for item in pool],
            "source",
        )
        source["images"] = image_pool_refs(
            source["image_pool"],
            SOURCE_IMAGE_ORIGINS,
        )
        normalized["source"] = source
    return normalized


def _source_pool_items(prod: dict[str, Any]) -> list[dict[str, Any]]:
    source = prod.get("source") if isinstance(prod.get("source"), dict) else {}
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    return normalize_image_pool(pool, "source")


def _source_only_pool_items(prod: dict[str, Any]) -> list[dict[str, Any]]:
    allowed = {"source", "local_upload", "extension"}
    return [item for item in _source_pool_items(prod) if str(item.get("origin") or "").strip() in allowed]


def source_image_refs(prod: dict[str, Any]) -> list[str]:
    source = prod.get("source") if isinstance(prod.get("source"), dict) else {}
    refs = image_pool_refs(
        _source_pool_items(prod),
        SOURCE_IMAGE_ORIGINS,
    )
    return refs or normalize_list(source.get("images"))


def current_image_pool(
    prod: dict[str, Any],
    paths: AppPaths | None = None,
) -> list[dict[str, Any]]:
    active_paths = _runtime_paths(paths)
    normalized = _source_pool_items(prod)
    generated_files = image_files(active_paths.chatgpt_dir, recursive=True)
    existing_keys = {
        (str(item.get("path") or "") or str(item.get("url") or "") or str(item.get("preview_url") or ""))
        for item in normalized
    }
    for file_item in generated_files:
        key = str(file_item.get("path") or file_item.get("url") or "")
        if key and key in existing_keys:
            continue
        normalized.append(
            {
                "id": f"gen_{len(normalized) + 1}",
                "path": str(file_item.get("path") or ""),
                "url": str(file_item.get("url") or ""),
                "preview_url": str(file_item.get("url") or file_item.get("path") or ""),
                "origin": "ai_generated",
                "usage": "scene",
                "platforms": [],
                "is_main": False,
                "selected": False,
                "order": len(normalized),
                "status": "ready",
                "note": "generated file sync",
            }
        )
    s3_profile = image_media_service.current_shared_s3_profile()
    return [
        _pool_display_item(enrich_image_pool_item_dimensions(item), active_paths.app_dir, s3_profile=s3_profile)
        for item in normalize_image_pool(normalized, "source")
    ]


def current_source_images(
    prod: dict[str, Any],
    paths: AppPaths | None = None,
) -> list[dict[str, str]]:
    active_paths = _runtime_paths(paths)
    s3_profile = image_media_service.current_shared_s3_profile()
    pool = [
        _pool_display_item(item, active_paths.app_dir, s3_profile=s3_profile)
        for item in _source_only_pool_items(prod)
    ]
    return pool or image_files(active_paths.source_dir)


def _is_external_source_item(item: dict[str, Any]) -> bool:
    return bool(
        str(item.get("url") or "").startswith(("http://", "https://"))
        and not any(
            item.get(field)
            for field in (
                "path",
                "storage_key",
                "delivery_provider",
                "hosting_profile_id",
                "delivery_fingerprint",
            )
        )
    )


def _mercadolibre_picture_id_from_item(item: dict[str, Any]) -> str:
    uploads = (
        item.get("platform_uploads")
        if isinstance(item.get("platform_uploads"), dict)
        else {}
    )
    mercado_upload = (
        uploads.get("mercadolibre")
        if isinstance(uploads.get("mercadolibre"), dict)
        else {}
    )
    return str(
        item.get("platform_picture_id")
        or item.get("mercadolibre_picture_id")
        or mercado_upload.get("picture_id")
        or mercado_upload.get("id")
        or ""
    ).strip()


def watermark_enabled_for_publish() -> bool:
    from erp_web.context import peek_context
    from erp_web.services.watermark_service import has_watermark_content, watermark_settings

    ctx = peek_context()
    if ctx is None:
        return False
    try:
        return has_watermark_content(watermark_settings(ctx.config.load_app_config()))
    except Exception:
        return False


def _active_app_dir(app_dir: Path | None = None) -> Path:
    if app_dir is not None:
        return app_dir
    from erp_web.context import peek_context

    ctx = peek_context()
    return ctx.paths.app_dir if ctx is not None else Path.cwd()


def canonical_publish_image_ref(
    item: dict[str, Any],
    platform: str,
    *,
    app_dir: Path | None = None,
    watermark_enabled: bool | None = None,
) -> str:
    """为平台 payload 解析规范图片引用。

    本地源图（以及 Yandex/Ozon 启用水印或曾打水印的外链源图）输出确定性的
    ``pending-asset:<asset_id>:<source_sha256>``，由发布执行期自动完成水印合成与上传；
    无水印的纯外链与无本地原图的已上传 Mercado picture_id 保持原值。
    """
    platform_key = str(platform or "").strip().lower()
    asset_id = str(item.get("id") or item.get("asset_id") or "").strip()
    active_app_dir = _active_app_dir(app_dir)
    from erp_web.services.image_content import MAX_IMAGE_BYTES, read_image_file
    from erp_web.services.image_source import source_image_path

    local_path: Path | None = None
    try:
        local_path = source_image_path(active_app_dir, item)
    except Exception:
        local_path = None
    if local_path is not None and asset_id:
        try:
            data = read_image_file(local_path)
        except OSError:
            data = b""
        if data and len(data) <= MAX_IMAGE_BYTES:
            return format_pending_asset_ref(asset_id, hashlib.sha256(data).hexdigest())

    if platform_key in {"yandex", "ozon"} and asset_id:
        remote_source = str(
            item.get("watermark_source_url")
            or (item.get("url") if _is_external_source_item(item) else "")
            or ""
        ).strip()
        if remote_source:
            enabled = (
                watermark_enabled_for_publish()
                if watermark_enabled is None
                else bool(watermark_enabled)
            )
            if enabled or str(item.get("watermark_fingerprint") or "").strip():
                remote_sha = hashlib.sha256(f"url:{remote_source}".encode("utf-8")).hexdigest()
                return format_pending_asset_ref(asset_id, remote_sha)
            return remote_source

    if platform_key == "mercadolibre":
        picture_id = _mercadolibre_picture_id_from_item(item)
        if picture_id:
            return f"ml-id:{picture_id}"
    return str(
        item.get("url")
        or item.get("path")
        or item.get("preview_url")
        or ""
    ).strip()


def image_pool_refs_for_platform(prod: dict[str, Any], platform: str) -> list[str]:
    platform = str(platform or "").strip().lower()
    pool = _source_pool_items(prod)
    if not pool:
        return []
    if marketplace_spec(platform) is None:
        return [str(item.get("url") or item.get("path") or item.get("preview_url") or "").strip() for item in pool if str(item.get("url") or item.get("path") or item.get("preview_url") or "").strip()]
    platform_items = [
        item
        for item in pool
        if (
            not item.get("platforms")
            or platform
            in [
                str(value).strip().lower()
                for value in (item.get("platforms") or [])
            ]
        )
        and str(item.get("status") or "").strip().lower() != "empty"
    ]
    selected_items = [item for item in platform_items if bool(item.get("selected"))]
    items = selected_items or platform_items
    items = sorted(items, key=lambda item: (0 if item.get("is_main") else 1, int(item.get("order") or 0)))
    watermark_enabled = watermark_enabled_for_publish()
    refs = [
        canonical_publish_image_ref(item, platform, watermark_enabled=watermark_enabled)
        for item in items
    ]
    return [ref for ref in refs if ref]


def _iter_leaf_payloads(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    if payload.get("kind") == "sku_group" and isinstance(payload.get("items"), list):
        return [
            row["payload"]
            for row in payload["items"]
            if isinstance(row, dict) and isinstance(row.get("payload"), dict)
        ]
    return [payload]


def payload_image_refs(platform: str, payload: Any) -> list[str]:
    platform_key = str(platform or "").strip().lower()
    refs: list[str] = []
    for leaf in _iter_leaf_payloads(payload):
        if platform_key == "yandex":
            catalog = leaf.get("catalog") if isinstance(leaf.get("catalog"), dict) else {}
            offer = catalog.get("offer") if isinstance(catalog.get("offer"), dict) else {}
            pics = offer.get("pictures") if isinstance(offer.get("pictures"), list) else leaf.get("pictures")
            if isinstance(pics, list):
                refs.extend(str(item or "").strip() for item in pics if str(item or "").strip())
        elif platform_key == "ozon":
            items = leaf.get("items") if isinstance(leaf.get("items"), list) else []
            first = items[0] if items and isinstance(items[0], dict) else {}
            pics = first.get("images") if isinstance(first.get("images"), list) else leaf.get("images")
            if isinstance(pics, list):
                refs.extend(str(item or "").strip() for item in pics if str(item or "").strip())
        elif platform_key == "mercadolibre":
            pics = leaf.get("pictures") if isinstance(leaf.get("pictures"), list) else []
            for pic in pics:
                if isinstance(pic, dict):
                    pic_id = str(pic.get("id") or "").strip()
                    if pic_id:
                        refs.append(pic_id)
                elif isinstance(pic, str) and pic.strip():
                    refs.append(pic.strip())
    return refs


def payload_needs_image_materialization(
    platform: str,
    payload: Any,
    product: dict[str, Any] | None = None,
    *,
    watermark_enabled: bool | None = None,
) -> bool:
    refs = payload_image_refs(platform, payload)
    if any(is_pending_asset_ref(ref) for ref in refs):
        return True
    platform_key = str(platform or "").strip().lower()
    if platform_key in {"yandex", "ozon"} and product:
        enabled = (
            watermark_enabled_for_publish()
            if watermark_enabled is None
            else bool(watermark_enabled)
        )
        if enabled:
            ref_set = set(refs)
            for item in _source_pool_items(product):
                candidate = str(
                    item.get("watermark_source_url")
                    or (item.get("url") if _is_external_source_item(item) else "")
                    or ""
                ).strip()
                if candidate and candidate in ref_set:
                    return True
    return False


def verify_pending_payload_sources(
    platform: str,
    payload: Any,
    product: dict[str, Any],
    *,
    app_dir: Path | None = None,
) -> None:
    """发布物化前核验 pending-asset 引用的源图未缺失且内容哈希未变。"""
    platform_key = str(platform or "").strip().lower()
    pending_refs: list[tuple[str, str]] = []
    for ref in payload_image_refs(platform_key, payload):
        parsed = parse_pending_asset_ref(ref)
        if parsed is not None:
            pending_refs.append(parsed)
    if not pending_refs:
        return
    pool_map = {
        str(item.get("id") or item.get("asset_id") or "").strip(): item
        for item in _source_pool_items(product)
        if isinstance(item, dict)
    }
    active_app_dir = _active_app_dir(app_dir)
    from erp_web.services.image_content import MAX_IMAGE_BYTES, read_image_file
    from erp_web.services.image_source import source_image_path

    seen: set[tuple[str, str]] = set()
    for asset_id, expected_sha in pending_refs:
        if (asset_id, expected_sha) in seen:
            continue
        seen.add((asset_id, expected_sha))
        item = pool_map.get(asset_id)
        if item is None:
            raise PublishAdapterError(
                "IMAGE_SOURCE_MISSING",
                f"原图资产 {asset_id} 已不存在，请重新预检后再发布",
                retryable=False,
            )
        local_path = source_image_path(active_app_dir, item)
        if local_path is not None:
            try:
                data = read_image_file(local_path)
            except OSError as exc:
                raise PublishAdapterError(
                    "IMAGE_SOURCE_MISSING",
                    f"原图文件 {asset_id} 无法读取，请重新导入图片并预检",
                    retryable=False,
                ) from exc
            if not data or len(data) > MAX_IMAGE_BYTES:
                raise PublishAdapterError(
                    "IMAGE_SOURCE_MISSING",
                    f"原图文件 {asset_id} 为空或超过 20 MiB 上限，请重新导入图片并预检",
                    retryable=False,
                )
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != expected_sha:
                raise PublishAdapterError(
                    "IMAGE_SOURCE_CHANGED",
                    f"原图 {asset_id} 在预检后内容已变化，请重新预检并确认后再发布",
                    retryable=False,
                )
            continue
        if platform_key in {"yandex", "ozon"}:
            remote_source = str(
                item.get("watermark_source_url")
                or (item.get("url") if _is_external_source_item(item) else "")
                or ""
            ).strip()
            if remote_source:
                actual_sha = hashlib.sha256(f"url:{remote_source}".encode("utf-8")).hexdigest()
                if actual_sha != expected_sha:
                    raise PublishAdapterError(
                        "IMAGE_SOURCE_CHANGED",
                        f"图片外链 {asset_id} 在预检后已变化，请重新预检并确认后再发布",
                        retryable=False,
                    )
                continue
        raise PublishAdapterError(
            "IMAGE_SOURCE_MISSING",
            f"原图文件 {asset_id} 已丢失，请重新导入图片并预检后再发布",
            retryable=False,
        )


def materialize_payload_images(
    platform: str,
    payload: dict[str, Any],
    prepared_product: dict[str, Any],
) -> dict[str, Any]:
    """把已批准 payload 中的 pending-asset（及需加水印外链）替换为本次上传的真实图片地址或 picture ID。

    返回深拷贝，不修改原 approved_payload，也不改动逐 SKU fingerprint。
    """
    platform_key = str(platform or "").strip().lower()
    outgoing = copy.deepcopy(payload)
    pool = _source_pool_items(prepared_product)
    by_asset_id: dict[str, str] = {}
    by_remote_source: dict[str, str] = {}
    for item in pool:
        if not isinstance(item, dict):
            continue
        asset_id = str(item.get("id") or item.get("asset_id") or "").strip()
        if platform_key == "mercadolibre":
            pic_id = _mercadolibre_picture_id_from_item(item)
            if asset_id and pic_id and not is_pending_asset_ref(pic_id):
                by_asset_id[asset_id] = pic_id
        else:
            delivered_url = str(item.get("url") or "").strip()
            if asset_id and delivered_url.startswith(("http://", "https://")):
                by_asset_id[asset_id] = delivered_url
                remote_source = str(item.get("watermark_source_url") or "").strip()
                if remote_source:
                    by_remote_source[remote_source] = delivered_url

    def resolve_ref(ref: str) -> str:
        parsed = parse_pending_asset_ref(ref)
        if parsed is not None:
            asset_id, _ = parsed
            resolved = by_asset_id.get(asset_id, "")
            if not resolved:
                raise PublishAdapterError(
                    "IMAGE_MATERIALIZATION_FAILED",
                    f"图片资产 {asset_id} 未生成可用的平台发布地址",
                    retryable=True,
                )
            return resolved
        if platform_key in {"yandex", "ozon"} and ref in by_remote_source:
            return by_remote_source[ref]
        return ref

    for leaf in _iter_leaf_payloads(outgoing):
        if platform_key == "yandex":
            catalog = leaf.get("catalog") if isinstance(leaf.get("catalog"), dict) else {}
            offer = catalog.get("offer") if isinstance(catalog.get("offer"), dict) else {}
            if isinstance(offer.get("pictures"), list):
                resolved_list = [resolve_ref(str(item or "").strip()) for item in offer["pictures"] if str(item or "").strip()]
                offer["pictures"] = list(dict.fromkeys(resolved_list))[:30]
            elif isinstance(leaf.get("pictures"), list):
                resolved_list = [resolve_ref(str(item or "").strip()) for item in leaf["pictures"] if str(item or "").strip()]
                leaf["pictures"] = list(dict.fromkeys(resolved_list))[:30]
        elif platform_key == "ozon":
            items = leaf.get("items") if isinstance(leaf.get("items"), list) else []
            first = items[0] if items and isinstance(items[0], dict) else {}
            if isinstance(first.get("images"), list):
                resolved_list = [resolve_ref(str(item or "").strip()) for item in first["images"] if str(item or "").strip()]
                first["images"] = list(dict.fromkeys(resolved_list))[:15]
            elif isinstance(leaf.get("images"), list):
                resolved_list = [resolve_ref(str(item or "").strip()) for item in leaf["images"] if str(item or "").strip()]
                leaf["images"] = list(dict.fromkeys(resolved_list))[:15]
        elif platform_key == "mercadolibre":
            if isinstance(leaf.get("pictures"), list):
                resolved_pics: list[dict[str, str]] = []
                seen_ids: set[str] = set()
                for pic in leaf["pictures"]:
                    if isinstance(pic, dict):
                        pic_id = str(pic.get("id") or "").strip()
                        if not pic_id:
                            continue
                        resolved_id = resolve_ref(pic_id)
                        if resolved_id not in seen_ids:
                            seen_ids.add(resolved_id)
                            resolved_pics.append({"id": resolved_id})
                leaf["pictures"] = resolved_pics
    return outgoing


def current_generated_images(paths: AppPaths | None = None) -> list[dict[str, str]]:
    return image_files(_runtime_paths(paths).chatgpt_dir, recursive=True)


def current_collect_debug_files(paths: AppPaths | None = None) -> list[dict[str, str]]:
    return image_files(_runtime_paths(paths).collect_debug_dir, recursive=True)


__all__ = [
    "_display_image_ref",
    "_is_local_image_ref",
    "_is_web_image_ref",
    "_local_path_from_image_item",
    "_pool_display_item",
    "_read_image_dimensions_from_path",
    "_resolve_local_image_ref",
    "_source_only_pool_items",
    "_source_pool_items",
    "canonical_publish_image_ref",
    "current_collect_debug_files",
    "current_generated_images",
    "current_image_pool",
    "current_source_images",
    "enrich_image_pool_item_dimensions",
    "enrich_product_image_dimensions",
    "image_files",
    "image_items_from_paths",
    "image_pool_refs_for_platform",
    "materialize_payload_images",
    "payload_image_refs",
    "payload_needs_image_materialization",
    "source_image_refs",
    "verify_pending_payload_sources",
    "watermark_enabled_for_publish",
]
