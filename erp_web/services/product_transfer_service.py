# -*- coding: utf-8 -*-
"""采集箱商品 ZIP 导出与导入服务。

导出的 ZIP 包包含 ``manifest.json`` 与 ``assets/<asset_key>`` 原始图片与视频：
- 只包含采集箱商品事实、SKU 及通用图片资产，不包含草稿箱与平台上传态；
- 图片直接以原始二进制存储在 ZIP 内（无 Base64 膨胀与重复压缩开销）；
- 导入时先完成 ZIP 安全性、版本、结构与图片完整性全量预校验，
  全部通过后再写入目标账号的 ``data/images`` 目录与数据库。
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import io
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from uuid import uuid4
import zipfile

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore[assignment]

from erp_web.product_model import validate_product_root_fields
from erp_web.schemas.product import PRODUCT_SCHEMA_VERSION
from erp_web.services.video_transfer import (
    check_archive_videos,
    export_video_paths,
    restore_archive_videos,
    restored_video_asset,
)
from erp_web.schemas.requests import RequestValidationError
from erp_web.services import export_archive_store, image_service
from erp_web.services.workspace_files import owned_path
from erp_web.stores.product_store import (
    ProductStore,
    RetiredCategorySchemaFieldError,
    normalize_product_fields,
    reject_retired_product_category_fields,
)

EXPORT_FORMAT = "champion-erp.library-products"
EXPORT_VERSION = 2
SUPPORTED_EXPORT_VERSIONS = frozenset({1, EXPORT_VERSION})
ZIP_CONTENT_TYPES = frozenset({
    "application/zip",
    "application/x-zip-compressed",
    "application/octet-stream",
})

MAX_IMPORT_PRODUCTS = 200
MAX_ZIP_ENTRIES = 2000
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
MAX_SINGLE_ASSET_BYTES = 15 * 1024 * 1024
MAX_TOTAL_EXPORT_ASSET_BYTES = 128 * 1024 * 1024
MAX_TOTAL_IMPORT_ASSET_BYTES = 128 * 1024 * 1024

_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_ASSET_KEY_PATTERN = re.compile(r"^asset_[0-9a-f]{16}\.(?:jpg|jpeg|png|webp)$")

_STRIPPED_PRODUCT_KEYS = (
    "drafts",
    "publish_preview",
    "workflow_statuses",
    "copy_results",
    "product_file_path",
)

_SOURCE_REMOTE_IMAGE_ORIGINS = frozenset({
    "",
    "source",
    "1688",
    "collected",
    "remote",
})

_STRIPPED_IMAGE_KEYS = (
    "platform_picture_id",
    "mercadolibre_picture_id",
    "upload_status",
    "upload_error",
    "uploaded_at",
    "platform_uploads",
)


@lru_cache(maxsize=1)
def _current_app_version() -> str:
    package_json = Path(__file__).resolve().parents[2] / "front" / "package.json"
    try:
        data = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("version") or "").strip() if isinstance(data, dict) else ""


def _is_exact_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_remote_url(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    parsed = urlparse(text)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _local_candidate_path(raw: str, app_dir: Path) -> Path | None:
    text = str(raw or "").strip()
    if not text or _is_remote_url(text) or text.startswith("data:"):
        return None
    if text.startswith("/file?"):
        query = parse_qs(urlparse(text).query)
        extracted = (query.get("path") or [""])[0]
        text = unquote(extracted).strip()
        if not text:
            return None
    try:
        candidate = owned_path(text, app_dir=app_dir)
    except RequestValidationError:
        return None
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def _collect_local_asset(
    file_path: Path,
    *,
    asset_manifest: dict[str, dict[str, str]],
    asset_paths: dict[str, Path],
    path_to_key: dict[str, str],
    total_bytes: list[int],
) -> str:
    resolved = str(file_path.resolve())
    if resolved in path_to_key:
        return path_to_key[resolved]
    try:
        file_size = file_path.stat().st_size
    except OSError:
        return ""
    if file_size <= 0 or file_size > MAX_SINGLE_ASSET_BYTES:
        return ""
    try:
        with file_path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()[:16]
    except OSError:
        return ""
    suffix = file_path.suffix.lower() or ".png"
    if suffix == ".jpe":
        suffix = ".jpg"
    if suffix not in image_service.IMAGE_SUFFIXES:
        suffix = ".png"
    mime = mimetypes.guess_type(f"file{suffix}")[0] or "image/png"
    key = f"asset_{digest}{suffix}"
    if key not in asset_paths:
        if total_bytes[0] + file_size > MAX_TOTAL_EXPORT_ASSET_BYTES:
            return ""
        total_bytes[0] += file_size
        asset_paths[key] = file_path
        asset_manifest[key] = {
            "filename": file_path.name,
            "content_type": mime,
        }
    path_to_key[resolved] = key
    return key


def _prefer_remote_url_for_source_image(item: dict[str, Any]) -> str:
    """源平台采集原图若本身带有公开 HTTP(S) 外链，直接导出外链，不重复打包本地缓存大图。"""
    origin = str(item.get("origin") or "").strip().lower()
    if origin not in _SOURCE_REMOTE_IMAGE_ORIGINS:
        return ""
    for field in ("url", "preview_url"):
        candidate = str(item.get(field) or "").strip()
        if _is_remote_url(candidate):
            return candidate
    return ""


def _prepare_product_for_export(
    product: dict[str, Any],
    *,
    app_dir: Path,
    asset_manifest: dict[str, dict[str, str]],
    asset_paths: dict[str, Path],
    path_to_key: dict[str, str],
    total_bytes: list[int],
) -> dict[str, Any]:
    exported = deepcopy(product)
    for key in _STRIPPED_PRODUCT_KEYS:
        exported.pop(key, None)
    exported["schema_version"] = PRODUCT_SCHEMA_VERSION

    source = exported.get("source") if isinstance(exported.get("source"), dict) else {}
    export_video_paths(source, app_dir, asset_paths, total_bytes, MAX_TOTAL_EXPORT_ASSET_BYTES)
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    ref_to_asset_key: dict[str, str] = {}
    ref_to_remote_url: dict[str, str] = {}
    cleaned_pool: list[dict[str, Any]] = []

    for raw_item in pool:
        if not isinstance(raw_item, dict):
            continue
        item = deepcopy(raw_item)
        for key in _STRIPPED_IMAGE_KEYS:
            item.pop(key, None)

        preferred_remote = _prefer_remote_url_for_source_image(item)
        if preferred_remote:
            for ref_field in ("path", "local_path", "preview_url", "url"):
                ref_val = str(item.get(ref_field) or "").strip()
                if ref_val and not _is_remote_url(ref_val):
                    ref_to_remote_url[ref_val] = preferred_remote
            item.pop("export_asset_key", None)
            item["path"] = ""
            item["local_path"] = ""
            item["url"] = preferred_remote
            item["preview_url"] = preferred_remote
            cleaned_pool.append(item)
            continue

        local_file: Path | None = None
        for ref_field in ("path", "local_path", "preview_url", "url"):
            local_file = _local_candidate_path(str(item.get(ref_field) or ""), app_dir)
            if local_file is not None:
                break

        asset_key = ""
        if local_file is not None:
            asset_key = _collect_local_asset(
                local_file,
                asset_manifest=asset_manifest,
                asset_paths=asset_paths,
                path_to_key=path_to_key,
                total_bytes=total_bytes,
            )

        if asset_key:
            for ref_field in ("path", "local_path", "preview_url", "url"):
                ref_val = str(item.get(ref_field) or "").strip()
                if ref_val and not _is_remote_url(ref_val):
                    ref_to_asset_key[ref_val] = asset_key
            item["export_asset_key"] = asset_key
            item["path"] = ""
            item["local_path"] = ""
            if not _is_remote_url(str(item.get("url") or "")):
                item["url"] = ""
            item["preview_url"] = item.get("url") or ""
        else:
            item["path"] = ""
            item["local_path"] = ""
            remote = str(item.get("url") or "").strip()
            if not _is_remote_url(remote):
                remote = str(item.get("preview_url") or "").strip()
            if _is_remote_url(remote):
                item["url"] = remote
                item["preview_url"] = remote
            else:
                item["url"] = ""
                item["preview_url"] = ""
        cleaned_pool.append(item)

    source["image_pool"] = cleaned_pool

    raw_images = source.get("images") if isinstance(source.get("images"), list) else []
    cleaned_images: list[str] = []
    for ref in raw_images:
        text = str(ref or "").strip()
        if not text:
            continue
        if _is_remote_url(text):
            cleaned_images.append(text)
            continue
        if text in ref_to_remote_url:
            cleaned_images.append(ref_to_remote_url[text])
            continue
        mapped = ref_to_asset_key.get(text)
        if not mapped:
            local_file = _local_candidate_path(text, app_dir)
            if local_file is not None:
                mapped = _collect_local_asset(
                    local_file,
                    asset_manifest=asset_manifest,
                    asset_paths=asset_paths,
                    path_to_key=path_to_key,
                    total_bytes=total_bytes,
                )
        if mapped:
            cleaned_images.append(f"asset://{mapped}")
    source["images"] = cleaned_images
    exported["source"] = source

    sku_items = exported.get("sku_items") if isinstance(exported.get("sku_items"), list) else []
    for sku in sku_items:
        if not isinstance(sku, dict):
            continue
        for field in ("image", "image_url", "image_ref"):
            val = str(sku.get(field) or "").strip()
            if not val or _is_remote_url(val):
                continue
            if val in ref_to_remote_url:
                sku[field] = ref_to_remote_url[val]
                continue
            mapped = ref_to_asset_key.get(val)
            if not mapped:
                local_file = _local_candidate_path(val, app_dir)
                if local_file is not None:
                    mapped = _collect_local_asset(
                        local_file,
                        asset_manifest=asset_manifest,
                        asset_paths=asset_paths,
                        path_to_key=path_to_key,
                        total_bytes=total_bytes,
                    )
            sku[field] = f"asset://{mapped}" if mapped else ""

    return exported


def _read_zip_member_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
    label: str,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise RequestValidationError(
                    f"{label} 解压大小超过限制（最大 {max_bytes // (1024 * 1024)} MB）。"
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _validate_zip_entry_paths(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise RequestValidationError(f"ZIP 包内文件数过多（最多 {MAX_ZIP_ENTRIES} 个）。")
    entries: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        raw_name = info.filename
        if not raw_name or raw_name.endswith("/"):
            continue
        if "\\" in raw_name or raw_name.startswith("/") or ":" in raw_name:
            raise RequestValidationError(f"ZIP 包包含不安全的文件路径：{raw_name}")
        # 拒绝 POSIX 符号链接条目。
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise RequestValidationError(f"ZIP 包不允许包含符号链接：{raw_name}")
        posix = PurePosixPath(raw_name)
        if any(part in {"", ".", ".."} for part in posix.parts):
            raise RequestValidationError(f"ZIP 包包含不安全的文件路径：{raw_name}")
        normalized = posix.as_posix()
        if normalized in entries:
            raise RequestValidationError(f"ZIP 包包含重复文件路径：{normalized}")
        entries[normalized] = info
    return entries


def _validate_image_bytes(raw: bytes, suffix: str, asset_key: str) -> None:
    if not raw:
        raise RequestValidationError(f"图片资产内容为空：{asset_key}")
    if suffix not in image_service.IMAGE_SUFFIXES:
        raise RequestValidationError(f"图片资产格式不受支持：{asset_key}")
    if Image is not None:
        try:
            with Image.open(io.BytesIO(raw)) as img:
                img.verify()
        except Exception:
            raise RequestValidationError(f"图片资产内容损坏或不是合法图片：{asset_key}") from None


def _validate_import_envelope(body: Any) -> tuple[list[Any], dict[str, Any]]:
    if not isinstance(body, dict):
        raise RequestValidationError("采集箱导入包中的 manifest.json 格式无效。")
    fmt = str(body.get("format") or "").strip()
    if fmt != EXPORT_FORMAT:
        raise RequestValidationError("不支持的导入文件格式，请选择从采集箱导出的商品 ZIP 文件。")

    version = body.get("version")
    if not _is_exact_int(version):
        raise RequestValidationError("导入包缺少有效的格式版本号（version）。")
    if version > EXPORT_VERSION:
        raise RequestValidationError(
            f"导入包格式版本（v{version}）高于当前系统支持的版本（v{EXPORT_VERSION}），请先升级系统后再导入。"
        )
    if version not in SUPPORTED_EXPORT_VERSIONS:
        raise RequestValidationError(
            f"导入包格式版本（v{version}）不受支持，当前仅支持 v{EXPORT_VERSION}，请重新导出。"
        )

    schema_version = body.get("product_schema_version")
    if not _is_exact_int(schema_version):
        raise RequestValidationError("导入包缺少有效的商品数据结构版本（product_schema_version）。")
    if schema_version > PRODUCT_SCHEMA_VERSION:
        raise RequestValidationError(
            f"商品数据结构版本（v{schema_version}）高于当前系统支持的版本（v{PRODUCT_SCHEMA_VERSION}），请先升级系统后再导入。"
        )
    if schema_version != PRODUCT_SCHEMA_VERSION:
        raise RequestValidationError(
            f"商品数据结构版本（v{schema_version}）与当前系统版本（v{PRODUCT_SCHEMA_VERSION}）不兼容，请重新导出。"
        )

    raw_products = body.get("products")
    if not isinstance(raw_products, list) or not raw_products:
        raise RequestValidationError("导入包中缺少有效的商品列表（products）。")
    if len(raw_products) > MAX_IMPORT_PRODUCTS:
        raise RequestValidationError(f"单次最多导入 {MAX_IMPORT_PRODUCTS} 个商品。")

    raw_assets = body.get("assets")
    if raw_assets is not None and not isinstance(raw_assets, dict):
        raise RequestValidationError("导入包中的图片资产索引（assets）格式无效。")
    return raw_products, (raw_assets if isinstance(raw_assets, dict) else {})


def _validate_asset_reference(
    asset_key: str,
    *,
    asset_manifest: dict[str, Any],
    zf: zipfile.ZipFile,
    zip_entries: dict[str, zipfile.ZipInfo],
    decoded_assets: dict[str, tuple[bytes, str, str]],
    total_asset_bytes: list[int],
) -> None:
    if asset_key in decoded_assets:
        return
    if not _ASSET_KEY_PATTERN.match(asset_key):
        raise RequestValidationError(f"引用的内嵌图片资产名称无效：{asset_key}")
    member_path = f"assets/{asset_key}"
    info = zip_entries.get(member_path)
    if info is None:
        raise RequestValidationError(f"引用的内嵌图片资产缺失：{asset_key}")
    raw = _read_zip_member_bounded(
        zf,
        info,
        max_bytes=MAX_SINGLE_ASSET_BYTES,
        label=f"图片资产 {asset_key}",
    )
    suffix = Path(asset_key).suffix.lower() or ".png"
    _validate_image_bytes(raw, suffix, asset_key)
    if total_asset_bytes[0] + len(raw) > MAX_TOTAL_IMPORT_ASSET_BYTES:
        raise RequestValidationError(
            f"导入包中的图片总大小超出限制（最大 {MAX_TOTAL_IMPORT_ASSET_BYTES // (1024 * 1024)} MB）。"
        )
    total_asset_bytes[0] += len(raw)
    meta = asset_manifest.get(asset_key) if isinstance(asset_manifest.get(asset_key), dict) else {}
    original_name = str(meta.get("filename") or asset_key).strip() or asset_key
    decoded_assets[asset_key] = (raw, suffix, original_name)


def _prevalidate_import_product(
    raw_product: Any,
    *,
    asset_manifest: dict[str, Any],
    zf: zipfile.ZipFile,
    zip_entries: dict[str, zipfile.ZipInfo],
    decoded_assets: dict[str, tuple[bytes, str, str]],
    total_asset_bytes: list[int],
) -> None:
    if not isinstance(raw_product, dict):
        raise RequestValidationError("商品项格式无效，必须是对象。")
    try:
        reject_retired_product_category_fields(raw_product)
    except RetiredCategorySchemaFieldError as exc:
        raise RequestValidationError(str(exc)) from None

    item_schema_version = raw_product.get("schema_version")
    if not _is_exact_int(item_schema_version):
        raise RequestValidationError("缺少有效的商品数据结构版本（schema_version）。")
    if item_schema_version > PRODUCT_SCHEMA_VERSION:
        raise RequestValidationError(
            f"商品数据结构版本（v{item_schema_version}）高于当前系统支持的版本（v{PRODUCT_SCHEMA_VERSION}），请先升级系统后再导入。"
        )
    if item_schema_version != PRODUCT_SCHEMA_VERSION:
        raise RequestValidationError(
            f"商品数据结构版本（v{item_schema_version}）与当前系统版本（v{PRODUCT_SCHEMA_VERSION}）不兼容。"
        )

    source = raw_product.get("source") if isinstance(raw_product.get("source"), dict) else {}
    has_identity = bool(
        str(raw_product.get("name") or "").strip()
        or str(source.get("title") or "").strip()
        or str(source.get("source_url") or "").strip()
        or (isinstance(raw_product.get("sku_items"), list) and raw_product.get("sku_items"))
    )
    if not has_identity:
        raise RequestValidationError("商品缺少标题、来源链接或 SKU 信息。")

    # 校验所有内嵌图片引用都存在且为合法图片二进制。
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    for raw_img in pool:
        if not isinstance(raw_img, dict):
            continue
        asset_key = str(raw_img.get("export_asset_key") or "").strip()
        if asset_key:
            _validate_asset_reference(
                asset_key,
                asset_manifest=asset_manifest,
                zf=zf,
                zip_entries=zip_entries,
                decoded_assets=decoded_assets,
                total_asset_bytes=total_asset_bytes,
            )

    raw_images = source.get("images") if isinstance(source.get("images"), list) else []
    for ref in raw_images:
        text = str(ref or "").strip()
        if text.startswith("asset://"):
            _validate_asset_reference(
                text[len("asset://"):].strip(),
                asset_manifest=asset_manifest,
                zf=zf,
                zip_entries=zip_entries,
                decoded_assets=decoded_assets,
                total_asset_bytes=total_asset_bytes,
            )

    sku_items = raw_product.get("sku_items") if isinstance(raw_product.get("sku_items"), list) else []
    for sku in sku_items:
        if not isinstance(sku, dict):
            continue
        for field in ("image", "image_url", "image_ref"):
            val = str(sku.get(field) or "").strip()
            if val.startswith("asset://"):
                _validate_asset_reference(
                    val[len("asset://"):].strip(),
                    asset_manifest=asset_manifest,
                    zf=zf,
                    zip_entries=zip_entries,
                    decoded_assets=decoded_assets,
                    total_asset_bytes=total_asset_bytes,
                )

    # 试运行根字段与模型归一化，确保已退役 SKU / 根字段在落盘前就被拦截。
    dry_copy = deepcopy(raw_product)
    for key in _STRIPPED_PRODUCT_KEYS:
        dry_copy.pop(key, None)
    validate_product_root_fields(dry_copy)
    normalize_product_fields(dry_copy)


def _write_imported_asset(
    asset_key: str,
    decoded_assets: dict[str, tuple[bytes, str, str]],
    *,
    app_dir: Path,
    product_id: str,
    restored_cache: dict[str, tuple[str, str, int, int]],
    reuse_cached: bool = True,
) -> tuple[str, str, int, int] | None:
    if reuse_cached and asset_key in restored_cache:
        return restored_cache[asset_key]
    entry = decoded_assets.get(asset_key)
    if entry is None:
        return None
    raw, suffix, original_name = entry

    target_dir = owned_path(
        image_service.images_root(app_dir) / image_service.safe_segment(product_id, "imported"),
        app_dir=app_dir,
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = owned_path(target_dir / image_service.safe_filename(original_name, suffix), app_dir=app_dir)
    while dest.exists():
        dest = owned_path(target_dir / image_service.safe_filename(original_name, suffix), app_dir=app_dir)

    pending_path = ""
    try:
        with NamedTemporaryFile(dir=target_dir, delete=False) as pending:
            pending.write(raw)
            pending_path = pending.name
        os.replace(pending_path, dest)
    except Exception:
        if pending_path:
            try:
                os.unlink(pending_path)
            except OSError:
                pass
        raise

    width, height = image_service.image_dimensions(dest)
    rel_path = image_service.relative_to_app(dest, app_dir)
    preview = image_service.file_url(dest)
    result = (rel_path, preview, width, height)
    restored_cache.setdefault(asset_key, result)
    return result


def _prepare_product_for_import(
    raw_product: dict[str, Any],
    *,
    products_store: ProductStore,
    app_dir: Path,
    decoded_assets: dict[str, tuple[bytes, str, str]],
) -> dict[str, Any]:
    item = deepcopy(raw_product)
    for key in _STRIPPED_PRODUCT_KEYS:
        item.pop(key, None)

    incoming_id = str(item.get("product_id") or "").strip()
    if not incoming_id or products_store.find_indexed_product(incoming_id):
        target_id = f"prod_{uuid4().hex[:12]}"
    else:
        target_id = incoming_id
    item["product_id"] = target_id
    item.pop("updated_at", None)

    source = item.get("source") if isinstance(item.get("source"), dict) else {}
    if not str(source.get("collect_status") or "").strip():
        source["collect_status"] = "success" if (source.get("title") or item.get("name")) else "pending"

    restored_cache: dict[str, tuple[str, str, int, int]] = {}
    restored_pool_assets: dict[tuple[str, str], tuple[str, str, int, int]] = {}
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    restored_pool: list[dict[str, Any]] = []
    for raw_img in pool:
        if not isinstance(raw_img, dict):
            continue
        img = deepcopy(raw_img)
        for key in _STRIPPED_IMAGE_KEYS:
            img.pop(key, None)
        asset_key = str(img.pop("export_asset_key", "") or "").strip()
        if asset_key and asset_key in decoded_assets:
            pool_asset_id = str(img.get("id") or img.get("asset_id") or "").strip()
            pool_cache_key = (pool_asset_id, asset_key) if pool_asset_id else None
            # 不同图片池资产即使二进制内容相同（共享 export_asset_key），
            # 也必须落盘到独立路径，避免 normalize_image_pool 按 path 去重时裁掉 SKU 图或删图误伤。
            if pool_cache_key and pool_cache_key in restored_pool_assets:
                restored = restored_pool_assets[pool_cache_key]
            else:
                restored = _write_imported_asset(
                    asset_key,
                    decoded_assets,
                    app_dir=app_dir,
                    product_id=target_id,
                    restored_cache=restored_cache,
                    reuse_cached=False,
                )
                if restored and pool_cache_key:
                    restored_pool_assets[pool_cache_key] = restored
            if restored:
                rel_path, preview, width, height = restored
                img["path"] = rel_path
                img["local_path"] = rel_path
                img["preview_url"] = preview
                if width and height:
                    img["width"] = width
                    img["height"] = height
                    img["width_px"] = width
                    img["height_px"] = height
                if not _is_remote_url(str(img.get("url") or "")):
                    img["url"] = preview
                restored_pool.append(img)
                continue

        # 未携带内嵌资产时，仅允许保留安全的远端 HTTP(S) 链接，丢弃任何本机路径。
        img["path"] = ""
        img["local_path"] = ""
        remote = str(img.get("url") or "").strip()
        if not _is_remote_url(remote):
            remote = str(img.get("preview_url") or "").strip()
        if _is_remote_url(remote):
            img["url"] = remote
            img["preview_url"] = remote
            restored_pool.append(img)

    source["image_pool"] = restored_pool

    raw_images = source.get("images") if isinstance(source.get("images"), list) else []
    restored_images: list[str] = []
    for ref in raw_images:
        text = str(ref or "").strip()
        if text.startswith("asset://"):
            asset_key = text[len("asset://"):].strip()
            restored = _write_imported_asset(
                asset_key,
                decoded_assets,
                app_dir=app_dir,
                product_id=target_id,
                restored_cache=restored_cache,
            )
            if restored:
                restored_images.append(restored[0])
        elif _is_remote_url(text):
            restored_images.append(text)
    source["images"] = restored_images
    item["source"] = source

    sku_items = item.get("sku_items") if isinstance(item.get("sku_items"), list) else []
    for sku in sku_items:
        if not isinstance(sku, dict):
            continue
        for field in ("image", "image_url", "image_ref"):
            val = str(sku.get(field) or "").strip()
            if not val:
                continue
            if val.startswith("asset://"):
                asset_key = val[len("asset://"):].strip()
                restored = _write_imported_asset(
                    asset_key,
                    decoded_assets,
                    app_dir=app_dir,
                    product_id=target_id,
                    restored_cache=restored_cache,
                )
                sku[field] = restored[1] if restored else ""
            elif not _is_remote_url(val):
                sku[field] = ""

    return item


def _product_display_title(product: dict[str, Any]) -> str:
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    return str(source.get("title") or product.get("name") or "").strip()


def _sanitize_filename_title(title: str, max_len: int = 80) -> str:
    cleaned = _INVALID_FILENAME_CHARS.sub(" ", str(title or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")
    return cleaned


def _build_export_filename(exported_products: list[dict[str, Any]], stamp: str) -> str:
    first = exported_products[0] if exported_products else {}
    title = _sanitize_filename_title(_product_display_title(first))
    if not title:
        fallback_id = _sanitize_filename_title(str(first.get("product_id") or ""))
        title = fallback_id if len(exported_products) == 1 and fallback_id else f"library-products-{stamp}"
    if len(exported_products) == 1:
        return f"{title}.zip"
    return f"{title}等{len(exported_products)}个商品.zip"


def _build_products_export_plan(
    products_store: ProductStore,
    app_dir: Path,
    product_ids: list[Any],
) -> tuple[dict[str, Any], dict[str, Path], str, int, list[str]]:
    ids = list(dict.fromkeys(str(pid or "").strip() for pid in (product_ids or []) if str(pid or "").strip()))
    if not ids:
        raise RequestValidationError("请先勾选要导出的商品。")

    asset_manifest: dict[str, dict[str, str]] = {}
    asset_paths: dict[str, Path] = {}
    path_to_key: dict[str, str] = {}
    total_bytes = [0]
    exported_products: list[dict[str, Any]] = []
    missing_ids: list[str] = []

    for pid in ids:
        record = products_store.find_indexed_product(pid)
        if not record:
            missing_ids.append(pid)
            continue
        exported_products.append(
            _prepare_product_for_export(
                record,
                app_dir=app_dir,
                asset_manifest=asset_manifest,
                asset_paths=asset_paths,
                path_to_key=path_to_key,
                total_bytes=total_bytes,
            )
        )

    if not exported_products:
        raise RequestValidationError("未找到可导出的商品，请刷新采集箱后重试。", status_code=404)

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    filename = _build_export_filename(exported_products, stamp)
    manifest = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "product_schema_version": PRODUCT_SCHEMA_VERSION,
        "app_version": _current_app_version(),
        "exported_at": now.isoformat(timespec="seconds"),
        "products": exported_products,
        "assets": asset_manifest,
    }
    return manifest, asset_paths, filename, len(exported_products), missing_ids


def _write_products_zip(target: Any, manifest: dict[str, Any], asset_paths: dict[str, Path]) -> None:
    with zipfile.ZipFile(target, mode="w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        for key, file_path in asset_paths.items():
            # 直接从磁盘按块拷贝写入 ZIP，避免大文件占满 Python 内存。
            zf.write(file_path, arcname=f"assets/{key}", compress_type=zipfile.ZIP_STORED)


def export_products_archive(
    products_store: ProductStore,
    app_dir: Path,
    product_ids: list[Any],
) -> tuple[bytes, str, int, list[str]]:
    """导出勾选采集箱商品及其本地图片资产为 ZIP 字节流。"""
    manifest, asset_paths, filename, count, missing_ids = _build_products_export_plan(
        products_store,
        app_dir,
        product_ids,
    )
    buffer = io.BytesIO()
    _write_products_zip(buffer, manifest, asset_paths)
    return buffer.getvalue(), filename, count, missing_ids


def export_products_to_file(
    products_store: ProductStore,
    app_dir: Path,
    product_ids: list[Any],
) -> dict[str, Any]:
    """流式打包落盘并签发短期下载票据，供浏览器原生流式下载。"""
    manifest, asset_paths, filename, count, missing_ids = _build_products_export_plan(
        products_store,
        app_dir,
        product_ids,
    )
    token, target_path = export_archive_store.allocate_export_target(app_dir)
    try:
        _write_products_zip(target_path, manifest, asset_paths)
        entry = export_archive_store.finalize_export_archive(
            app_dir,
            token,
            target_path,
            filename=filename,
            content_type="application/zip",
        )
    except Exception:
        try:
            target_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return {
        "ok": True,
        "count": count,
        "missingIds": missing_ids,
        "filename": entry.filename,
        "sizeBytes": entry.size_bytes,
        "downloadUrl": entry.download_url,
        "message": f"已打包 {count} 个商品，开始下载。",
    }


def import_products_archive(
    products_store: ProductStore,
    app_dir: Path,
    raw_zip: bytes,
) -> dict[str, Any]:
    """校验并导入采集箱商品 ZIP 归档。"""
    if not raw_zip:
        raise RequestValidationError("上传的导入文件为空，请选择采集箱导出的 ZIP 文件。")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip), mode="r")
    except zipfile.BadZipFile:
        raise RequestValidationError("不支持的导入文件格式，请选择从采集箱导出的商品 ZIP 文件。") from None

    with zf:
        zip_entries = _validate_zip_entry_paths(zf)
        manifest_info = zip_entries.get("manifest.json")
        if manifest_info is None:
            raise RequestValidationError("ZIP 包缺少 manifest.json，请选择从采集箱导出的商品 ZIP 文件。")
        manifest_bytes = _read_zip_member_bounded(
            zf,
            manifest_info,
            max_bytes=MAX_MANIFEST_BYTES,
            label="manifest.json",
        )
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RequestValidationError("导入包中的 manifest.json 不是合法的 UTF-8 JSON。") from None

        raw_products, asset_manifest = _validate_import_envelope(manifest)

        # 第一阶段：全量预校验版本、结构与内嵌图片二进制完整性，任何异常均不写入部分数据。
        decoded_assets: dict[str, tuple[bytes, str, str]] = {}
        total_asset_bytes = [0]
        for index, raw_product in enumerate(raw_products, start=1):
            try:
                _prevalidate_import_product(
                    raw_product,
                    asset_manifest=asset_manifest,
                    zf=zf,
                    zip_entries=zip_entries,
                    decoded_assets=decoded_assets,
                    total_asset_bytes=total_asset_bytes,
                )
            except RequestValidationError as exc:
                raise RequestValidationError(f"第 {index} 个商品校验失败：{exc}") from None
            except ValueError as exc:
                raise RequestValidationError(f"第 {index} 个商品资料无效：{exc}") from None

        videos = check_archive_videos(raw_products, zf, total_asset_bytes, MAX_TOTAL_IMPORT_ASSET_BYTES)

    # 第二阶段：全部校验通过后再统一写盘与入库。
    restore_archive_videos(app_dir, videos)
    imported_ids: list[str] = []
    for index, raw_product in enumerate(raw_products, start=1):
        try:
            prepared = _prepare_product_for_import(
                raw_product,
                products_store=products_store,
                app_dir=app_dir,
                decoded_assets=decoded_assets,
            )
            saved = products_store.save_product(prepared, preserve_platform_facts=False)
            product_id = str(saved.get("product_id") or prepared["product_id"])
            saved_source = saved.get("source") if isinstance(saved.get("source"), dict) else {}
            for item in raw_product.get("source", {}).get("video_pool", []):
                products_store.update_video_pool(
                    product_id,
                    asset=restored_video_asset(videos[item["id"]][0], item, saved_source),
                )
            imported_ids.append(product_id)
        except RequestValidationError as exc:
            raise RequestValidationError(f"第 {index} 个商品导入失败：{exc}") from None
        except ValueError as exc:
            raise RequestValidationError(f"第 {index} 个商品资料无效：{exc}") from None

    return {
        "ok": True,
        "imported": len(imported_ids),
        "importedIds": imported_ids,
        "productsIndex": products_store.load_product_list_rows(),
        "message": f"已成功导入 {len(imported_ids)} 个商品到采集箱。",
    }


__all__ = [
    "EXPORT_FORMAT",
    "EXPORT_VERSION",
    "SUPPORTED_EXPORT_VERSIONS",
    "ZIP_CONTENT_TYPES",
    "export_products_archive",
    "export_products_to_file",
    "import_products_archive",
]
