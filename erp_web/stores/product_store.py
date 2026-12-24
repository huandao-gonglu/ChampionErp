# -*- coding: utf-8 -*-
from __future__ import annotations

"""Product/draft store: CRUD, index views and workflow status.

``ProductStore`` owns every product/draft read-write path on top of
``ErpDatabase`` plus the workflow-status derivation used by the index views.
Pure normalization helpers stay module-level so they can be used without a
database handle. This module never imports ``erp_web.context`` — the store is
constructed by ``AppContext`` and handed its database.
"""

import hashlib
import json
import re
import shutil
import uuid
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, unquote, urlparse

from pydantic import ValidationError

from erp_shared.collection import collection_link_key, extract_1688_offer_id
from erp_web.db import ErpDatabase, new_draft_id, new_product_id, product_identity
from erp_web.schemas.product import ConfirmedEdgeEstimate, ProductDimensionSource
from erp_web.schemas.sku_ocr import SkuOcrRow
from erp_web.schemas.product_facts import (
    BundleSkuSaveItem,
    DraftBundleSkuBatchSaveRequest,
    DraftBundleSkuDeleteRequest,
    DraftBundleSkuSaveRequest,
    ProductSkuFactsUpdateRequest,
)
from erp_web.stores.product_mutation import product_mutation, product_resource_locks
from erp_web.marketplace_registry import marketplace_site, platform_title_limit
from erp_web.product_model.video_preparation import image_candidates, selection_snapshot, video_platform_block
from erp_web.product_model import (
    PLATFORMS,
    apply_copy_payload_to_draft,
    apply_created_image_refs_to_draft,
    build_copy_basis,
    build_forbidden_categories_map,
    build_sku_copy_facts,
    compute_draft_progress,
    default_product_model,
    draft_progress_facts_from_raw,
    evaluate_copy_coverage,
    mercadolibre_sales_condition_basis,
    normalize_copy_basis,
    normalize_draft_target_site,
    normalize_draft_image_refs,
    normalize_mercadolibre_sites_to_sell,
    normalize_mercadolibre_publication,
    normalize_platform_draft,
    normalize_product_model,
    validate_product_root_fields,
)
from erp_web.product_model.bundle_model import (
    bundle_components_equal,
    bundle_total_units,
    clear_bundle_edge_dimensions,
    is_bundle_sku,
    normalize_bundle_components,
)
from erp_web.product_model.common import normalize_list
from erp_web.product_model.dimension_checks import (
    ImageReadings, dimension_source_updates, gross_weight_error, package_warnings, product_spec_assets,
)
from erp_web.product_model.package_facts import EDGE_FIELDS, image_package_estimates
from erp_web.product_model.sku_image_model import replace_draft_sku_images
from erp_web.product_model.sku_model import positive_measurement, sku_fingerprint
from erp_web.product_model.source_facts import validate_draft_facts
from erp_web.runtime_units.image_pool_core import (
    _display_image_ref,
    _display_image_variants,
    _source_pool_items,
    current_image_pool,
    enrich_product_image_dimensions,
)
from erp_web.services import image_media_service, image_service
from erp_web.services.image_hosting_config import target_fingerprint as s3_target_fingerprint
from erp_web.schemas.product import PRODUCT_SCHEMA_VERSION


def normalize_space(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def mask_secret(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return f"{text[:2]}****"
    return f"{text[:4]}****{text[-4:]}"


_IMAGE_PLATFORM_FACT_FIELDS = (
    "platform_picture_id",
    "mercadolibre_picture_id",
    "upload_status",
    "upload_error",
    "uploaded_at",
    "platform_uploads",
)

_DUPLICATED_PRODUCT_STRIPPED_KEYS = (
    "drafts",
    "publish_preview",
    "workflow_statuses",
    "copy_results",
    "product_file_path",
    "created_at",
    "updated_at",
    "upc",
)


def _is_remote_http_url(value: str) -> bool:
    parsed = urlparse(str(value or "").strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _resolve_local_product_image(raw: str, app_dir: Path) -> Path | None:
    text = str(raw or "").strip()
    if not text or _is_remote_http_url(text) or text.startswith("data:"):
        return None
    if text.startswith("/file?"):
        query = parse_qs(urlparse(text).query)
        extracted = (query.get("path") or [""])[0]
        text = unquote(extracted).strip()
        if not text:
            return None
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = app_dir / candidate
    try:
        resolved = candidate.resolve()
        data_root = (app_dir / "data").resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(data_root) or not resolved.is_file():
        return None
    return resolved


def _clone_local_image_file(
    src: Path,
    *,
    app_dir: Path,
    product_id: str,
    cache: dict[tuple[str, str], tuple[str, str]],
    asset_id: str = "",
) -> tuple[str, str] | None:
    cache_key = (asset_id, str(src))
    if cache_key in cache:
        return cache[cache_key]
    suffix = src.suffix.lower() or ".png"
    if suffix == ".jpe":
        suffix = ".jpg"
    if suffix not in image_service.IMAGE_SUFFIXES:
        suffix = ".png"
    target_dir = image_service.images_root(app_dir) / image_service.safe_segment(product_id, "copy")
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / image_service.safe_filename(src.name, suffix)
    while dest.exists():
        dest = target_dir / image_service.safe_filename(src.name, suffix)
    try:
        shutil.copy2(src, dest)
    except OSError:
        return None
    rel_path = image_service.relative_to_app(dest, app_dir)
    preview = image_service.file_url(dest)
    result = (rel_path, preview)
    cache[cache_key] = result
    return result


def _preserve_image_platform_facts(
    incoming: dict[str, Any],
    existing: dict[str, Any],
) -> dict[str, Any]:
    """客户端编辑商品时保留服务端上传得到的平台图片身份。"""

    result = deepcopy(incoming)
    source = result.get("source") if isinstance(result.get("source"), dict) else {}
    pool = (
        source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    )
    old_source = (
        existing.get("source") if isinstance(existing.get("source"), dict) else {}
    )
    old_pool = (
        old_source.get("image_pool")
        if isinstance(old_source.get("image_pool"), list)
        else []
    )
    old_by_id = {
        str(item.get("id") or item.get("asset_id") or "").strip(): item
        for item in old_pool
        if isinstance(item, dict)
        and str(item.get("id") or item.get("asset_id") or "").strip()
    }
    next_pool: list[Any] = []
    for raw in pool:
        if not isinstance(raw, dict):
            next_pool.append(raw)
            continue
        item = dict(raw)
        identity = str(item.get("id") or item.get("asset_id") or "").strip()
        previous = old_by_id.get(identity, {})
        for field in _IMAGE_PLATFORM_FACT_FIELDS:
            if previous.get(field) not in (None, "", [], {}):
                item[field] = deepcopy(previous[field])
        next_pool.append(item)
    source["image_pool"] = next_pool
    result["source"] = source
    return result


def product_id_from_body(body: dict[str, Any]) -> str:
    return str(body.get("product_id") or "").strip()


RETIRED_CATEGORY_SCHEMA_FIELD = "RETIRED_CATEGORY_SCHEMA_FIELD"

_RETIRED_PRODUCT_CATEGORY_KEYS = (
    "local_platform_categories",
    "localPlatformCategories",
)
_RETIRED_DRAFT_SCHEMA_KEYS = ("category_attribute_schema", "categoryAttributeSchema")


class RetiredCategorySchemaFieldError(ValueError):
    """保存入口收到已退役的平台规则副本字段；调用方须重新读取当前契约。"""

    def __init__(self, fields: list[str]) -> None:
        self.code = RETIRED_CATEGORY_SCHEMA_FIELD
        self.fields = list(fields)
        super().__init__(
            "请求包含已退役的类目规则字段："
            + "、".join(self.fields)
            + "；平台类目规则改由 CategoryCatalog 实时读取，请移除这些字段。"
        )


def reject_retired_product_category_fields(data: dict[str, Any]) -> None:
    found = [key for key in _RETIRED_PRODUCT_CATEGORY_KEYS if key in data]
    if found:
        raise RetiredCategorySchemaFieldError(found)


def reject_retired_draft_schema_fields(draft_payload: dict[str, Any]) -> None:
    found: list[str] = []
    for key in _RETIRED_DRAFT_SCHEMA_KEYS:
        if key in draft_payload:
            found.append(key)
    raw_targets = (
        draft_payload.get("target_sites")
        if isinstance(draft_payload.get("target_sites"), list)
        else draft_payload.get("targetSites")
        if isinstance(draft_payload.get("targetSites"), list)
        else []
    )
    for site in raw_targets:
        if not isinstance(site, dict):
            continue
        for key in _RETIRED_DRAFT_SCHEMA_KEYS:
            if key in site:
                found.append(f"target_sites[].{key}")
    if found:
        raise RetiredCategorySchemaFieldError(sorted(set(found)))


def normalize_product_fields(product: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_product_model(product)
    for key in [
        "materials",
        "colors",
        "package_includes",
        "avoid_claims",
    ]:
        normalized[key] = normalize_list(normalized.get(key))
    normalized.setdefault("sku", "")
    normalized.setdefault("model", "")
    normalized.setdefault("attributes", {})
    normalized.setdefault("marketplace_terms", {})
    normalized.setdefault("listing_overrides", {})
    normalized.setdefault("copy_results", {})
    normalized.setdefault("sku_items", [])
    normalized.setdefault("pricing_defaults", {})
    normalized.setdefault("publish_preview", {})
    if not isinstance(normalized.get("listing_overrides"), dict):
        normalized["listing_overrides"] = {}
    if not isinstance(normalized.get("copy_results"), dict):
        normalized["copy_results"] = {}
    if not isinstance(normalized.get("pricing_defaults"), dict):
        normalized["pricing_defaults"] = {}
    if not isinstance(normalized.get("publish_preview"), dict):
        normalized["publish_preview"] = {}
    return normalized


def normalize_persisted_product_fields(
    product: dict[str, Any],
) -> dict[str, Any]:
    validate_product_root_fields(
        product,
        require_schema_version=True,
    )
    raw_version = product.get("schema_version")
    try:
        schema_version = int(raw_version)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "持久化产品缺少有效 schema_version；请清空开发数据并按当前 schema 重建"
        ) from exc
    if schema_version not in (4, PRODUCT_SCHEMA_VERSION):
        raise ValueError(
            "持久化产品 schema_version "
            f"{schema_version} 不是当前版本 {PRODUCT_SCHEMA_VERSION}；"
            "请清空开发数据并按当前 schema 重建"
        )
    return normalize_product_fields(product)


# -- workflow-status helpers (pure) -----------------------------------------


def _draft_copy_ready(draft: dict[str, Any]) -> bool:
    return bool(
        draft.get("copy_generated_at")
        or draft.get("ai_copy_ready")
        or str(draft.get("copy_source") or "").lower()
        in {"ai", "deepseek", "openai", "fallback_ai"}
    ) and bool(
        str(draft.get("title") or "").strip()
        and str(draft.get("description") or "").strip()
    )


def _draft_images_ready(draft: dict[str, Any]) -> bool:
    return bool(normalize_draft_image_refs(draft.get("images")))


def _draft_pricing_ready(draft: dict[str, Any]) -> bool:
    rows = [row for row in draft.get("sku_items", []) if row.get("selected")]
    keys = {f"{target.get('platform')}:{target.get('site')}".lower() for target in draft.get("target_sites", [])}
    return bool(rows and keys) and all(
        row.get("pricing", {}).get("applied") is True
        and keys <= row.get("pricing", {}).get("targets", {}).keys()
        for row in rows
    )


def _draft_publish_fields_ready(draft: dict[str, Any]) -> bool:
    rows = [row for row in draft.get("sku_items", []) if row.get("selected")]
    return bool(draft.get("category_id") and rows) and all(
        row.get("pricing", {}).get("applied") is True
        and str(row.get("stock", "")).strip()
        for row in rows
    )


def _draft_precheck_ready(
    product: dict[str, Any], platform: str, draft: dict[str, Any]
) -> bool:
    preview_map = (
        product.get("publish_preview")
        if isinstance(product.get("publish_preview"), dict)
        else {}
    )
    preview = (
        preview_map.get(platform) if isinstance(preview_map.get(platform), dict) else {}
    )
    publish_status = str(draft.get("publish_status") or "").strip().lower()
    return bool(
        preview.get("ok") is True
        or publish_status in {"ready", "published", "real_publish_success", "success"}
    )


def _normalize_delete_ids(value: Any) -> list[str]:
    raw_ids = value if isinstance(value, list) else [value]
    ids: list[str] = []
    seen: set[str] = set()
    for raw_id in raw_ids:
        normalized_id = str(raw_id or "").strip()
        if normalized_id and normalized_id not in seen:
            ids.append(normalized_id)
            seen.add(normalized_id)
    return ids


def _normalized_target_payload(
    target: dict[str, Any],
    platform: str,
    selected_site: dict[str, Any],
) -> dict[str, Any]:
    # 发布币种唯一事实源是店铺授权配置；站点注册表不再为草稿目标提供币种。
    return normalize_draft_target_site(
        target,
        platform,
        {
            "platform": platform,
            "site": selected_site["code"],
            "language": selected_site["language"],
        },
    )


def _draft_target_identity(
    target: dict[str, Any],
    *,
    fallback_platform: str = "",
    fallback_site: str = "",
) -> tuple[str, str]:
    return (
        str(target.get("platform") or fallback_platform).strip().lower(),
        str(target.get("site") or target.get("site_id") or fallback_site)
        .strip()
        .upper(),
    )


def _changed_mercadolibre_cbt_targets(
    existing: dict[str, Any],
    incoming_targets: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Return CBT targets whose canonical sales operations changed."""

    existing_platform = str(existing.get("platform") or "").strip().lower()
    existing_site = str(existing.get("site") or "").strip()
    raw_existing_targets = (
        existing.get("target_sites")
        if isinstance(existing.get("target_sites"), list)
        else []
    )
    existing_targets = {
        _draft_target_identity(
            target,
            fallback_platform=existing_platform,
            fallback_site=existing_site,
        ): target
        for target in raw_existing_targets
        if isinstance(target, dict)
    }
    changed: dict[int, dict[str, Any]] = {}
    for index, target in enumerate(incoming_targets):
        identity = _draft_target_identity(target)
        if identity != ("mercadolibre", "CBT"):
            continue
        previous = existing_targets.get(identity)
        if not isinstance(previous, dict):
            continue
        previous_conditions = mercadolibre_sales_condition_basis(
            previous.get("sites_to_sell")
        )
        incoming_conditions = mercadolibre_sales_condition_basis(
            target.get("sites_to_sell")
        )
        if previous_conditions != incoming_conditions:
            changed[index] = previous
    return changed


_DRAFT_PUBLISH_CONTENT_FIELDS = (
    # 类目身份与属性由 target_sites[] 独立拥有，根字段只是当前编辑投影；
    # 不能用它们把一个市场的变化扩散成全部目标失效。
    "global_title",
    "title",
    "description",
    "brand",
    "model",
    "pricing",
    "sku_items",
    "search_terms",
    "language",
    "images",
    "video_asset_ids",
    "shipping",
)
_TARGET_PUBLISH_CONTENT_FIELDS = (
    "platform",
    "site",
    "language",
    "listing_currency",
    "currency_fingerprint",
    "category_id",
    "description_category_id",
    "category_path",
    "attributes",
    "sites_to_sell",
)
_DRAFT_SERVER_OWNED_PUBLISH_FIELDS = (
    "status",
    "publish_status",
    "category_precheck",
    "category_block",
    "last_precheck",
    "last_precheck_target",
    "last_publish_task",
)
_TARGET_SERVER_OWNED_PUBLISH_FIELDS = _DRAFT_SERVER_OWNED_PUBLISH_FIELDS
_SERVER_OWNED_PUBLISH_FIELD_DEFAULTS: dict[str, Any] = {
    "status": "",
    "publish_status": "",
    "category_precheck": {},
    "category_block": {},
    "last_precheck": {},
    "last_precheck_target": {},
    "last_publish_task": {},
}


def _review_attribute_id(item: Any) -> str:
    if isinstance(item, dict):
        if str(item.get("code") or "").strip().upper() != "NEED_REVIEW_ATTRIBUTES":
            return ""
        field = str(item.get("field") or "").strip()
    else:
        field = str(item or "").strip()
    if not field or field == "attributes":
        return ""
    value = field.split(".", 1)[-1] if field.startswith("attributes.") else field
    value = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value):
        return ""
    return value.upper()


def _changed_attribute_ids(
    existing_attributes: Any,
    incoming_attributes: Any,
) -> set[str]:
    existing = existing_attributes if isinstance(existing_attributes, dict) else {}
    incoming = incoming_attributes if isinstance(incoming_attributes, dict) else {}
    return {
        str(key).strip().upper()
        for key in set(existing).union(incoming)
        if str(key).strip() and existing.get(key) != incoming.get(key)
    }


def _pending_attribute_review_errors(value: Any) -> list[Any]:
    """保留 AI 待复核标记，丢弃内容变化后已经失效的旧预检结果。"""

    items = value if isinstance(value, list) else []
    reviews: list[Any] = []
    for item in items:
        if _review_attribute_id(item):
            reviews.append(deepcopy(item))
    return reviews


def _trusted_pending_attribute_review_errors(
    existing_value: Any,
    incoming_value: Any,
    changed_attribute_ids: set[str],
    *,
    incoming_provided: bool,
) -> list[Any]:
    """只允许客户端在实际编辑对应属性时确认掉既有 AI 待复核项。

    客户端不能新增 review，也不能改写服务端生成的错误详情；未涉及对应
    属性的内容编辑同样不能借机删除 review。
    """

    existing_reviews = _pending_attribute_review_errors(existing_value)
    if not incoming_provided:
        return existing_reviews
    incoming_items = incoming_value if isinstance(incoming_value, list) else []
    incoming_ids = {
        review_id
        for item in incoming_items
        if (review_id := _review_attribute_id(item))
    }
    trusted: list[Any] = []
    for item in existing_reviews:
        review_id = _review_attribute_id(item)
        if review_id in incoming_ids or review_id not in changed_attribute_ids:
            trusted.append(deepcopy(item))
    return trusted


def _preserve_server_owned_publish_fields(
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> dict[str, Any]:
    """普通草稿保存不能直接写入服务端发布、预检与远端身份状态。"""

    result = deepcopy(incoming)
    for field in _DRAFT_SERVER_OWNED_PUBLISH_FIELDS:
        result[field] = deepcopy(
            existing.get(
                field,
                _SERVER_OWNED_PUBLISH_FIELD_DEFAULTS[field],
            )
        )
    result["validation_errors"] = deepcopy(
        existing.get("validation_errors")
        if isinstance(existing.get("validation_errors"), list)
        else []
    )

    existing_platform = str(existing.get("platform") or "").strip().lower()
    existing_site = str(existing.get("site") or "").strip()
    existing_targets = {
        _draft_target_identity(
            target,
            fallback_platform=existing_platform,
            fallback_site=existing_site,
        ): target
        for target in (
            existing.get("target_sites")
            if isinstance(existing.get("target_sites"), list)
            else []
        )
        if isinstance(target, dict)
    }
    protected_targets: list[dict[str, Any]] = []
    for raw_target in (
        result.get("target_sites")
        if isinstance(result.get("target_sites"), list)
        else []
    ):
        if not isinstance(raw_target, dict):
            continue
        target = dict(raw_target)
        previous = existing_targets.get(_draft_target_identity(target), {})
        for field in _TARGET_SERVER_OWNED_PUBLISH_FIELDS:
            target[field] = deepcopy(
                previous.get(
                    field,
                    _SERVER_OWNED_PUBLISH_FIELD_DEFAULTS[field],
                )
            )
        target["validation_errors"] = deepcopy(
            previous.get("validation_errors")
            if isinstance(previous.get("validation_errors"), list)
            else []
        )
        protected_targets.append(target)
    result["target_sites"] = protected_targets
    return result


def _changed_publish_content_targets(
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> dict[int, dict[str, Any]]:
    """返回发布内容已变化的目标，忽略客户端回传的旧状态快照。"""

    existing_platform = str(existing.get("platform") or "").strip().lower()
    existing_site = str(existing.get("site") or "").strip()
    existing_targets = {
        _draft_target_identity(
            target,
            fallback_platform=existing_platform,
            fallback_site=existing_site,
        ): target
        for target in (
            existing.get("target_sites")
            if isinstance(existing.get("target_sites"), list)
            else []
        )
        if isinstance(target, dict)
    }
    incoming_rows = [
        target
        for target in (
            incoming.get("target_sites")
            if isinstance(incoming.get("target_sites"), list)
            else []
        )
        if isinstance(target, dict)
    ]
    incoming_identities = {_draft_target_identity(target) for target in incoming_rows}
    root_changed = any(
        existing.get(field) != incoming.get(field)
        for field in _DRAFT_PUBLISH_CONTENT_FIELDS
    ) or bool(set(existing_targets).difference(incoming_identities))
    changed: dict[int, dict[str, Any]] = {}
    for index, target in enumerate(incoming_rows):
        previous = existing_targets.get(_draft_target_identity(target))
        target_changed = previous is None or any(
            previous.get(field) != target.get(field)
            for field in _TARGET_PUBLISH_CONTENT_FIELDS
        )
        mercado_terms_changed = (
            _draft_target_identity(target)[0] == "mercadolibre"
            and any(existing.get(field) != incoming.get(field)
                    for field in ("allow_gtin_exemption", "sale_terms"))
        )
        yandex_warranty_changed = (
            _draft_target_identity(target)[0] == "yandex"
            and existing.get("guarantee_period", {}) != incoming.get("guarantee_period", {})
        )
        if root_changed or target_changed or mercado_terms_changed or yandex_warranty_changed:
            changed[index] = previous if isinstance(previous, dict) else {}
    return changed


class ProductStore:
    """Product/draft CRUD + index + workflow status over ``ErpDatabase``."""

    def __init__(
        self,
        db: ErpDatabase,
        *,
        image_draft_guard: Callable[[str], None] | None = None,
        forbidden_categories_loader: Callable[[], dict[str, Any]] | None = None,
        category_ancestors_loader: Callable[[str, str], tuple[str, ...]] | None = None,
        shared_app_config_loader: Callable[[], dict[str, Any]] | None = None,
        ocr_rows_loader: Callable[[dict], list[SkuOcrRow]] | None = None,
        account_scope: str = "",
    ) -> None:
        self._db = db
        self._image_draft_guard = image_draft_guard
        self._forbidden_categories_loader = forbidden_categories_loader
        self._category_ancestors_loader = category_ancestors_loader
        self._shared_app_config_loader = shared_app_config_loader
        self._ocr_rows_loader = ocr_rows_loader
        self._account_scope = str(account_scope or "")

    def mutation_scope(self, arguments):
        keys = set()
        draft_ids: list[str] = []

        def collect(value):
            if not isinstance(value, dict):
                return
            for field in ("product_id", "product_ids"):
                ids = value.get(field, [])
                ids = ids if isinstance(ids, (list, tuple)) else [ids]
                keys.update("product:" + str(i) for i in ids if i)
            for field in ("draft_id", "draft_ids", "target_draft_id"):
                ids = value.get(field, [])
                ids = ids if isinstance(ids, (list, tuple)) else [ids]
                for draft_id in ids:
                    if draft_id:
                        draft_ids.append(str(draft_id))
            for nested in value.values():
                if isinstance(nested, dict):
                    collect(nested)

        collect(arguments)
        if draft_ids:
            product_ids_by_draft = self._db.draft_product_ids(draft_ids)
            for draft_id in draft_ids:
                cleaned = draft_id.strip()
                product_id = product_ids_by_draft.get(cleaned) or product_ids_by_draft.get(draft_id)
                keys.add(
                    "product:" + str(product_id)
                    if product_id
                    else "draft:" + draft_id
                )
        return product_resource_locks(self._db.db_path, keys)

    def draft_record(self, draft_id: str) -> dict[str, Any]:
        """读取指定草稿的持久记录；不存在时返回空值，不能回落到其他商品。"""
        return self._db.load_draft_model(draft_id)

    # -- workflow status -----------------------------------------------------

    def draft_workflow_status(
        self, product: dict[str, Any], platform: str = "mercadolibre"
    ) -> str:
        product = normalize_product_fields(product or {})
        platform = str(platform or "mercadolibre").strip().lower() or "mercadolibre"
        draft = (
            (product.get("drafts") or {}).get(platform)
            if isinstance(product.get("drafts"), dict)
            else {}
        )
        draft = draft if isinstance(draft, dict) else {}
        publish_status = str(draft.get("publish_status") or "").strip().lower()
        if publish_status in {"published", "real_publish_success", "success"}:
            return "published"
        if not (
            draft.get("enabled")
            or draft.get("title")
            or draft.get("category_id")
            or draft.get("status")
        ):
            return "collected"
        if _draft_publish_fields_ready(draft) and _draft_precheck_ready(
            product, platform, draft
        ):
            return "ready_to_publish"
        if _draft_copy_ready(draft) and _draft_images_ready(draft):
            return "images_ready"
        if _draft_copy_ready(draft):
            return "copy_ready"
        return "claimed"

    def publish_queue_platforms(
        self, product: dict[str, Any], requested_platforms: list[str] | None = None
    ) -> list[str]:
        product = self.sync_product_workflow_statuses(product or {})
        targets = requested_platforms or list(PLATFORMS)
        normalized_targets = [
            str(platform or "").strip().lower()
            for platform in targets
            if str(platform or "").strip().lower() in PLATFORMS
        ]
        eligible: list[str] = []
        for platform in normalized_targets:
            draft = (
                (product.get("drafts") or {}).get(platform)
                if isinstance(product.get("drafts"), dict)
                else {}
            )
            draft = draft if isinstance(draft, dict) else {}
            if self.draft_workflow_status(
                product, platform
            ) == "ready_to_publish" or _draft_precheck_ready(product, platform, draft):
                eligible.append(platform)
        return eligible

    def sync_product_workflow_statuses(self, product: dict[str, Any]) -> dict[str, Any]:
        normalized = normalize_product_fields(product or {})
        drafts = (
            normalized.get("drafts")
            if isinstance(normalized.get("drafts"), dict)
            else {}
        )
        for platform, draft in list(drafts.items()):
            if platform not in PLATFORMS or not isinstance(draft, dict):
                continue
            draft["status"] = self.draft_workflow_status(normalized, platform)
            drafts[platform] = draft
        normalized["workflow_statuses"] = {
            platform: drafts[platform].get("status", "collected")
            for platform in PLATFORMS
            if isinstance(drafts.get(platform), dict)
        }
        return normalized

    def product_index_status(
        self, product: dict[str, Any], platform: str = "mercadolibre"
    ) -> dict[str, Any]:
        product = self.sync_product_workflow_statuses(product)
        source = (
            product.get("source") if isinstance(product.get("source"), dict) else {}
        )
        draft = (
            (product.get("drafts") or {}).get(platform)
            if isinstance(product.get("drafts"), dict)
            else {}
        )
        draft = draft if isinstance(draft, dict) else {}
        pool = _source_pool_items(product)
        workflow_status = self.draft_workflow_status(product, platform)
        has_copy = workflow_status in {
            "copy_ready",
            "images_ready",
            "ready_to_publish",
            "published",
        }
        has_generated_image = any(
            str(item.get("origin") or "") in {"ai_generated", "chatgpt_import"}
            for item in pool
        )
        queue_platforms = self.publish_queue_platforms(product, [platform])
        return {
            "collect_status": source.get("collect_status")
            or ("success" if source.get("title") else "pending"),
            "workflow_status": workflow_status,
            "draft_statuses": product.get("workflow_statuses") or {},
            "ai_copy_status": "done" if has_copy else "pending",
            "image_status": "done"
            if workflow_status in {"images_ready", "ready_to_publish", "published"}
            or pool
            else "pending",
            "category_status": "done" if draft.get("category_id") else "pending",
            "attributes_status": "done"
            if isinstance(draft.get("attributes"), dict) and draft.get("attributes")
            else "pending",
            "pricing_status": "done" if _draft_pricing_ready(draft) else "pending",
            "precheck_status": (
                (product.get("publish_preview") or {}).get(platform) or {}
            ).get("ok", "pending")
            if isinstance(product.get("publish_preview"), dict)
            else "pending",
            "publish_status": draft.get("publish_status") or "not_ready",
            "publish_queue_ready": bool(queue_platforms),
            "publish_queue_platforms": queue_platforms,
            "optimized": bool(has_copy or has_generated_image),
        }

    # -- product CRUD ----------------------------------------------------------

    def load_product(self) -> dict[str, Any]:
        records = self._db.list_product_records(limit=1, list_only=True)
        if records:
            loaded = self._db.load_product_model(records[0]["product_id"])
            if loaded:
                return normalize_persisted_product_fields(loaded)
        return normalize_product_fields(default_product_model())

    @product_mutation("product")
    def save_product(
        self,
        data: dict[str, Any],
        *,
        preserve_platform_facts: bool = True,
        include_drafts: bool = True,
    ) -> dict[str, Any]:
        incoming_id = str(data.get("product_id") or "").strip()
        existing = (
            self._db.load_product_model(incoming_id, include_drafts=False)
            if incoming_id
            else {}
        )
        if preserve_platform_facts:
            data = _preserve_image_platform_facts(
                data,
                existing if isinstance(existing, dict) else {},
            )
        reject_retired_product_category_fields(data)
        validate_product_root_fields(data)
        if int(data.get("schema_version") or 5) >= 5:
            for draft in (data.get("drafts") or {}).values():
                validate_draft_facts(draft)
        product = self.sync_product_workflow_statuses(
            enrich_product_image_dimensions(normalize_product_fields(data))
        )
        if incoming_id:
            product["product_id"] = product_identity(product)
        product_id = self._db.upsert_product_model(product)
        return normalize_persisted_product_fields(
            self._db.load_product_model(product_id, include_drafts=include_drafts)
        )

    @product_mutation("product")
    def update_video_pool(self, product_id: str, *, asset: dict | None = None, remove_id: str = "") -> dict:
        """合并当前商品最新素材，移除前核对所有草稿，不改写草稿和历史发布快照。"""
        return self._db.update_video_pool(product_id, asset=asset, remove_id=remove_id)

    def video_preparation_block(self, product: dict, draft: dict, *, adopt: bool) -> str:
        """与草稿列表共享类目、禁售和站点事实。单独制作商品素材不要求可发布。"""
        if not product or product.get("product_id") != draft.get("product_id"):
            return "商品和草稿归属不一致"
        selected = {row["sku_id"] for row in draft.get("sku_items", []) if row.get("selected")}
        active = {row["id"] for row in product.get("sku_items", []) if row.get("active", True)}
        if not selected or not selected.issubset(active):
            return "请核对草稿已选 SKU 和当前在用规格"
        if not draft.get("site") or not draft.get("target_sites"):
            return "请先确认目标站点"
        progress = compute_draft_progress(draft_progress_facts_from_raw(draft, product=product),
                                          forbidden_categories=self._forbidden_categories_map(),
                                          ancestor_ids_loader=self._category_ancestors_loader)
        if progress.get("forbidden"):
            return "草稿类目命中禁售限制"
        if not adopt:
            return ""
        if reason := video_platform_block(draft):
            return reason
        if any(not t.get("category_id") for t in draft["target_sites"]):
            return "请先确认草稿类目"
        protected = {"published", "real_publish_success", "success", "publishing", "archived"}
        if any(row.get(k) in protected for row in [draft, *draft["target_sites"]] for k in ("status", "publish_status")):
            return "草稿正在发布、已发布或已归档，不能修改选片"
        return ""

    @product_mutation("draft")
    def adopt_draft_video(self, draft_id: str, *, baseline: dict, video_id: str, source_id: str = "",
                          images: list[dict] | None = None, require_applied: bool = False) -> list[str]:
        """短锁内重读最新内容，只提交视频选择。沿用草稿保存的版本校验和预检失效规则。"""
        draft = self.draft_record(draft_id)
        if not draft or draft.get("product_id") != baseline["product_id"]:
            raise ValueError("草稿已删除或商品发生变化")
        product = self._db.load_product_model(draft["product_id"], include_drafts=False)
        if reason := self.video_preparation_block(product, draft, adopt=True):
            raise ValueError(reason)
        current = selection_snapshot(draft)
        if current != baseline and current != {**baseline, "shared": [video_id]}:
            raise ValueError("制作期间站点、已选 SKU 或视频选择发生变化，已保留当前选择")
        pool = {row["id"] for row in product["source"].get("video_pool", [])}
        if video_id not in pool or (source_id and source_id not in pool):
            raise ValueError("原片或成片已移出当前商品")
        if images:
            allowed = {row["id"]: row["sha256"] for row in image_candidates(product, draft)}
            chosen = {row["asset_id"] for row in draft.get("images", [])}
            for i, row in enumerate(images, 1):
                key = row["id"]
                if (key not in allowed or allowed[key] not in ("", row["sha256"]) or (require_applied and key not in chosen)):
                    raise ValueError(f"第 {i} 张图片已变化或不再适用")
        targets = [key for key, override in current["skus"].items() if override is None]
        if not targets:
            raise ValueError("已选 SKU 均有独立视频设置")
        if current["shared"] == [video_id]:
            return targets
        payload = {"draft_id": draft_id, "updated_at": draft["updated_at"], "target_sites": draft["target_sites"],
                   "video_asset_ids": [video_id]}
        _, error, _ = self.save_draft_content(payload, include_product_drafts=False)
        if error:
            raise ValueError(error["error"])
        return targets

    @product_mutation("product")
    def assign_upcs_to_product(
        self, data: dict[str, Any], sku_ids: tuple[str, ...] = (),
    ) -> tuple[list[dict[str, str]], dict[str, Any]]:
        """锁内重读商品后分配 SKU 条码，保留其他草稿与 SKU 的修改。"""
        product_id = str(data.get("product_id") or "").strip()
        product = self._db.load_product_model(product_id)
        if not product:
            raise ValueError("商品不存在，请先保存商品。")
        assignments, product_id = self._db.assign_upcs_to_product_model(product, sku_ids)
        return assignments, self.load_product_from_index(product_id, "")

    def collected_offers(self) -> dict[str, dict[str, Any]]:
        """同一编号有历史重复行时，只认采集箱中最近成功的商品。"""
        offers = {}
        for row in self._db.collection_sources():
            if row["collect_status"] in ("success", "collected"):
                offer_id = extract_1688_offer_id(row["source_url"])
                if offer_id:
                    offers.setdefault(offer_id, row)
        return offers

    def _collection_product_id(self, identity: str) -> str:
        if identity:
            for row in self._db.collection_sources():
                if collection_link_key(row["source_url"]) == identity:
                    return row["product_id"]
        return ""

    def _collection_product(self, product_id: str) -> dict[str, Any]:
        product = self._db.load_product_model(product_id) if product_id else {}
        return normalize_persisted_product_fields(product) if product else default_product_model()

    def collection_product(self, source_url: str) -> dict[str, Any]:
        """只读查询允许用带跟踪参数的网址查找已保存的无参数商品。"""
        identity = collection_link_key(source_url)
        product_id = self._collection_product_id(identity)
        if not product_id and identity == source_url and "?" in source_url:
            product_id = self._collection_product_id(source_url.partition("?")[0].rstrip("/"))
        return self._collection_product(product_id)

    @contextmanager
    def collection_mutation(self, source_url: str) -> Iterator[dict[str, Any]]:
        """网络和图片处理完成后再锁定来源，首次并发采集也使用同一个商品。"""
        identity = collection_link_key(source_url)
        with product_resource_locks(self._db.db_path, ["collection:" + identity]):
            product_id = self._collection_product_id(identity)
            with self.mutation_scope({"product_id": product_id}):
                yield self._collection_product(product_id)

    @product_mutation("product")
    def save_product_profile(
        self, data: dict[str, Any], *,
        estimate_updates: dict[str, dict[str, ConfirmedEdgeEstimate]] | None = None,
        source_updates: dict[str, dict[str, ProductDimensionSource]] | None = None,
        preserve_bundle_edges: set[str] | None = None,
        include_drafts: bool = True,
    ) -> dict[str, Any]:
        product_data = dict(data or {})
        product_data.pop("drafts", None)
        product_id = str(product_data.get("product_id") or "").strip()
        existing = (
            self.find_indexed_product(product_id, "", include_drafts=False)
            if product_id
            else {}
        )
        if existing.get("product_id") != product_id:
            existing = {}
        if "sku_items" in product_data:
            # 估算来源由服务端维护。旧客户端省略此字段时也能保留，改值后由 SKU 归一化清除。
            previous = {row["id"]: row.get("package_estimates", {}) for row in existing.get("sku_items", [])}
            origins = {**previous, **(estimate_updates or {})}
            old_rows = {row["id"]: row for row in existing.get("sku_items", [])}
            incoming = []
            for raw in product_data["sku_items"]:
                sid = raw.get("id")
                old = old_rows.get(sid, {})
                sources = (source_updates or {}).get(sid, old.get("product_dimension_sources", {}))
                row = {**raw, "package_estimates": origins.get(sid, {}), "product_dimension_sources": sources}
                gross = (row.get("package_dimensions") or {}).get("weight_kg")
                old_gross = (old.get("package_dimensions") or {}).get("weight_kg")
                confirming = "weight_kg" in previous.get(sid, {}) and "weight_kg" not in row["package_estimates"]
                if confirming or positive_measurement(gross) != positive_measurement(old_gross):
                    if error := gross_weight_error(row, gross):
                        raise ValueError(f"{sid} {error}")
                incoming.append(row)
            product_data["sku_items"] = incoming
        if str(existing.get("product_id") or "").strip() == product_id:
            if product_data.get("updated_at") and product_data["updated_at"] != existing.get("updated_at"):
                raise ValueError("商品资料已更新，请重新加载后保存。")
            existing.pop("drafts", None)
            existing_source = (
                existing.get("source")
                if isinstance(existing.get("source"), dict)
                else {}
            )
            patch_source = (
                product_data.get("source")
                if isinstance(product_data.get("source"), dict)
                else {}
            )
            if "sku_items" in product_data:
                existing_rows = {row["id"]: row for row in existing.get("sku_items", []) if isinstance(row, dict) and row.get("id")}
                incoming_ids = {row.get("id") for row in product_data["sku_items"] if isinstance(row, dict)}
                removed_ids = [row_id for row_id in existing_rows if row_id not in incoming_ids]
                published_ids: set[str] | None = None
                if removed_ids:
                    published_ids = self._db.published_sku_ids_for_product(product_id)
                    blocked_published = [row_id for row_id in removed_ids if row_id in published_ids]
                    if blocked_published:
                        names = [
                            str(existing_rows[row_id].get("name") or row_id).strip()
                            for row_id in blocked_published
                        ]
                        raise ValueError(
                            "以下 SKU 已有平台发布或待确认记录，不能删除，请改为停用："
                            + "、".join(names)
                        )
                    removed_set = set(removed_ids)
                    for raw_row in product_data["sku_items"]:
                        if not isinstance(raw_row, dict):
                            continue
                        bundle_comps = normalize_bundle_components(raw_row.get("bundle_components"))
                        if not bundle_comps:
                            continue
                        missing_children = [
                            comp["sku_id"] for comp in bundle_comps if comp["sku_id"] in removed_set
                        ]
                        if missing_children:
                            bundle_name = str(raw_row.get("name") or raw_row.get("id") or "组合 SKU").strip()
                            child_names = [
                                str(existing_rows[cid].get("name") or cid).strip()
                                for cid in missing_children
                            ]
                            raise ValueError(
                                f"SKU「{'、'.join(child_names)}」正被组合 SKU「{bundle_name}」引用，请先修改或同时删除对应组合 SKU。"
                            )
                updated_rows: list[dict[str, Any]] = []
                for raw_row in product_data["sku_items"]:
                    row = dict(raw_row) if isinstance(raw_row, dict) else raw_row
                    if not isinstance(row, dict):
                        updated_rows.append(row)
                        continue
                    old_row = existing_rows.get(str(row.get("id") or "").strip())
                    if old_row is not None:
                        old_bundle = old_row.get("bundle_components") or []
                        new_bundle = normalize_bundle_components(row.get("bundle_components"))
                        if not bundle_components_equal(old_bundle, new_bundle):
                            if published_ids is None:
                                published_ids = self._db.published_sku_ids_for_product(product_id)
                            if old_row["id"] in published_ids:
                                raise ValueError("该组合 SKU 已有平台发布记录，禁止修改包含的子 SKU，请停用后新建。")
                            # 配比变化后不能继续沿用旧组合的总容量。
                            if row.get("rigid_capacity_ml") == old_row.get("rigid_capacity_ml"):
                                row.pop("rigid_capacity_ml", None)
                            if new_bundle and old_row["id"] not in (preserve_bundle_edges or ()):
                                old_dims = old_row.get("package_dimensions") if isinstance(old_row.get("package_dimensions"), dict) else {}
                                new_dims = row.get("package_dimensions") if isinstance(row.get("package_dimensions"), dict) else {}
                                edges_unchanged = all(
                                    str(new_dims.get(edge) or "").strip() == str(old_dims.get(edge) or "").strip()
                                    for edge in ("length_cm", "width_cm", "height_cm")
                                )
                                if edges_unchanged:
                                    clear_bundle_edge_dimensions(row)
                    updated_rows.append(row)
                product_data["sku_items"] = updated_rows
            product_data = {**existing, **product_data}
            if isinstance(patch_source.get("attributes"), dict):
                old_attributes = existing_source.get("attributes") or {}
                new_attributes = patch_source["attributes"]
                product_attributes = dict(product_data.get("attributes") or {})
                # 清理已修改来源属性的采集副本，避免旧值继续成为 AI 证据。
                # 与来源值不同的主档属性属于独立维护资料，保留供冲突核实。
                for key, value in old_attributes.items():
                    if (
                        (key not in new_attributes or new_attributes[key] != value)
                        and key in product_attributes
                        and product_attributes[key] == value
                    ):
                        del product_attributes[key]
                product_data["attributes"] = product_attributes
            product_data["source"] = {**existing_source, **patch_source}
        source = (
            product_data.get("source")
            if isinstance(product_data.get("source"), dict)
            else None
        )
        if source is not None and "name" in product_data:
            source["title"] = str(
                product_data.get("name") or source.get("title") or ""
            ).strip()
        return self.save_product(product_data, include_drafts=include_drafts)

    def published_sku_ids(self, product_id: str) -> list[str]:
        """返回该商品在任意平台草稿中已有发布或待确认记录的 SKU ID 列表。"""
        return sorted(self._db.published_sku_ids_for_product(product_id))

    # -- index views -------------------------------------------------------------

    def sanitize_products_index(
        self,
        items: list[dict[str, Any]],
        *,
        s3_profile: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        resolved_s3 = s3_profile if s3_profile is not None else self._load_shared_draft_list_context()[2]
        sanitized: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            record = dict(item)
            variants = _display_image_variants(
                str(record.get("main_image") or ""),
                s3_profile=resolved_s3,
            )
            record["main_image"] = variants["thumb_url"]
            if variants["fallback_thumb_url"]:
                record["main_image_fallback"] = variants["fallback_thumb_url"]
            if variants["original_url"]:
                record["main_image_original"] = variants["original_url"]
            sanitized.append(record)
        return sanitized

    def load_products_index(self) -> list[dict[str, Any]]:
        return self.sanitize_products_index(self._db.list_product_records(limit=None))

    def load_product_list_rows(self, *, connection=None, ids=None) -> list[dict[str, Any]]:
        return self.sanitize_products_index(self._db.list_product_records(limit=None, list_only=True, connection=connection, ids=ids))

    def product_list_etag(self) -> str:
        """基于数据库 O(1) 轻量聚合令牌与共享 S3 目标生成采集箱列表强校验 ETag。"""
        _, _, s3_profile = self._load_shared_draft_list_context()
        s3_fp = s3_target_fingerprint(s3_profile)[:16] if s3_profile else ""
        tokens = self._db.catalog_list_version_tokens()
        seed = json.dumps(
            {
                "account_scope": self._account_scope or str(self._db.db_path),
                "db": tokens,
                "s3": s3_fp,
                "sync_epoch": image_media_service.preview_sync_epoch(),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return f'"products-{hashlib.sha256(seed).hexdigest()[:24]}"'

    def _forbidden_categories_map(self) -> dict[str, str] | None:
        if self._forbidden_categories_loader is None:
            return None
        try:
            return build_forbidden_categories_map(self._forbidden_categories_loader())
        except Exception:
            return None

    def _load_shared_draft_list_context(
        self,
    ) -> tuple[dict[str, str] | None, str, dict[str, Any] | None]:
        """只读一次共享 app_config，同时解析禁售名单与默认共享 S3 目标。"""
        shared_cfg: dict[str, Any] | None = None
        if self._shared_app_config_loader is not None:
            try:
                loaded = self._shared_app_config_loader()
                if isinstance(loaded, dict):
                    shared_cfg = loaded
            except Exception:
                shared_cfg = None
        if shared_cfg is not None:
            raw_forbidden = shared_cfg.get("forbidden_categories")
            forbidden_map = build_forbidden_categories_map(raw_forbidden)
            s3_profile = image_media_service.shared_s3_profile_from_config(shared_cfg)
        else:
            forbidden_map = self._forbidden_categories_map()
            s3_profile = image_media_service.current_shared_s3_profile()
        forbidden_fp = hashlib.sha256(
            json.dumps(forbidden_map or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16]
        return forbidden_map, forbidden_fp, s3_profile

    def draft_list_etag(self, scope: str = "active") -> str:
        """基于数据库 O(1) 轻量聚合令牌、禁售名单与共享 S3 目标生成草稿列表强校验 ETag。"""
        _, forbidden_fp, s3_profile = self._load_shared_draft_list_context()
        s3_fp = s3_target_fingerprint(s3_profile)[:16] if s3_profile else ""
        tokens = self._db.draft_list_version_tokens()
        seed = json.dumps(
            {
                "scope": str(scope or "active").strip().lower(),
                "account_scope": self._account_scope or str(self._db.db_path),
                "db": tokens,
                "forbidden": forbidden_fp,
                "s3": s3_fp,
                "sync_epoch": image_media_service.preview_sync_epoch(),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return f'"drafts-{hashlib.sha256(seed).hexdigest()[:24]}"'

    def _enrich_draft_row(
        self,
        item: dict[str, Any],
        *,
        forbidden_map: dict[str, str] | None,
        s3_profile: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        record = dict(item)
        variants = _display_image_variants(
            str(record.get("main_image") or ""),
            s3_profile=s3_profile,
        )
        record["main_image"] = variants["thumb_url"]
        if variants["fallback_thumb_url"]:
            record["main_image_fallback"] = variants["fallback_thumb_url"]
        if variants["original_url"]:
            record["main_image_original"] = variants["original_url"]
        facts = record.pop("_progress_facts", None)
        processed_count = int(record.pop("_processed_image_count", 0) or 0)
        if not isinstance(facts, dict):
            raw = record.get("raw") if isinstance(record.get("raw"), dict) else {}
            facts = draft_progress_facts_from_raw(
                raw,
                primary_platform=str(record.get("platform") or ""),
                primary_site=str(record.get("site") or ""),
                processed_image_count=processed_count,
            )
        progress = compute_draft_progress(
            facts,
            publish_state=str(record.get("publish_state") or "unpublished"),
            display_status=str(record.get("status") or ""),
            forbidden_categories=forbidden_map,
            ancestor_ids_loader=self._category_ancestors_loader,
        )
        record["progress"] = progress
        if progress.get("forbidden") and record.get("publish_state") not in {"publishing", "published"}:
            record["status"] = "category_forbidden"
        return record

    def load_drafts_index(self, scope: str = "active") -> list[dict[str, Any]]:
        forbidden_map, _, s3_profile = self._load_shared_draft_list_context()
        return [
            self._enrich_draft_row(item, forbidden_map=forbidden_map, s3_profile=s3_profile)
            for item in self._db.iter_draft_records(scope=scope)
            if isinstance(item, dict)
        ]

    def load_draft_list_rows(self, scope: str = "active", *, connection=None, ids=None) -> list[dict[str, Any]]:
        forbidden_map, _, s3_profile = self._load_shared_draft_list_context()
        return [
            self._enrich_draft_row(item, forbidden_map=forbidden_map, s3_profile=s3_profile)
            for item in self._db.list_draft_rows(scope, limit=None, connection=connection, ids=ids)
            if isinstance(item, dict)
        ]

    def iter_drafts_index(self, scope: str = "active") -> Iterator[dict[str, Any]]:
        """流式读取完整草稿集合；供需要精确 total/count 的服务使用。"""
        forbidden_map, _, s3_profile = self._load_shared_draft_list_context()
        for item in self._db.iter_draft_records(scope=scope):
            if isinstance(item, dict):
                yield self._enrich_draft_row(item, forbidden_map=forbidden_map, s3_profile=s3_profile)

    def delete_products_from_index(
        self,
        product_ids: list[Any],
        *,
        include_indexes: bool = True,
        verify=None,
    ) -> dict[str, Any]:
        ids = _normalize_delete_ids(
            product_ids if isinstance(product_ids, list) else [product_ids]
        )
        if not ids:
            result: dict[str, Any] = {
                "ok": False,
                "error": "请先选择要删除的商品。",
                "deleted": 0,
                "deletedIds": [],
            }
            if include_indexes:
                result["productsIndex"] = self.load_products_index()
            return result

        outcomes = self._db.remove_products_from_library(ids, verify=verify)
        deleted_ids: list[str] = []
        detached_ids: list[str] = []
        preserved_draft_count = 0
        missing_ids: list[str] = []
        for product_id in ids:
            outcome = outcomes.get(product_id) or {
                "removed": False,
                "mode": "missing",
                "draft_count": 0,
            }
            if outcome["removed"]:
                deleted_ids.append(product_id)
                if outcome["mode"] == "detached":
                    detached_ids.append(product_id)
                    preserved_draft_count += int(outcome["draft_count"] or 0)
            else:
                missing_ids.append(product_id)

        message = (
            f"已从采集箱移除 {len(deleted_ids)} 个商品（已安全保留 {len(detached_ids)} 个商品关联的 {preserved_draft_count} 份草稿及商品主档）。"
            if detached_ids
            else f"已删除 {len(deleted_ids)} 个商品。"
        )

        payload: dict[str, Any] = {
            "ok": True,
            "deleted": len(deleted_ids),
            "deletedIds": deleted_ids,
            "detachedIds": detached_ids,
            "preservedDraftCount": preserved_draft_count,
            "missingIds": missing_ids,
            "message": message,
        }
        if include_indexes:
            products_index = self.load_products_index()
            product = self.load_product()
            payload.update(
                productsIndex=products_index,
                product=product,
                imagePool=current_image_pool(product),
            )
        return payload

    @product_mutation("draft")
    def delete_draft_from_index(
        self,
        draft_id: Any,
        *,
        delete_product: bool = False,
        include_indexes: bool = True,
        verify=None,
    ) -> dict[str, Any]:
        normalized_ids = _normalize_delete_ids(draft_id)
        if not normalized_ids:
            empty_result: dict[str, Any] = {
                "ok": False,
                "error": "请先选择要删除的草稿。",
                "deleted": 0,
                "deletedDraftId": "",
                "deletedDraftIds": [],
                "deletedIds": [],
                "deletedProductIds": [],
                "skippedProductIds": [],
                "missingIds": [],
            }
            if include_indexes:
                empty_result["draftsIndex"] = self.load_draft_list_rows(scope="all")
            return empty_result

        publish_states = {} if verify else self._db.draft_publish_states(normalized_ids)
        blocked_ids: list[str] = []
        deletable_ids: list[str] = []
        for normalized_id in normalized_ids:
            if publish_states.get(normalized_id) == "publishing":
                blocked_ids.append(normalized_id)
            else:
                deletable_ids.append(normalized_id)

        batch_outcome = self._db.delete_draft_models(
            deletable_ids,
            delete_products=bool(delete_product),
            verify=verify,
        )
        deleted_ids = batch_outcome["deleted_ids"]
        missing_ids = batch_outcome["missing_ids"]
        affected_product_ids = batch_outcome["affected_product_ids"]
        deleted_product_ids = batch_outcome.get("deleted_product_ids", [])
        skipped_product_ids = batch_outcome.get("skipped_product_ids", [])

        deleted_count = len(deleted_ids)
        if deleted_count:
            if delete_product:
                if (
                    deleted_count == 1
                    and len(deleted_product_ids) == 1
                    and not skipped_product_ids
                    and not blocked_ids
                ):
                    message = "草稿及关联的采集商品已删除。"
                else:
                    parts = [f"已删除 {deleted_count} 个草稿"]
                    if deleted_product_ids:
                        parts.append(f"一并删除 {len(deleted_product_ids)} 个 1 对 1 采集商品")
                    if skipped_product_ids:
                        parts.append(
                            f"保留 {len(skipped_product_ids)} 个非 1 对 1 或已移出采集箱的商品"
                        )
                    if blocked_ids:
                        parts.append(
                            f"已跳过 {len(blocked_ids)} 个发布中的草稿（请等待任务完成后再删除）"
                        )
                    message = "；".join(parts) + "。"
            elif blocked_ids:
                message = f"已删除 {deleted_count} 个草稿；已跳过 {len(blocked_ids)} 个发布中的草稿（请等待任务完成后再删除）。"
            else:
                message = (
                    "草稿已删除。" if deleted_count == 1 else f"已删除 {deleted_count} 个草稿。"
                )
        elif blocked_ids:
            message = "发布中的草稿暂不支持删除，请等待发布任务完成后再操作。"
        else:
            message = "草稿不存在或已被删除。"

        payload: dict[str, Any] = {
            "ok": deleted_count > 0,
            "deleted": deleted_count,
            "deletedDraftId": deleted_ids[0] if deleted_count == 1 else "",
            "deletedDraftIds": deleted_ids,
            "deletedIds": deleted_ids,
            "deletedProductIds": deleted_product_ids,
            "skippedProductIds": skipped_product_ids,
            "missingIds": missing_ids,
            "blockedIds": blocked_ids,
            "affectedProductIds": affected_product_ids,
            "message": message,
            "error": "" if deleted_count else message,
        }
        if include_indexes:
            deleted_product_set = set(deleted_product_ids)
            product = (
                self.load_product_from_index(affected_product_ids[0], "")
                if len(affected_product_ids) == 1
                and affected_product_ids[0] not in deleted_product_set
                else self.load_product()
            )
            payload.update(
                product=product,
                productsIndex=self.load_products_index(),
                draftsIndex=self.load_draft_list_rows(scope="all"),
                imagePool=current_image_pool(product),
            )
        return payload

    def find_indexed_product(
        self,
        product_id: str = "",
        file_path: str = "",
        *,
        include_drafts: bool = True,
    ) -> dict[str, Any]:
        product_id = str(product_id or "").strip()
        file_path = str(file_path or "").strip()
        sqlite_product_id = product_id
        if not sqlite_product_id and file_path.startswith("sqlite://products/"):
            sqlite_product_id = file_path.rsplit("/", 1)[-1]
        if sqlite_product_id:
            loaded = self._db.load_product_model(
                sqlite_product_id, include_drafts=include_drafts
            )
            if loaded:
                return normalize_persisted_product_fields(loaded)
        return {}

    def load_product_from_index(
        self,
        product_id: str = "",
        file_path: str = "",
        *,
        include_drafts: bool = True,
    ) -> dict[str, Any]:
        return (
            self.find_indexed_product(
                product_id, file_path, include_drafts=include_drafts
            )
            or self.load_product()
        )

    def load_required_product_from_body(
        self, body: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        product_id = product_id_from_body(body)
        if not product_id:
            return {}, {"ok": False, "error": "product_id 不能为空"}, 400
        product = self.load_product_from_index(product_id, "")
        loaded_id = str(product.get("product_id") or "").strip()
        if loaded_id != product_id:
            return (
                {},
                {"ok": False, "error": "商品不存在", "product_id": product_id},
                404,
            )
        return product, None, 200

    def find_draft_from_index(self, draft_id: str) -> dict[str, Any]:
        draft_id = str(draft_id or "").strip()
        if draft_id:
            loaded = self._db.load_product_for_draft(draft_id)
            if loaded:
                current_draft_id = str(loaded.pop("current_draft_id", "") or draft_id)
                current_draft_platform = str(loaded.pop("current_draft_platform", ""))
                product = normalize_persisted_product_fields(loaded)
                product["current_draft_id"] = current_draft_id
                product["current_draft_platform"] = current_draft_platform
                return product
        return {}

    def load_draft_from_index(self, draft_id: str) -> dict[str, Any]:
        return self.find_draft_from_index(draft_id) or self.load_product()

    # -- draft detail --------------------------------------------------------------

    def draft_product_context(self, product: dict[str, Any]) -> dict[str, Any]:
        normalized = normalize_product_fields(product or {})
        source = (
            normalized.get("source")
            if isinstance(normalized.get("source"), dict)
            else {}
        )
        dimensions = (
            source.get("dimensions")
            if isinstance(source.get("dimensions"), dict)
            else {}
        )
        sku_items = deepcopy(normalized.get("sku_items", []))
        product_id = str(normalized.get("product_id") or "")
        published_sku_ids = (
            sorted(self._db.published_sku_ids_for_product(product_id))
            if product_id and any(is_bundle_sku(item) for item in sku_items)
            else []
        )
        return {
            "product_id": product_id,
            "updated_at": str(normalized.get("updated_at") or ""),
            "published_sku_ids": published_sku_ids,
            "source_product_id": str(
                normalized.get("source_product_id")
                or normalized.get("product_id")
                or ""
            ),
            "title": str(normalized.get("name") or source.get("title") or ""),
            "source_title": str(source.get("title") or normalized.get("name") or ""),
            "source_platform": str(source.get("source_platform") or ""),
            "source_url": str(source.get("source_url") or ""),
            "brand": str(normalized.get("brand") or source.get("brand") or ""),
            "model": str(normalized.get("model") or source.get("model") or ""),
            "sku": str(normalized.get("sku") or ""),
            "stock": str(normalized.get("stock") or ""),
            "source_price": str(source.get("price") or ""),
            "currency": str(source.get("currency") or ""),
            "weight_kg": str(
                source.get("weight_kg") or normalized.get("weight_kg") or ""
            ),
            "dimensions": {
                "length_cm": str(
                    dimensions.get("length_cm") or dimensions.get("lengthCm") or ""
                ),
                "width_cm": str(
                    dimensions.get("width_cm") or dimensions.get("widthCm") or ""
                ),
                "height_cm": str(
                    dimensions.get("height_cm") or dimensions.get("heightCm") or ""
                ),
            },
            "sku_items": sku_items,
            "source_videos": source.get("source_videos", []),
            "video_pool": source.get("video_pool", []),
            "image_pool": current_image_pool(normalized),
            "raw": normalized,
        }

    def load_draft_detail_from_index(
        self, draft_id: str, *, editor_only: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        result, error, status = self.load_draft_content(draft_id, include_product_drafts=not editor_only)
        if error is not None:
            return result, error, status
        if editor_only:
            context = self.draft_product_context(result["product"])
            context.pop("raw")
            return {"ok": True, "draft": result["draft"], "productContext": context}, None, status
        return self._draft_detail_response(result), None, status

    def _draft_detail_response(self, content: dict[str, Any]) -> dict[str, Any]:
        """页面响应在业务读写完成后组装，内部逐项操作不扫描页面索引。"""
        result = dict(content)
        product = result.pop("product")
        result.update(
            productContext=self.draft_product_context(product),
            productsIndex=self.load_products_index(),
            draftsIndex=self.load_draft_list_rows(scope="all"),
        )
        return result

    def load_draft_content(
        self, draft_id: str, *, include_product_drafts: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """读取规范化草稿及关联商品，供业务能力复用。"""
        draft_id = str(draft_id or "").strip()
        if not draft_id:
            return {}, {"ok": False, "error": "draft_id 不能为空"}, 400
        draft = self._db.load_draft_model(draft_id)
        if not draft:
            return {}, {"ok": False, "error": "草稿不存在", "draft_id": draft_id}, 404
        product = self._db.load_product_model(
            str(draft.get("source_product_id") or draft.get("product_id") or ""),
            include_drafts=include_product_drafts,
        )
        if not product:
            return (
                {},
                {"ok": False, "error": "草稿关联商品不存在", "draft_id": draft_id},
                404,
            )
        product = normalize_persisted_product_fields(product)
        return (
            {
                "ok": True,
                "draft": draft,
                "product": product,
            },
            None,
            200,
        )

    def _duplicate_single_draft(
        self,
        draft_id: str,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, int]:
        """克隆单份草稿并落库，返回 (saved_draft, normalized_product, error, status)。"""

        draft_id = str(draft_id or "").strip()
        if not draft_id:
            return None, None, {"ok": False, "error": "draft_id 不能为空"}, 400
        existing = self._db.load_draft_model(draft_id)
        if not existing:
            return (
                None,
                None,
                {
                    "ok": False,
                    "error": "草稿不存在",
                    "draft_id": draft_id,
                },
                404,
            )

        product_id = str(existing.get("product_id") or "").strip()
        source_product_id = str(existing.get("source_product_id") or product_id).strip()
        platform = str(existing.get("platform") or "").strip().lower()
        if not product_id or platform not in PLATFORMS:
            return (
                None,
                None,
                {
                    "ok": False,
                    "error": "草稿关联商品或平台无效",
                    "draft_id": draft_id,
                },
                400,
            )
        product = self._db.load_product_model(product_id)
        if not product:
            return (
                None,
                None,
                {
                    "ok": False,
                    "error": "草稿关联商品不存在",
                    "draft_id": draft_id,
                },
                404,
            )

        duplicated = deepcopy(existing)
        # 本地草稿身份、平台卖家身份与操作幂等键均不能由原草稿继承。
        for field in ("draft_id", "product_id", "created_at", "updated_at"):
            duplicated.pop(field, None)
        duplicated.update(
            {
                "copy_operation_key": "",
                "validation_errors": _pending_attribute_review_errors(
                    existing.get("validation_errors")
                ),
            }
        )
        for field in _DRAFT_SERVER_OWNED_PUBLISH_FIELDS:
            duplicated[field] = deepcopy(_SERVER_OWNED_PUBLISH_FIELD_DEFAULTS[field])

        targets: list[dict[str, Any]] = []
        for raw_target in (
            duplicated.get("target_sites")
            if isinstance(duplicated.get("target_sites"), list)
            else []
        ):
            if not isinstance(raw_target, dict):
                continue
            target = deepcopy(raw_target)
            for field in _TARGET_SERVER_OWNED_PUBLISH_FIELDS:
                target[field] = deepcopy(_SERVER_OWNED_PUBLISH_FIELD_DEFAULTS[field])
            target["validation_errors"] = _pending_attribute_review_errors(
                raw_target.get("validation_errors")
            )
            if isinstance(target.get("sites_to_sell"), list):
                operations: list[dict[str, Any]] = []
                for raw_operation in target["sites_to_sell"]:
                    if not isinstance(raw_operation, dict):
                        continue
                    operation = deepcopy(raw_operation)
                    operation.pop("status", None)
                    operations.append(operation)
                target["sites_to_sell"] = operations
            targets.append(target)
        duplicated["target_sites"] = targets
        duplicated_draft_id = new_draft_id()
        duplicated["draft_id"] = duplicated_draft_id
        for sku in duplicated.get("sku_items", []):
            sku["publications"] = {}
            # 核价依据属于商品成本和销售条件，不绑定草稿或卖家身份。
            # 保留已应用报价，发布预检继续核对币种、成本、包装及费用是否变化。
            # 同平台复制草稿属于独立新刊登（如 AB 测/多链接），须使用区别于原草稿的卖家编码避免平台冲突。
            sku_id = str(sku.get("sku_id") or "").strip()
            sku["sku"] = "SKU-" + sku_fingerprint([duplicated_draft_id, sku_id])[:20].upper()

        # 同一商品可能保留原草稿的发布预览；副本状态只能按自身内容重新计算。
        product_for_status = deepcopy(product)
        product_for_status.pop("publish_preview", None)
        product_drafts = (
            deepcopy(product_for_status.get("drafts"))
            if isinstance(product_for_status.get("drafts"), dict)
            else {}
        )
        product_drafts[platform] = duplicated
        product_for_status["drafts"] = product_drafts
        duplicated["status"] = self.draft_workflow_status(
            product_for_status,
            platform,
        )

        saved_draft_id = self._db.upsert_draft_model(
            product_id,
            platform,
            duplicated,
        )
        draft = self._db.load_draft_model(saved_draft_id)
        normalized_product = normalize_persisted_product_fields(
            self._db.load_product_model(source_product_id or product_id)
        )
        return draft, normalized_product, None, 200

    @product_mutation("draft")
    def duplicate_draft_from_index(
        self,
        draft_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """复制独立草稿内容，并为副本创建新的本地与平台身份。"""

        draft, product, error, status = self._duplicate_single_draft(draft_id)
        if error is not None or draft is None or product is None:
            return {}, error or {"ok": False, "error": "复制草稿失败"}, status
        return (
            {
                "ok": True,
                "draft": draft,
                "productContext": self.draft_product_context(product),
                "productsIndex": self.load_products_index(),
                "draftsIndex": self.load_draft_list_rows(scope="all"),
                "message": "草稿已复制。",
            },
            None,
            200,
        )

    @product_mutation("draft")
    def duplicate_drafts_from_index(
        self,
        draft_ids: Any,
        *,
        include_indexes: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """批量复制多份草稿，为每份源草稿创建独立的新副本。"""

        normalized_ids = _normalize_delete_ids(draft_ids)
        if not normalized_ids:
            return (
                {},
                {
                    "ok": False,
                    "error": "请先选择要复制的草稿。",
                    "duplicated": 0,
                    "duplicatedDraftIds": [],
                    "sourceDraftIds": [],
                    "missingIds": [],
                    "failures": [],
                    "items": [],
                },
                400,
            )

        duplicated_draft_ids: list[str] = []
        source_draft_ids: list[str] = []
        missing_ids: list[str] = []
        failures: list[dict[str, str]] = []
        items: list[dict[str, Any]] = []
        failure_statuses: list[int] = []

        for source_id in normalized_ids:
            draft, _product, error, status = self._duplicate_single_draft(source_id)
            if error is not None or draft is None:
                error_msg = str((error or {}).get("error") or "复制草稿失败")
                failure_statuses.append(status)
                if status == 404:
                    missing_ids.append(source_id)
                failures.append({"draft_id": source_id, "error": error_msg})
                items.append(
                    {
                        "source_draft_id": source_id,
                        "ok": False,
                        "error": error_msg,
                    }
                )
                continue
            new_id = str(draft.get("draft_id") or "").strip()
            duplicated_draft_ids.append(new_id)
            source_draft_ids.append(source_id)
            items.append(
                {
                    "source_draft_id": source_id,
                    "draft_id": new_id,
                    "product_id": str(draft.get("product_id") or "").strip(),
                    "platform": str(draft.get("platform") or "").strip(),
                    "ok": True,
                }
            )

        duplicated_count = len(duplicated_draft_ids)
        if duplicated_count == 0:
            status_code = (
                404
                if failure_statuses and all(code == 404 for code in failure_statuses)
                else 400
            )
            error_message = failures[0]["error"] if failures else "草稿不存在"
            return (
                {},
                {
                    "ok": False,
                    "error": error_message,
                    "duplicated": 0,
                    "duplicatedDraftIds": [],
                    "sourceDraftIds": [],
                    "missingIds": missing_ids,
                    "failures": failures,
                    "items": items,
                },
                status_code,
            )

        if failures:
            message = f"已复制 {duplicated_count} 份草稿；{len(failures)} 份失败。"
        elif duplicated_count == 1:
            message = "已复制 1 份草稿。"
        else:
            message = f"已批量复制 {duplicated_count} 份草稿。"

        result: dict[str, Any] = {
            "ok": True,
            "duplicated": duplicated_count,
            "duplicatedDraftIds": duplicated_draft_ids,
            "sourceDraftIds": source_draft_ids,
            "missingIds": missing_ids,
            "failures": failures,
            "items": items,
            "message": message,
        }
        if include_indexes:
            result["productsIndex"] = self.load_products_index()
            result["draftsIndex"] = self.load_draft_list_rows(scope="all")
        return result, None, 200

    def _duplicate_single_product(
        self,
        product_id: str,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, int]:
        """克隆单个在库采集箱商品并落库，返回 (normalized_product, error, status)。"""

        source_id = str(product_id or "").strip()
        if not source_id:
            return None, {"ok": False, "error": "product_id 不能为空"}, 400
        existing = self._db.load_product_model(source_id, include_drafts=False)
        if not existing or existing.get("in_library") is False:
            return (
                None,
                {
                    "ok": False,
                    "error": "商品不存在",
                    "product_id": source_id,
                },
                404,
            )

        duplicated = deepcopy(existing)
        for field in _DUPLICATED_PRODUCT_STRIPPED_KEYS:
            duplicated.pop(field, None)
        target_id = new_product_id()
        while self._db.load_product_model(target_id, include_drafts=False):
            target_id = new_product_id()
        duplicated["product_id"] = target_id
        duplicated["in_library"] = True
        duplicated["drafts"] = {}

        source = duplicated.get("source") if isinstance(duplicated.get("source"), dict) else {}
        source.pop("upc", None)
        original_videos = [
            deepcopy(item)
            for item in (source.get("video_pool") if isinstance(source.get("video_pool"), list) else [])
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        ]
        source["video_pool"] = []

        app_dir = self._db.db_path.parent.resolve()
        clone_cache: dict[tuple[str, str], tuple[str, str]] = {}
        ref_map: dict[str, tuple[str, str]] = {}

        raw_pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
        cloned_pool: list[dict[str, Any]] = []
        for raw_img in raw_pool:
            if not isinstance(raw_img, dict):
                continue
            img = deepcopy(raw_img)
            for field in _IMAGE_PLATFORM_FACT_FIELDS:
                img.pop(field, None)
            local_file: Path | None = None
            for ref_field in ("path", "local_path", "preview_url", "url"):
                local_file = _resolve_local_product_image(str(img.get(ref_field) or ""), app_dir)
                if local_file is not None:
                    break
            if local_file is not None:
                asset_id = str(img.get("id") or img.get("asset_id") or "").strip()
                cloned = _clone_local_image_file(
                    local_file,
                    app_dir=app_dir,
                    product_id=target_id,
                    cache=clone_cache,
                    asset_id=asset_id,
                )
                if cloned is not None:
                    rel_path, preview = cloned
                    for ref_field in ("path", "local_path", "preview_url", "url"):
                        old_ref = str(img.get(ref_field) or "").strip()
                        if old_ref and not _is_remote_http_url(old_ref):
                            ref_map[old_ref] = (rel_path, preview)
                    img["path"] = rel_path
                    img["local_path"] = rel_path
                    img["preview_url"] = preview
                    if not _is_remote_http_url(str(img.get("url") or "")):
                        img["url"] = preview
            cloned_pool.append(img)
        source["image_pool"] = cloned_pool

        raw_images = source.get("images") if isinstance(source.get("images"), list) else []
        cloned_images: list[str] = []
        for raw_ref in raw_images:
            ref = str(raw_ref or "").strip()
            if not ref:
                continue
            if ref in ref_map:
                cloned_images.append(ref_map[ref][0])
            else:
                local_file = _resolve_local_product_image(ref, app_dir)
                if local_file is not None:
                    cloned = _clone_local_image_file(
                        local_file,
                        app_dir=app_dir,
                        product_id=target_id,
                        cache=clone_cache,
                    )
                    cloned_images.append(cloned[0] if cloned else ref)
                else:
                    cloned_images.append(ref)
        source["images"] = cloned_images

        if isinstance(source.get("skus"), list):
            for raw_sku in source["skus"]:
                if isinstance(raw_sku, dict):
                    raw_sku["barcode"] = ""
                    raw_sku.pop("upc", None)
        duplicated["source"] = source

        sku_items = duplicated.get("sku_items") if isinstance(duplicated.get("sku_items"), list) else []
        for sku in sku_items:
            if not isinstance(sku, dict):
                continue
            # 副本商品必须清空已分配的 UPC/条码，避免与原商品冲突。
            sku["barcode"] = ""
            sku.pop("upc", None)
            for field in ("image", "image_url", "image_ref"):
                val = str(sku.get(field) or "").strip()
                if not val:
                    continue
                if val in ref_map:
                    sku[field] = ref_map[val][1]
                else:
                    local_file = _resolve_local_product_image(val, app_dir)
                    if local_file is not None:
                        cloned = _clone_local_image_file(
                            local_file,
                            app_dir=app_dir,
                            product_id=target_id,
                            cache=clone_cache,
                        )
                        if cloned is not None:
                            sku[field] = cloned[1]

        normalized_input = normalize_product_fields(duplicated)
        normalized_input["product_id"] = target_id
        normalized_input["in_library"] = True
        saved_id = self._db.upsert_product_model(normalized_input)
        for video in original_videos:
            self._db.update_video_pool(saved_id, asset=video, remove_id="")
        saved = normalize_persisted_product_fields(
            self._db.load_product_model(saved_id, include_drafts=False)
        )
        return saved, None, 200

    @product_mutation("product")
    def duplicate_product_from_index(
        self,
        product_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """复制单个采集箱商品，创建独立新商品主档且不复制草稿与发布记录。"""

        saved, error, status = self._duplicate_single_product(product_id)
        if error is not None or saved is None:
            return {}, error or {"ok": False, "error": "复制商品失败"}, status
        return (
            {
                "ok": True,
                "product": saved,
                "imagePool": current_image_pool(saved),
                "productsIndex": self.load_products_index(),
                "message": "商品已复制。",
            },
            None,
            200,
        )

    @product_mutation("product")
    def duplicate_products_from_index(
        self,
        product_ids: Any,
        *,
        include_indexes: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """批量复制多个采集箱商品，为每个源商品创建独立的新在库商品副本。"""

        normalized_ids = _normalize_delete_ids(product_ids)
        if not normalized_ids:
            return (
                {},
                {
                    "ok": False,
                    "error": "请先选择要复制的商品。",
                    "duplicated": 0,
                    "duplicatedProductIds": [],
                    "sourceProductIds": [],
                    "missingIds": [],
                    "failures": [],
                    "items": [],
                },
                400,
            )

        duplicated_product_ids: list[str] = []
        source_product_ids: list[str] = []
        missing_ids: list[str] = []
        failures: list[dict[str, str]] = []
        items: list[dict[str, Any]] = []
        failure_statuses: list[int] = []

        for source_id in normalized_ids:
            saved, error, status = self._duplicate_single_product(source_id)
            if error is not None or saved is None:
                error_msg = str((error or {}).get("error") or "复制商品失败")
                failure_statuses.append(status)
                if status == 404:
                    missing_ids.append(source_id)
                failures.append({"product_id": source_id, "error": error_msg})
                items.append(
                    {
                        "source_product_id": source_id,
                        "ok": False,
                        "error": error_msg,
                    }
                )
                continue
            new_id = str(saved.get("product_id") or "").strip()
            source_meta = saved.get("source") if isinstance(saved.get("source"), dict) else {}
            duplicated_product_ids.append(new_id)
            source_product_ids.append(source_id)
            items.append(
                {
                    "source_product_id": source_id,
                    "product_id": new_id,
                    "title": str(source_meta.get("title") or saved.get("name") or "").strip(),
                    "ok": True,
                }
            )

        duplicated_count = len(duplicated_product_ids)
        if duplicated_count == 0:
            status_code = (
                404
                if failure_statuses and all(code == 404 for code in failure_statuses)
                else 400
            )
            error_message = failures[0]["error"] if failures else "商品不存在"
            return (
                {},
                {
                    "ok": False,
                    "error": error_message,
                    "duplicated": 0,
                    "duplicatedProductIds": [],
                    "sourceProductIds": [],
                    "missingIds": missing_ids,
                    "failures": failures,
                    "items": items,
                },
                status_code,
            )

        if failures:
            message = f"已复制 {duplicated_count} 个商品；{len(failures)} 个失败。"
        elif duplicated_count == 1:
            message = "已复制 1 个商品。"
        else:
            message = f"已批量复制 {duplicated_count} 个商品。"

        result: dict[str, Any] = {
            "ok": True,
            "duplicated": duplicated_count,
            "duplicatedProductIds": duplicated_product_ids,
            "sourceProductIds": source_product_ids,
            "missingIds": missing_ids,
            "failures": failures,
            "items": items,
            "message": message,
        }
        if include_indexes:
            result["productsIndex"] = self.load_products_index()
        return result, None, 200

    @product_mutation("product")
    def import_draft_record(
        self,
        product_id: str,
        platform: str,
        draft_data: dict[str, Any],
    ) -> dict[str, Any]:
        """将已预校验的新导入草稿挂入指定宿主商品并重算初始工作流状态。"""
        product_id = str(product_id or "").strip()
        platform = str(platform or "").strip().lower()
        if not product_id or platform not in PLATFORMS:
            raise ValueError("导入草稿缺少有效的商品 ID 或平台。")
        product = self._db.load_product_model(product_id)
        if not product:
            raise ValueError("导入草稿关联的宿主商品不存在。")
        reject_retired_draft_schema_fields(draft_data)
        draft = deepcopy(draft_data)
        draft["product_id"] = product_id
        draft["source_product_id"] = product_id
        draft["platform"] = platform
        draft["draft_id"] = str(draft.get("draft_id") or "").strip() or new_draft_id()
        validate_draft_facts(draft)

        product_for_status = deepcopy(product)
        product_for_status.pop("publish_preview", None)
        product_drafts = (
            deepcopy(product_for_status.get("drafts"))
            if isinstance(product_for_status.get("drafts"), dict)
            else {}
        )
        product_drafts[platform] = draft
        product_for_status["drafts"] = product_drafts
        draft["status"] = self.draft_workflow_status(product_for_status, platform)

        saved_draft_id = self._db.upsert_draft_model(product_id, platform, draft)
        return self._db.load_draft_model(saved_draft_id)

    @product_mutation("draft")
    def update_draft_sku_selection(
        self,
        draft_id: str,
        selected_sku_ids: list[str],
        *,
        expected_draft_updated_at: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """在商品锁内更新一份草稿的勾选，保留所有 SKU 内容和共享商品事实。"""
        existing = self._db.load_draft_model(draft_id)
        if not existing:
            return {}, {"error": "草稿不存在", "error_code": "DRAFT_NOT_FOUND"}, 404
        if (
            expected_draft_updated_at is not None
            and str(existing.get("updated_at") or "") != expected_draft_updated_at
        ):
            return {}, {
                "error": "草稿已更新，请重新读取后核对勾选。",
                "error_code": "DRAFT_CHANGED",
            }, 409
        selected = set(selected_sku_ids)
        if len(selected) != len(selected_sku_ids):
            return {}, {"error": "SKU ID 不得重复", "error_code": "DRAFT_SKU_SELECTION_INVALID"}, 400
        rows = deepcopy(existing.get("sku_items", []))
        product = self._db.load_product_model(existing["product_id"], include_drafts=False)
        facts = {row["id"]: row for row in product.get("sku_items", [])}
        row_ids = {row["sku_id"] for row in rows}
        missing_active = [
            sku_id for sku_id in selected_sku_ids
            if sku_id not in row_ids and sku_id in facts and facts[sku_id].get("active", True)
        ]
        for sku_id in missing_active:
            rows.append({
                "sku_id": sku_id,
                "selected": True,
                "stock": str(facts[sku_id].get("supplier_stock") or ""),
            })
            row_ids.add(sku_id)
        invalid = sorted(
            (selected - row_ids)
            | {
                sku_id for sku_id in selected
                if sku_id not in facts or not facts[sku_id].get("active", True)
            }
        )
        if invalid:
            return {}, {
                "error": "只能勾选当前草稿中存在且启用的 SKU：" + "、".join(invalid),
                "error_code": "DRAFT_SKU_SELECTION_INVALID",
            }, 400
        changed = bool(missing_active) or any(
            bool(row.get("selected")) != (row["sku_id"] in selected)
            for row in rows
        )
        if not changed:
            existing_cov = evaluate_copy_coverage(
                product,
                existing,
                platform=str(existing.get("platform") or ""),
            )
            return {
                "changed": False,
                "updated_at": str(existing.get("updated_at") or ""),
                "copy_invalidated": bool(existing_cov["blocking"]),
                "copy_coverage_summary": str(existing_cov["summary"]),
                "invalidated_items": ["copy"] if existing_cov["blocking"] else [],
            }, None, 200
        for row in rows:
            row["selected"] = row["sku_id"] in selected
        # 复用编辑器保存的归一化和预检失效规则，不在能力层读改写整份草稿。
        saved_result, error, status = self.save_draft_content(
            {
                "draft_id": draft_id,
                "updated_at": str(existing.get("updated_at") or ""),
                "sku_items": rows,
            },
            include_product_drafts=False,
        )
        saved_draft = saved_result.get("draft") if isinstance(saved_result, dict) else None
        updated_at = str((saved_draft or {}).get("updated_at") or "")
        invalidated_items: list[str] = []
        copy_invalidated = False
        copy_coverage_summary = ""
        if error is None and isinstance(saved_draft, dict):
            cov = evaluate_copy_coverage(
                product,
                saved_draft,
                platform=str(saved_draft.get("platform") or ""),
            )
            copy_invalidated = bool(cov["blocking"])
            copy_coverage_summary = str(cov["summary"])
            if copy_invalidated:
                invalidated_items.append("copy")
            if existing.get("last_precheck") and not saved_draft.get("last_precheck"):
                invalidated_items.append("precheck")
            if any(
                row.get("selected") and not (row.get("pricing") or {}).get("applied")
                for row in saved_draft.get("sku_items") or []
                if isinstance(row, dict)
            ):
                invalidated_items.append("pricing")
        return {
            "changed": error is None,
            "updated_at": updated_at,
            "copy_invalidated": copy_invalidated,
            "copy_coverage_summary": copy_coverage_summary,
            "invalidated_items": invalidated_items,
        }, error, status

    @product_mutation("product")
    def update_product_sku_facts(
        self, payload: dict[str, Any], *,
        confirmed_estimates: dict[str, dict[str, ConfirmedEdgeEstimate]] | None = None,
        image_readings: ImageReadings | None = None,
        package_labels: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        request = ProductSkuFactsUpdateRequest.model_validate(payload)
        product = self.load_product_from_index(request.product_id, include_drafts=False)
        if product.get("product_id") != request.product_id:
            raise ValueError("商品不存在。")
        if product.get("updated_at") != request.expected_updated_at:
            raise ValueError("商品资料已更新，请重新读取后修改。")
        rows = {row["id"]: row for row in product.get("sku_items", [])}
        if any(change.sku_id not in rows for change in request.changes):
            raise ValueError("指定 SKU 不属于当前商品。")
        ocr_rows = {}
        ocr_scope = {
            change.sku_id: change.dimension_source.kind for change in request.changes
            if change.dimension_source and (
                change.dimension_source.kind in ("ocr", "group", "reference")
                or change.dimension_source.asset_id != rows[change.sku_id].get("image_asset_id")
            )
        }
        if self._ocr_rows_loader and ocr_scope:
            # 同组推断需要排查本次提交之外的冲突。其余来源只复核涉及的 SKU，仍以完整原图库核对绑定。
            evidence_product = product
            if "group" not in ocr_scope.values():
                evidence_product = {**product, "sku_items": [rows[sid] for sid in ocr_scope]}
            ocr_rows = {item["sku_id"]: item for item in self._ocr_rows_loader(evidence_product)}
        use_labels = any(change.package_image_asset_id for change in request.changes)
        if use_labels and any(change.name is not None or change.options is not None for change in request.changes):
            raise ValueError("变更规格后请重新核对包装图，不能同时应用旧规格图片。")
        spec_assets = product_spec_assets(product) if use_labels or "image" in ocr_scope.values() else set()
        sources = dimension_source_updates(
            rows, request.changes, image_readings, ocr_rows,
            spec_assets=spec_assets,
        )
        changed = 0
        estimate_updates = {}
        for change in request.changes:
            row = rows[change.sku_id]
            before = deepcopy(row)
            patch = change.model_dump(exclude_unset=True, exclude={"sku_id", "dimension_source", "package_image_asset_id"})
            estimates = (confirmed_estimates or {}).get(change.sku_id, {})
            if aid := change.package_image_asset_id:
                if is_bundle_sku(row) or (aid != row.get("image_asset_id") and aid not in spec_assets):
                    raise ValueError(f"{change.sku_id} 的包装原图与当前 SKU 关联不符。")
                estimates = image_package_estimates(row, aid, (package_labels or {}).get(aid, ""))
                if estimates:
                    patch.setdefault("package_dimensions", {}).update(
                        {edge: estimate["suggested"] for edge, estimate in estimates.items()}
                    )
            if is_bundle_sku(row) and "cost_cny" in patch:
                raise ValueError("组合 SKU 的采购成本由子 SKU 自动求和派生，请修改子 SKU 成本。")
            for key, value in patch.items():
                if key == "package_dimensions":
                    row[key] = {**row.get(key, {}), **{field: str(v) for field, v in value.items()}}
                    if is_bundle_sku(row) and "weight_kg" in value:
                        row["weight_override"] = True
                    # 明确提供的事实可以取代同值的估算。
                    origins = dict(row.get("package_estimates") or {})
                    for field in value:
                        origins.pop(field, None)
                    origins.update(estimates)
                    if origins or row.get("package_estimates"):
                        row["package_estimates"] = origins
                        estimate_updates[change.sku_id] = origins
                elif key == "rigid_capacity_ml":
                    if value is None:
                        row.pop(key, None)
                    else:
                        row[key] = value
                elif key == "product_dimensions":
                    row[key] = {**row.get(key, {}), **{field: str(v) for field, v in value.items()}}
                    if sources[change.sku_id] or row.get("product_dimension_sources"):
                        row["product_dimension_sources"] = sources[change.sku_id]
                else:
                    row[key] = value if key in {"battery", "liquid", "options"} else str(value)
            if change.package_dimensions and change.package_dimensions.weight_kg is not None:
                if error := gross_weight_error(row, change.package_dimensions.weight_kg):
                    raise ValueError(f"{change.sku_id} {error}")
            changed += row != before
        saved = (
            self.save_product_profile(
                product, estimate_updates=estimate_updates, source_updates=sources, include_drafts=False
            )
            if changed
            else product
        )
        derived_packages: dict[str, dict[str, Any]] = {}
        saved_rows = {row["id"]: row for row in saved.get("sku_items", []) if isinstance(row, dict)}
        warnings = {}
        labeled_packages = {}
        for change in request.changes:
            if not change.model_fields_set.intersection({
                "product_dimensions", "package_dimensions", "package_mode", "packaging_profile",
                "rigid_capacity_ml", "package_image_asset_id",
            }):
                continue
            row = saved_rows[change.sku_id]
            if change.package_image_asset_id:
                labeled_packages[change.sku_id] = {edge: float(row["package_dimensions"][edge]) for edge in EDGE_FIELDS}
            if issues := package_warnings(saved, row):
                warnings[change.sku_id] = issues
        if len(request.changes) <= 50:
            from erp_web.product_model.package_facts import PACKAGE_FIELDS, package_field_state

            for change in request.changes:
                srow = saved_rows.get(change.sku_id)
                if not srow:
                    continue
                est_map = srow.get("package_estimates") if isinstance(srow.get("package_estimates"), dict) else {}
                derived_dims = {
                    field: {
                        "low": est_map[field]["low"],
                        "suggested": est_map[field]["suggested"],
                        "high": est_map[field]["high"],
                    }
                    for field in PACKAGE_FIELDS
                    if package_field_state(srow, field) == "derived" and isinstance(est_map.get(field), dict)
                }
                if derived_dims:
                    derived_packages[change.sku_id] = {
                        "packaging_profile": str(srow.get("packaging_profile") or "auto"),
                        "package_mode": srow["package_mode"],
                        "dimensions": derived_dims,
                    }
        return {
            "product_id": request.product_id,
            "changed_count": changed,
            "updated_at": saved["updated_at"],
            "sku_ids": [item.sku_id for item in request.changes],
            "derived_packages": derived_packages,
            "labeled_packages": labeled_packages,
            "package_warnings": warnings,
        }

    @product_mutation("product")
    def confirm_sku_package_measured(self, payload: dict[str, Any]) -> dict[str, Any]:
        """在商品锁内清除指定 SKU 与字段的估算标记，将其锁定为实测包装值（不改动数值本身）。"""
        from erp_web.product_model.package_facts import PACKAGE_FIELDS

        product_id = str(payload.get("product_id") or "").strip()
        expected_updated_at = str(payload.get("expected_updated_at") or "").strip()
        raw_sku_ids = payload.get("sku_ids")
        if not product_id or not expected_updated_at:
            raise ValueError("缺少 product_id 或 expected_updated_at。")
        if not isinstance(raw_sku_ids, list) or not raw_sku_ids:
            raise ValueError("请指定需要确认为实测的 SKU ID 列表。")
        sku_ids = list(dict.fromkeys(str(item or "").strip() for item in raw_sku_ids if str(item or "").strip()))
        if not sku_ids:
            raise ValueError("请指定需要确认为实测的 SKU ID 列表。")
        raw_fields = payload.get("fields")
        if raw_fields is None:
            fields = list(PACKAGE_FIELDS)
        else:
            if not isinstance(raw_fields, list) or not raw_fields:
                raise ValueError("fields 必须是非空字段数组。")
            fields = list(dict.fromkeys(str(item or "").strip() for item in raw_fields))
            invalid = [item for item in fields if item not in PACKAGE_FIELDS]
            if invalid:
                raise ValueError("包含不支持的包装字段：" + "、".join(invalid))

        product = self.load_product_from_index(product_id, include_drafts=False)
        if product.get("product_id") != product_id:
            raise ValueError("商品不存在。")
        if product.get("updated_at") != expected_updated_at:
            raise ValueError("商品资料已更新，请刷新后重试。")
        rows = {row["id"]: row for row in product.get("sku_items", [])}
        missing = [sid for sid in sku_ids if sid not in rows]
        if missing:
            raise ValueError("指定 SKU 不属于当前商品：" + "、".join(missing[:5]))

        changed = 0
        confirmed_count = 0
        estimate_updates: dict[str, dict[str, ConfirmedEdgeEstimate]] = {}
        for sid in sku_ids:
            row = rows[sid]
            dims = row.get("package_dimensions") if isinstance(row.get("package_dimensions"), dict) else {}
            origins = dict(row.get("package_estimates") or {})
            row_changed = False
            for field in fields:
                if field in origins and positive_measurement(dims.get(field)) is not None:
                    origins.pop(field, None)
                    row_changed = True
                    confirmed_count += 1
                    if is_bundle_sku(row) and field == "weight_kg":
                        row["weight_override"] = True
            if row_changed:
                changed += 1
                if origins:
                    row["package_estimates"] = origins
                else:
                    row.pop("package_estimates", None)
                estimate_updates[sid] = origins

        saved = (
            self.save_product_profile(
                product, estimate_updates=estimate_updates, include_drafts=False
            )
            if changed
            else product
        )
        return {
            "product_id": product_id,
            "updated_at": saved["updated_at"],
            "changed_count": changed,
            "confirmed_field_count": confirmed_count,
            "sku_ids": sku_ids,
            "product": saved,
        }

    def _save_draft_bundle_items(
        self,
        *,
        draft_id: str,
        expected_product_updated_at: str,
        expected_draft_updated_at: str,
        items: list[BundleSkuSaveItem],
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """单次商品锁内批量新建/修改组合 SKU，并原子同步到当前草稿（不覆盖草稿其他字段）。"""
        existing_draft = self._db.load_draft_model(draft_id)
        if not existing_draft:
            return {}, {"ok": False, "error": "草稿不存在", "error_code": "DRAFT_NOT_FOUND"}, 404
        product_id = str(existing_draft.get("source_product_id") or existing_draft.get("product_id") or "").strip()
        product = self.load_product_from_index(product_id, include_drafts=False)
        if product.get("product_id") != product_id:
            return {}, {"ok": False, "error": "商品不存在", "error_code": "PRODUCT_NOT_FOUND"}, 404
        if str(product.get("updated_at") or "") != expected_product_updated_at:
            return {}, {"ok": False, "error": "商品资料已更新，请刷新后重试。", "error_code": "PRODUCT_CHANGED"}, 409
        if str(existing_draft.get("updated_at") or "") != expected_draft_updated_at:
            return {}, {"ok": False, "error": "草稿已更新，请刷新后重试。", "error_code": "DRAFT_CHANGED"}, 409

        sku_items = deepcopy(product.get("sku_items") or [])
        by_id = {str(row.get("id") or "").strip(): row for row in sku_items if isinstance(row, dict)}
        pool_asset_ids = {
            str(asset.get("id") or "").strip()
            for asset in ((product.get("source") or {}).get("image_pool") or [])
            if isinstance(asset, dict) and str(asset.get("id") or "").strip()
        }
        before_pricing_map = {
            str(row.get("sku_id") or "").strip(): bool((row.get("pricing") or {}).get("applied"))
            for row in (existing_draft.get("sku_items") or [])
            if isinstance(row, dict) and str(row.get("sku_id") or "").strip()
        }
        published_ids: set[str] | None = None
        preserve_bundle_edges: set[str] = set()
        pending_meta: list[dict[str, Any]] = []
        batch_component_sigs: list[list[dict[str, Any]]] = []

        for item in items:
            components = [{"sku_id": comp.sku_id, "quantity": comp.quantity} for comp in item.bundle_components]
            if any(bundle_components_equal(prev, components) for prev in batch_component_sigs):
                return {}, {
                    "ok": False,
                    "error": "同一批次包含构成完全相同的重复组合 SKU。",
                    "error_code": "BUNDLE_SKU_INVALID",
                }, 400
            batch_component_sigs.append(components)
            target_sku_id = str(item.sku_id or "").strip()
            created = not target_sku_id
            reused = False
            dimensions_cleared = False
            explicit_edges_set = bool(
                item.package_dimensions
                and any(
                    field in item.package_dimensions.model_fields_set
                    for field in ("length_cm", "width_cm", "height_cm")
                )
            )
            explicit_weight = (
                item.weight_kg
                if item.weight_kg is not None
                else (item.package_dimensions.weight_kg if item.package_dimensions else None)
            )
            cleaned_image_asset_id: str | None = None
            if item.image_asset_id is not None:
                cleaned_image_asset_id = str(item.image_asset_id).strip()
                if cleaned_image_asset_id and cleaned_image_asset_id not in pool_asset_ids:
                    return {}, {
                        "ok": False,
                        "error": f"指定的图片资产不存在于当前商品图片池：{cleaned_image_asset_id}",
                        "error_code": "BUNDLE_SKU_INVALID",
                    }, 400

            if created:
                matches = [
                    existing_row
                    for existing_row in sku_items
                    if isinstance(existing_row, dict)
                    and is_bundle_sku(existing_row)
                    and bundle_components_equal(existing_row.get("bundle_components"), components)
                ]
                matched = next(
                    (existing_row for existing_row in matches if existing_row.get("active", True)),
                    matches[0] if matches else None,
                )
                if matched is not None:
                    target_sku_id = str(matched.get("id") or "").strip()
                    created = False
                    reused = True

            if created:
                target_sku_id = uuid.uuid4().hex
                dims = {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": ""}
                if item.package_dimensions:
                    for field, val in item.package_dimensions.model_dump(exclude_unset=True).items():
                        dims[field] = str(val)
                if item.weight_override and explicit_weight is not None:
                    dims["weight_kg"] = str(explicit_weight)
                new_row: dict[str, Any] = {
                    "id": target_sku_id,
                    "source_sku_id": "",
                    "source_offer_id": "",
                    "source_spec_id": "",
                    "name": item.name,
                    "options": {str(k).strip(): str(v).strip() for k, v in item.options.items() if str(k).strip()},
                    "cost_cny": "",
                    "supplier_stock": "",
                    "image_asset_id": cleaned_image_asset_id or "",
                    "barcode": str(item.barcode or "").strip(),
                    "package_dimensions": dims,
                    "battery": False,
                    "liquid": False,
                    "active": item.active,
                    "source_snapshot": {},
                    "bundle_components": components,
                }
                if item.weight_override:
                    new_row["weight_override"] = True
                sku_items.append(new_row)
                by_id[target_sku_id] = new_row
            else:
                row = by_id.get(target_sku_id)
                if not row:
                    return {}, {"ok": False, "error": "指定的组合 SKU 不存在。", "error_code": "SKU_NOT_FOUND"}, 404
                if not is_bundle_sku(row):
                    return {}, {"ok": False, "error": "不能将普通单品 SKU 改为组合 SKU，请新建组合 SKU。", "error_code": "BUNDLE_SKU_INVALID"}, 400
                components_changed = not bundle_components_equal(row.get("bundle_components"), components)
                if components_changed:
                    if published_ids is None:
                        published_ids = self._db.published_sku_ids_for_product(product_id)
                    if target_sku_id in published_ids:
                        return {}, {
                            "ok": False,
                            "error": "该组合 SKU 已有平台发布记录，禁止修改包含的子 SKU，请停用后新建。",
                            "error_code": "BUNDLE_SKU_PUBLISHED_LOCKED",
                        }, 409
                if reused:
                    if published_ids is None:
                        published_ids = self._db.published_sku_ids_for_product(product_id)
                    is_published = target_sku_id in published_ids
                    if not is_published:
                        row["name"] = item.name or str(row.get("name") or "")
                        if item.options:
                            row["options"] = {str(k).strip(): str(v).strip() for k, v in item.options.items() if str(k).strip()}
                        if item.barcode is not None:
                            row["barcode"] = str(item.barcode).strip()
                        if cleaned_image_asset_id is not None:
                            row["image_asset_id"] = cleaned_image_asset_id
                        if item.package_dimensions:
                            dims = dict(row.get("package_dimensions") or {})
                            for field, val in item.package_dimensions.model_dump(exclude_unset=True).items():
                                dims[field] = str(val)
                            row["package_dimensions"] = dims
                        if item.weight_override and explicit_weight is not None:
                            dims = dict(row.get("package_dimensions") or {})
                            row["weight_override"] = True
                            dims["weight_kg"] = str(explicit_weight)
                            row["package_dimensions"] = dims
                    row["active"] = item.active
                else:
                    row["name"] = item.name
                    row["options"] = {str(k).strip(): str(v).strip() for k, v in item.options.items() if str(k).strip()}
                    row["bundle_components"] = components
                    row["active"] = item.active
                    if item.barcode is not None:
                        row["barcode"] = str(item.barcode).strip()
                    if cleaned_image_asset_id is not None:
                        row["image_asset_id"] = cleaned_image_asset_id
                    if components_changed and not explicit_edges_set:
                        dimensions_cleared = clear_bundle_edge_dimensions(row)
                    dims = dict(row.get("package_dimensions") or {})
                    if item.package_dimensions:
                        for field, val in item.package_dimensions.model_dump(exclude_unset=True).items():
                            dims[field] = str(val)
                    if item.weight_override and explicit_weight is not None:
                        row["weight_override"] = True
                        dims["weight_kg"] = str(explicit_weight)
                    else:
                        row.pop("weight_override", None)
                        dims["weight_kg"] = ""
                    row["package_dimensions"] = dims

            if explicit_edges_set:
                preserve_bundle_edges.add(target_sku_id)
            pending_meta.append({
                "sku_id": target_sku_id,
                "created": created,
                "reused": reused,
                "dimensions_cleared": dimensions_cleared,
                "before_pricing_applied": before_pricing_map.get(target_sku_id, False),
                "desired_selected": bool(item.selected and item.active),
                "stock": item.stock,
            })

        product_patch = {
            "product_id": product_id,
            "updated_at": product["updated_at"],
            "sku_items": sku_items,
        }
        try:
            saved_product = self.save_product_profile(
                product_patch,
                preserve_bundle_edges=preserve_bundle_edges or None,
                include_drafts=False,
            )
        except ValueError as exc:
            message = str(exc)
            code = "BUNDLE_SKU_PUBLISHED_LOCKED" if "已有平台发布记录" in message else "BUNDLE_SKU_INVALID"
            status_code = 409 if code == "BUNDLE_SKU_PUBLISHED_LOCKED" else 400
            return {}, {"ok": False, "error": message, "error_code": code}, status_code

        saved_facts_by_id = {
            str(item.get("id") or ""): item
            for item in (saved_product.get("sku_items") or [])
            if isinstance(item, dict)
        }
        refreshed_draft = self._db.load_draft_model(draft_id)
        draft_rows = deepcopy(refreshed_draft.get("sku_items") or [])
        draft_row_by_id = {
            str(item.get("sku_id") or ""): item
            for item in draft_rows
            if isinstance(item, dict)
        }
        for meta in pending_meta:
            target_sku_id = meta["sku_id"]
            saved_fact = saved_facts_by_id.get(target_sku_id, {})
            existing_row = draft_row_by_id.get(target_sku_id)
            if existing_row is None:
                new_draft_row = {
                    "sku_id": target_sku_id,
                    "selected": meta["desired_selected"],
                    "stock": (
                        str(meta["stock"])
                        if meta["stock"] is not None
                        else str(saved_fact.get("supplier_stock") or "")
                    ),
                }
                draft_rows.append(new_draft_row)
                draft_row_by_id[target_sku_id] = new_draft_row
            else:
                existing_row["selected"] = meta["desired_selected"]
                if meta["stock"] is not None:
                    existing_row["stock"] = str(meta["stock"])
                elif not str(existing_row.get("stock") or "").strip():
                    existing_row["stock"] = str(saved_fact.get("supplier_stock") or "")

        saved_draft_result, err, err_status = self.save_draft_content(
            {
                "draft_id": draft_id,
                "updated_at": str(refreshed_draft.get("updated_at") or ""),
                "sku_items": draft_rows,
            },
            include_product_drafts=False,
        )
        if err is not None:
            return {}, err, err_status

        saved_draft = saved_draft_result["draft"]
        saved_draft_rows_by_id = {
            str(item.get("sku_id") or ""): item
            for item in (saved_draft.get("sku_items") or [])
            if isinstance(item, dict)
        }
        result_items: list[dict[str, Any]] = []
        created_count = 0
        updated_count = 0
        for meta in pending_meta:
            target_sku_id = meta["sku_id"]
            saved_fact = saved_facts_by_id.get(target_sku_id, {})
            saved_draft_row = saved_draft_rows_by_id.get(target_sku_id, {})
            after_pricing_applied = bool((saved_draft_row.get("pricing") or {}).get("applied"))
            if meta["created"]:
                created_count += 1
            else:
                updated_count += 1
            result_items.append({
                "sku_id": target_sku_id,
                "sku": str(saved_draft_row.get("sku") or ""),
                "name": str(saved_fact.get("name") or ""),
                "cost_cny": str(saved_fact.get("cost_cny") or ""),
                "weight_kg": str((saved_fact.get("package_dimensions") or {}).get("weight_kg") or ""),
                "total_units": bundle_total_units(saved_fact),
                "created": meta["created"],
                "reused": meta["reused"],
                "dimensions_cleared": meta["dimensions_cleared"],
                "pricing_invalidated": meta["before_pricing_applied"] and not after_pricing_applied,
                "active": bool(saved_fact.get("active", True)),
                "selected": bool(saved_draft_row.get("selected")),
                "draft_sku_row": saved_draft_row,
            })

        copy_cov = evaluate_copy_coverage(
            saved_product,
            saved_draft,
            platform=str(saved_draft.get("platform") or ""),
        )
        copy_invalidated = bool(copy_cov["blocking"])
        copy_coverage_summary = str(copy_cov["summary"])
        invalidated_items: list[str] = []
        if copy_invalidated:
            invalidated_items.append("copy")
        if any(item["dimensions_cleared"] for item in result_items):
            invalidated_items.append("dimensions")
        if any(
            item["pricing_invalidated"]
            or (item["selected"] and not (item["draft_sku_row"].get("pricing") or {}).get("applied"))
            for item in result_items
        ):
            invalidated_items.append("pricing")
        if refreshed_draft.get("last_precheck") and not saved_draft.get("last_precheck"):
            invalidated_items.append("precheck")

        return {
            "ok": True,
            "product_id": product_id,
            "draft_id": draft_id,
            "product_updated_at": str(saved_product.get("updated_at") or ""),
            "draft_updated_at": str(saved_draft.get("updated_at") or ""),
            "saved_count": len(result_items),
            "created_count": created_count,
            "updated_count": updated_count,
            "items": result_items,
            "sku_items": saved_product.get("sku_items") or [],
            "draft_validation_errors": saved_draft.get("validation_errors") or [],
            "copy_invalidated": copy_invalidated,
            "copy_coverage_summary": copy_coverage_summary,
            "invalidated_items": invalidated_items,
        }, None, 200

    @product_mutation("draft")
    def delete_draft_bundle_skus(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """单次商品锁内删除未发布、未被其他草稿勾选引用的组合 SKU（禁止删除原子 SKU）。"""
        try:
            request = DraftBundleSkuDeleteRequest.model_validate(payload)
        except ValidationError as exc:
            msg = "; ".join(str(err.get("msg") or "参数无效") for err in exc.errors())
            return {}, {"ok": False, "error": msg, "error_code": "BUNDLE_SKU_DELETE_INVALID"}, 400
        existing_draft = self._db.load_draft_model(request.draft_id)
        if not existing_draft:
            return {}, {"ok": False, "error": "草稿不存在", "error_code": "DRAFT_NOT_FOUND"}, 404
        product_id = str(existing_draft.get("source_product_id") or existing_draft.get("product_id") or "").strip()
        product = self.load_product_from_index(product_id, include_drafts=True)
        if product.get("product_id") != product_id:
            return {}, {"ok": False, "error": "商品不存在", "error_code": "PRODUCT_NOT_FOUND"}, 404
        if str(product.get("updated_at") or "") != request.expected_product_updated_at:
            return {}, {"ok": False, "error": "商品资料已更新，请刷新后重试。", "error_code": "PRODUCT_CHANGED"}, 409
        if str(existing_draft.get("updated_at") or "") != request.expected_draft_updated_at:
            return {}, {"ok": False, "error": "草稿已更新，请刷新后重试。", "error_code": "DRAFT_CHANGED"}, 409

        sku_items = deepcopy(product.get("sku_items") or [])
        by_id = {str(row.get("id") or "").strip(): row for row in sku_items if isinstance(row, dict)}
        target_ids = list(request.sku_ids)
        missing = [sid for sid in target_ids if sid not in by_id]
        if missing:
            return {}, {
                "ok": False,
                "error": "指定的组合 SKU 不存在：" + "、".join(missing),
                "error_code": "SKU_NOT_FOUND",
            }, 404
        non_bundle = [sid for sid in target_ids if not is_bundle_sku(by_id[sid])]
        if non_bundle:
            return {}, {
                "ok": False,
                "error": "禁止删除原始/原子 SKU，仅支持删除未发布且无引用的组合 SKU：" + "、".join(non_bundle),
                "error_code": "BUNDLE_SKU_DELETE_FORBIDDEN",
            }, 400
        published_ids = self._db.published_sku_ids_for_product(product_id)
        blocked_published = [sid for sid in target_ids if sid in published_ids]
        if blocked_published:
            return {}, {
                "ok": False,
                "error": "以下组合 SKU 已有平台发布或待确认记录，不能删除：" + "、".join(blocked_published),
                "error_code": "BUNDLE_SKU_PUBLISHED_LOCKED",
            }, 409

        referenced: list[str] = []
        target_set = set(target_ids)
        for other_summary in self._db.iter_draft_records(scope="all"):
            if str(other_summary.get("product_id") or "").strip() != product_id:
                continue
            other_id = str(other_summary.get("draft_id") or "").strip()
            if not other_id or other_id == request.draft_id:
                continue
            other_draft = self._db.load_draft_model(other_id)
            if not other_draft:
                continue
            for row in other_draft.get("sku_items") or []:
                if not isinstance(row, dict):
                    continue
                sid = str(row.get("sku_id") or "").strip()
                if sid not in target_set:
                    continue
                pubs = row.get("publications")
                has_pubs = isinstance(pubs, dict) and any(bool(v) for v in pubs.values())
                if row.get("selected") is True or has_pubs:
                    if sid not in referenced:
                        referenced.append(sid)
        if referenced:
            return {}, {
                "ok": False,
                "error": "以下组合 SKU 已被其他草稿勾选或引用，不能从商品主档删除，请在当前草稿取消勾选即可：" + "、".join(referenced),
                "error_code": "BUNDLE_SKU_REFERENCED_BY_OTHER_DRAFT",
            }, 409

        remaining = [
            row for row in sku_items
            if str((row or {}).get("id") or "").strip() not in target_set
        ]
        try:
            saved_product = self.save_product_profile(
                {
                    "product_id": product_id,
                    "updated_at": product["updated_at"],
                    "sku_items": remaining,
                },
                include_drafts=False,
            )
        except ValueError as exc:
            message = str(exc)
            code = "BUNDLE_SKU_PUBLISHED_LOCKED" if "已有平台发布" in message else "BUNDLE_SKU_DELETE_INVALID"
            status_code = 409 if code == "BUNDLE_SKU_PUBLISHED_LOCKED" else 400
            return {}, {"ok": False, "error": message, "error_code": code}, status_code

        reloaded_draft = self._db.load_draft_model(request.draft_id) or {}
        return {
            "ok": True,
            "product_id": product_id,
            "draft_id": request.draft_id,
            "deleted_count": len(target_ids),
            "deleted_sku_ids": tuple(target_ids),
            "product_updated_at": str(saved_product.get("updated_at") or ""),
            "draft_updated_at": str(reloaded_draft.get("updated_at") or ""),
        }, None, 200

    @product_mutation("draft")
    def save_draft_bundle_skus(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """单次商品锁内批量新建或修改同商品组合 SKU，并一次性原子同步到当前草稿。"""
        try:
            request = DraftBundleSkuBatchSaveRequest.model_validate(payload)
        except ValidationError as exc:
            msg = "; ".join(str(err.get("msg") or "参数无效") for err in exc.errors())
            return {}, {"ok": False, "error": msg, "error_code": "BUNDLE_SKU_INVALID"}, 400
        return self._save_draft_bundle_items(
            draft_id=request.draft_id,
            expected_product_updated_at=request.expected_product_updated_at,
            expected_draft_updated_at=request.expected_draft_updated_at,
            items=request.items,
        )

    @product_mutation("draft")
    def save_draft_bundle_sku(
        self, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """在商品锁内新建或修改同商品组合 SKU，并原子同步到当前草稿（不覆盖草稿其他字段）。"""
        try:
            request = DraftBundleSkuSaveRequest.model_validate(payload)
        except ValidationError as exc:
            msg = "; ".join(str(err.get("msg") or "参数无效") for err in exc.errors())
            return {}, {"ok": False, "error": msg, "error_code": "BUNDLE_SKU_INVALID"}, 400
        batch_result, error, status = self._save_draft_bundle_items(
            draft_id=request.draft_id,
            expected_product_updated_at=request.expected_product_updated_at,
            expected_draft_updated_at=request.expected_draft_updated_at,
            items=[request],
        )
        if error is not None:
            return {}, error, status
        item = batch_result["items"][0]
        return {
            "ok": True,
            "product_id": batch_result["product_id"],
            "draft_id": batch_result["draft_id"],
            "sku_id": item["sku_id"],
            "sku": item["sku"],
            "product_updated_at": batch_result["product_updated_at"],
            "draft_updated_at": batch_result["draft_updated_at"],
            "cost_cny": item["cost_cny"],
            "weight_kg": item["weight_kg"],
            "total_units": item["total_units"],
            "created": item["created"],
            "dimensions_cleared": item["dimensions_cleared"],
            "pricing_invalidated": item["pricing_invalidated"],
            "active": item["active"],
            "selected": item["selected"],
            "copy_invalidated": batch_result["copy_invalidated"],
            "copy_coverage_summary": batch_result["copy_coverage_summary"],
            "invalidated_items": batch_result["invalidated_items"],
            "sku_items": batch_result["sku_items"],
            "draft_sku_row": item["draft_sku_row"],
            "draft_validation_errors": batch_result["draft_validation_errors"],
        }, None, 200

    def save_draft_detail(
        self,
        draft_payload: dict[str, Any],
        *,
        user_image_edit: bool = False,
        image_preparation: dict[str, str] | None = None,
        reset_image_state: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        result, error, status = self.save_draft_content(
            draft_payload,
            user_image_edit=user_image_edit,
            image_preparation=image_preparation,
            reset_image_state=reset_image_state,
        )
        if error is not None:
            return result, error, status
        return self._draft_detail_response(result), None, status

    @product_mutation("product")
    def save_draft_content(
        self, draft_payload: dict[str, Any],
        *, calculated_pricing: dict[str, Any] | None = None,
        user_image_edit: bool = False, image_preparation: dict[str, str] | None = None,
        reset_image_state: bool = False,
        include_product_drafts: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """草稿保存唯一实现；保留互斥、版本检查和发布状态失效规则。"""
        incoming_payload = dict(draft_payload)
        confirm_copy_coverage = bool(
            incoming_payload.pop("confirm_copy_coverage", False)
            or incoming_payload.pop("confirmCopyCoverage", False)
        )
        draft_payload = incoming_payload
        draft_id = str(
            draft_payload.get("draft_id") or draft_payload.get("draftId") or ""
        ).strip()
        if not draft_id:
            return {}, {"ok": False, "error": "draft_id 不能为空"}, 400
        try:
            reject_retired_draft_schema_fields(draft_payload)
        except RetiredCategorySchemaFieldError as exc:
            return (
                {},
                {
                    "ok": False,
                    "error": str(exc),
                    "error_code": exc.code,
                    "draft_id": draft_id,
                },
                400,
            )
        retired_fields = {"stock", "sku", "upc", "package_dimensions", "packageDimensions", "publication"}.intersection(draft_payload)
        if retired_fields:
            return {}, {"ok": False, "error_code": "RETIRED_DRAFT_SALES_FIELDS",
                        "error": "销售资料已由 SKU 接管，请在 SKU 中修改：" + "、".join(sorted(retired_fields))}, 400
        try:
            validate_draft_facts(draft_payload)
        except ValueError as exc:
            return {}, {"ok": False, "error_code": "PRODUCT_FACTS_READ_ONLY", "error": str(exc)}, 400
        existing = self._db.load_draft_model(draft_id)
        if not existing:
            return {}, {"ok": False, "error": "草稿不存在", "draft_id": draft_id}, 404
        if self._image_draft_guard:
            image_changes = ("images" in draft_payload and normalize_draft_image_refs(draft_payload["images"])
                             != normalize_draft_image_refs(existing.get("images")))
            if "sku_items" in draft_payload:
                def image_overrides(value):
                    return {row["sku_id"]: row.get("overrides", {}).get("image_asset_id")
                            for row in value.get("sku_items", [])}
                image_changes = image_changes or image_overrides(draft_payload) != image_overrides(existing)
            if image_changes:
                self._image_draft_guard(draft_id)
        if draft_payload.get("updated_at") and draft_payload[
            "updated_at"
        ] != existing.get("updated_at"):
            return (
                {},
                {
                    "ok": False,
                    "error_code": "DRAFT_CHANGED",
                    "error": "草稿已被其他操作更新，请重新读取后应用本次补丁。",
                    "draft_id": draft_id,
                },
                409,
            )
        product_id = str(existing.get("product_id") or "").strip()
        source_product_id = str(existing.get("source_product_id") or product_id).strip()
        existing_platform = str(existing.get("platform") or "").strip().lower()
        raw_targets = (
            draft_payload.get("target_sites")
            if isinstance(draft_payload.get("target_sites"), list)
            else draft_payload.get("targetSites")
        )
        incoming_validation_errors_provided = any(
            key in draft_payload for key in ("validation_errors", "validationErrors")
        )
        incoming_target_validation_errors_provided: set[tuple[str, str]] = set()
        targets: list[dict[str, Any]] = []
        for raw_target in raw_targets if isinstance(raw_targets, list) else []:
            target = raw_target if isinstance(raw_target, dict) else {}
            target_platform = str(target.get("platform") or "").strip().lower()
            selected_site = marketplace_site(
                target_platform, str(target.get("site") or target.get("site_id") or "")
            )
            if target_platform not in PLATFORMS or not selected_site.get("code"):
                continue
            if not any(
                item["platform"] == target_platform
                and item["site"] == selected_site["code"]
                for item in targets
            ):
                normalized_target = _normalized_target_payload(
                    target,
                    target_platform,
                    selected_site,
                )
                targets.append(normalized_target)
                if any(
                    key in target for key in ("validation_errors", "validationErrors")
                ):
                    incoming_target_validation_errors_provided.add(
                        _draft_target_identity(normalized_target)
                    )
        if not targets:
            requested_platform = (
                str(draft_payload.get("platform") or existing_platform).strip().lower()
            )
            platform = (
                requested_platform
                if requested_platform in PLATFORMS
                else existing_platform
            )
            selected_site = marketplace_site(
                platform, str(draft_payload.get("site") or existing.get("site") or "")
            )
            if platform not in PLATFORMS or not selected_site.get("code"):
                return (
                    {},
                    {"ok": False, "error": "草稿站点不支持", "draft_id": draft_id},
                    400,
                )
            fallback_target = {}
            existing_targets = (
                existing.get("target_sites")
                if isinstance(existing.get("target_sites"), list)
                else []
            )
            if existing_targets:
                fallback_target = (
                    existing_targets[0] if isinstance(existing_targets[0], dict) else {}
                )
            targets = [
                _normalized_target_payload(
                    fallback_target,
                    platform,
                    selected_site,
                )
            ]
        # 各 SKU 的远端事实独立保护；目标删除不得绕过已发布市场约束。
        requested_operations = {
            (str(item.get("site_id") or "").upper(), str(item.get("logistic_type") or "").lower())
            for target in targets if target.get("platform") == "mercadolibre"
            for item in normalize_mercadolibre_sites_to_sell(target.get("sites_to_sell"))
        }
        for row in existing.get("sku_items", []):
            for key, state in row.get("publications", {}).items():
                if not key.startswith("mercadolibre:"):
                    continue
                result = state.get("result") if isinstance(state, dict) else {}
                publication = normalize_mercadolibre_publication(
                    result.get("publication") if isinstance(result, dict) else {}
                )
                published_operations = {
                    (str(item.get("site_id") or "").upper(), str(item.get("logistic_type") or "").lower())
                    for item in publication.get("markets", []) if item.get("item_id")
                }
                if published_operations - requested_operations:
                    return {}, {"ok": False, "error": "不能通过编辑删除 SKU 已创建的 Mercado 市场刊登。",
                                "error_code": "MERCADOLIBRE_PUBLISHED_MARKET_REMOVAL_FORBIDDEN", "draft_id": draft_id}, 400
        changed_cbt_targets = _changed_mercadolibre_cbt_targets(
            existing,
            targets,
        )
        primary_target = targets[0]
        platform = primary_target["platform"]
        platforms = []
        for target in targets:
            target_platform = str(target.get("platform") or "").strip().lower()
            if target_platform in PLATFORMS and target_platform not in platforms:
                platforms.append(target_platform)
        merged = {
            **existing,
            **dict(draft_payload),
            "draft_id": draft_id,
            "product_id": product_id,
            "source_product_id": source_product_id,
            "platform": platform,
            "platforms": platforms or [platform],
            "site": primary_target["site"],
            "target_sites": targets,
            "language": primary_target["language"],
        }
        sku_publications = {
            row["sku_id"]: row.get("publications", {})
            for row in existing.get("sku_items", [])
        }
        merged["sku_items"] = [
            {
                **row,
                "publications": deepcopy(sku_publications.get(row.get("sku_id"), {})),
            }
            if isinstance(row, dict)
            else row
            for row in merged.get("sku_items", [])
        ]
        merged["images"] = normalize_draft_image_refs(merged.get("images"))
        # 图片内容记录由服务端维护，客户端/模型的整对象保存不能清除保护或伪造完成。
        from erp_web.product_model.image_preparation import image_bindings
        image_product = self._db.load_product_model(product_id, include_drafts=False) or {}
        from erp_web.product_model.video_model import validate_video_bindings
        try:
            validate_video_bindings(image_product, merged)
        except ValueError as exc:
            return {}, {"ok": False, "error": str(exc), "error_code": "INVALID_VIDEO_BINDING"}, 400
        if reset_image_state:
            merged["images_manually_modified_at"] = ""
            merged["image_preparation"] = {}
        else:
            merged["images_manually_modified_at"] = existing.get("images_manually_modified_at", "")
            merged["image_preparation"] = deepcopy(existing.get("image_preparation") or {})
            if user_image_edit and image_bindings(image_product, merged, selected_only=False) != image_bindings(image_product, existing, selected_only=False):
                merged["images_manually_modified_at"] = datetime.now(timezone.utc).isoformat()
                if image_preparation is None:
                    # 绑定图片已变动，旧的 image_preparation 决策不再匹配当前内容，避免列表进度沿用过期完成态。
                    merged["image_preparation"] = {}
            if image_preparation is not None:
                merged["image_preparation"] = deepcopy(image_preparation)
        merged = normalize_platform_draft(
            merged,
            platform,
            image_product,
        )
        normalized_existing = existing
        # 文案覆盖证明（copy_basis）严禁通过局部改字/改标点自动扩张为全组核对；
        # 仅在显式人工确认（confirm_copy_coverage=True 或 review_mode="manual_confirmed"）时按当前完整事实重建，
        # 或保留生成链路写入的合法 copy_basis；其余普通编辑保持既有 copy_basis 不变。
        incoming_basis_raw = (
            draft_payload.get("copy_basis")
            if isinstance(draft_payload.get("copy_basis"), dict)
            else draft_payload.get("copyBasis")
            if isinstance(draft_payload.get("copyBasis"), dict)
            else None
        )
        explicit_manual_confirm = confirm_copy_coverage or (
            isinstance(incoming_basis_raw, dict)
            and str(incoming_basis_raw.get("review_mode") or "").strip().lower() == "manual_confirmed"
        )
        if explicit_manual_confirm:
            if not (
                str(merged.get("title") or "").strip()
                and str(merged.get("description") or "").strip()
            ):
                return (
                    {},
                    {
                        "ok": False,
                        "error": "请先填写完整标题和描述后再确认文案覆盖。",
                        "error_code": "COPY_CONFIRM_INCOMPLETE",
                        "draft_id": draft_id,
                    },
                    400,
                )
            merged["copy_basis"] = build_copy_basis(
                image_product,
                merged,
                platform=platform,
                language=str(merged.get("language") or ""),
                review_mode="manual_confirmed",
            )
            merged["copy_sku_ids"] = list(merged["copy_basis"]["sku_facts"].keys())
        elif incoming_basis_raw is not None:
            merged["copy_basis"] = normalize_copy_basis(incoming_basis_raw)
        else:
            merged["copy_basis"] = normalize_copy_basis(normalized_existing.get("copy_basis"))
        incoming_validation_errors = deepcopy(
            merged.get("validation_errors")
            if isinstance(merged.get("validation_errors"), list)
            else []
        )
        incoming_target_validation_errors = {
            _draft_target_identity(target): deepcopy(
                target.get("validation_errors")
                if isinstance(target.get("validation_errors"), list)
                else []
            )
            for target in merged.get("target_sites", [])
            if isinstance(target, dict)
        }
        merged = _preserve_server_owned_publish_fields(
            normalized_existing,
            merged,
        )
        changed_publish_targets = _changed_publish_content_targets(
            normalized_existing,
            merged,
        )
        existing_target_map = {
            _draft_target_identity(
                target,
                fallback_platform=existing_platform,
                fallback_site=str(existing.get("site") or ""),
            ): target
            for target in (
                normalized_existing.get("target_sites")
                if isinstance(normalized_existing.get("target_sites"), list)
                else []
            )
            if isinstance(target, dict)
        }
        incoming_target_identities = {
            _draft_target_identity(target)
            for target in merged.get("target_sites", [])
            if isinstance(target, dict)
        }
        removed_target_platforms = {
            identity[0]
            for identity in set(existing_target_map).difference(
                incoming_target_identities
            )
            if identity[0]
        }
        published_states = {"published", "real_publish_success", "success"}
        for index, previous_target in changed_publish_targets.items():
            target = merged["target_sites"][index]
            persisted_target = existing_target_map.get(
                _draft_target_identity(target),
                previous_target,
            )
            previous_publish_task = (
                persisted_target.get("last_publish_task")
                if isinstance(persisted_target, dict)
                and isinstance(persisted_target.get("last_publish_task"), dict)
                else {}
            )
            if not previous_publish_task:
                previous_publish_task = (
                    normalized_existing.get("last_publish_task")
                    if isinstance(normalized_existing.get("last_publish_task"), dict)
                    else {}
                )
            persisted_target_published = (
                index not in changed_cbt_targets
                and (
                    str(persisted_target.get("status") or "").strip().lower() in published_states
                    or str(persisted_target.get("publish_status") or "").strip().lower() in published_states
                )
            )
            target_identity = _draft_target_identity(target)
            previous_category_id = str(persisted_target.get("category_id") or "").strip() if isinstance(persisted_target, dict) else ""
            next_category_id = str(target.get("category_id") or "").strip()
            target_category_block = (
                {}
                if next_category_id and next_category_id != previous_category_id
                else deepcopy(target.get("category_block") if isinstance(target.get("category_block"), dict) else {})
            )
            merged["target_sites"][index] = {
                **target,
                "validation_errors": _trusted_pending_attribute_review_errors(
                    persisted_target.get("validation_errors"),
                    incoming_target_validation_errors.get(target_identity, []),
                    _changed_attribute_ids(
                        persisted_target.get("attributes"),
                        target.get("attributes"),
                    ),
                    incoming_provided=(
                        target_identity in incoming_target_validation_errors_provided
                    ),
                ),
                "category_precheck": {},
                "category_block": target_category_block,
                "last_precheck": {},
                "last_precheck_target": {},
                # 已发布事实不因编辑草稿被抹掉，只令旧预检缓存失效。
                "publish_status": (
                    str(persisted_target.get("publish_status") or "published")
                    if persisted_target_published
                    else ""
                ),
                "status": "published" if persisted_target_published else "category_ready",
                # 远端商品身份是已发生的发布事实，不随草稿内容变化失效。
                "last_publish_task": deepcopy(previous_publish_task),
            }
        if merged.get("target_sites") and isinstance(merged["target_sites"][0], dict):
            merged["category_block"] = deepcopy(
                merged["target_sites"][0].get("category_block")
                if isinstance(merged["target_sites"][0].get("category_block"), dict)
                else {}
            )
        if changed_publish_targets:
            target_published_flags = [
                str(item.get("status") or "").strip().lower() in published_states
                or str(item.get("publish_status") or "").strip().lower() in published_states
                for item in merged.get("target_sites", [])
                if isinstance(item, dict)
            ]
            all_targets_published = bool(target_published_flags) and all(target_published_flags)
            any_target_published = any(target_published_flags)
            merged.update(
                {
                    "validation_errors": _trusted_pending_attribute_review_errors(
                        normalized_existing.get("validation_errors"),
                        incoming_validation_errors,
                        _changed_attribute_ids(
                            normalized_existing.get("attributes"),
                            merged.get("attributes"),
                        ),
                        incoming_provided=incoming_validation_errors_provided,
                    ),
                    "category_precheck": {},
                    "last_precheck": {},
                    "last_precheck_target": {},
                    "publish_status": (
                        "published"
                        if all_targets_published
                        else ("partial" if any_target_published else "")
                    ),
                    "status": (
                        "published"
                        if all_targets_published
                        else ("partial" if any_target_published else "category_ready")
                    ),
                    "last_publish_task": deepcopy(
                        normalized_existing.get("last_publish_task")
                        if isinstance(
                            normalized_existing.get("last_publish_task"), dict
                        )
                        else {}
                    ),
                }
            )
        if changed_cbt_targets:
            # 销售目标变化会改变核价目标；普通内容编辑只让旧预检失效，
            # 保留核价结果，让发布预检按输入指纹判断是否需要重新核价。
            merged["pricing"] = {}
            for row in merged.get("sku_items", []):
                row.setdefault("pricing", {})["applied"] = False
        if calculated_pricing is not None:
            # 仅核价服务传入经验证的本轮结果；HTTP 草稿内容不能设置此参数。
            # 新销售目标与新报价在同一次保存中生效，避免先保存选择的半完成状态。
            merged["pricing"] = deepcopy(calculated_pricing["pricing"])
            for row in merged.get("sku_items", []):
                pricing = calculated_pricing["skus"].get(row["sku_id"])
                if pricing is not None:
                    row["pricing"] = deepcopy(pricing)
        merged = normalize_platform_draft(
            merged,
            platform,
            {"product_id": product_id},
            copy_inputs=False,
        )
        saved_draft_id = self._db.upsert_draft_model(product_id, platform, merged)
        draft = self._db.load_draft_model(saved_draft_id)
        product = self._db.load_product_model(
            source_product_id or product_id,
            include_drafts=include_product_drafts,
        )
        if changed_publish_targets and isinstance(product, dict):
            publish_preview = (
                dict(product.get("publish_preview"))
                if isinstance(product.get("publish_preview"), dict)
                else {}
            )
            changed_platforms = {
                str(merged["target_sites"][index].get("platform") or "").strip().lower()
                for index in changed_publish_targets
            } | removed_target_platforms
            if any(
                platform_key in publish_preview for platform_key in changed_platforms
            ):
                for platform_key in changed_platforms:
                    publish_preview.pop(platform_key, None)
                product["publish_preview"] = publish_preview
                self._db.upsert_product_model(product)
                draft = self._db.load_draft_model(saved_draft_id)
                product = self._db.load_product_model(
                    source_product_id or product_id,
                    include_drafts=include_product_drafts,
                )
        product = normalize_persisted_product_fields(product)
        return (
            {
                "ok": True,
                "draft": draft,
                "product": product,
                "message": "草稿已保存。",
            },
            None,
            200,
        )

    @product_mutation("draft")
    def save_draft_category_fields(
        self, draft_id: str, platform: str, site: str,
        before: dict[str, Any], updates: dict[str, Any],
    ) -> dict[str, Any]:
        """类目能力只提交目标字段差异，不保存整份商品及其兄弟草稿。"""
        draft = self._db.load_draft_model(draft_id)
        targets = draft.get("target_sites", [])
        target = next((item for item in targets if item.get("platform") == platform and item.get("site") == site), None)
        if target is None:
            raise ValueError("目标已不存在，请重新读取草稿。")
        allowed = {"category_id", "category_path", "description_category_id", "attributes",
                   "validation_errors", "status", "category_precheck", "category_block",
                   "last_precheck", "last_precheck_target", "last_publish_task", "publish_status"}
        for field in allowed:
            if field not in updates or updates[field] == before.get(field):
                continue
            current = target.get(field)
            if field in {"category_id", "attributes"} and current != before.get(field) and current != updates[field]:
                raise ValueError("目标类目或属性已被其他操作修改，请重新读取后再填写。")
            target[field] = deepcopy(updates[field])
            if (draft.get("platform"), draft.get("site")) == (platform, site):
                draft[field] = deepcopy(updates[field])
        if str(target.get("category_id") or "").strip() and "category_block" not in updates:
            target["category_block"] = {}
            if (draft.get("platform"), draft.get("site")) == (platform, site):
                draft["category_block"] = {}
        self._db.upsert_draft_model(draft["product_id"], draft["platform"], draft)
        return self._db.load_draft_model(draft_id)


    @product_mutation("draft")
    def save_sku_publication(
        self, draft_id: str, sku_id: str, target_key: str, publication: dict[str, Any], *, expected: dict | None = None
    ) -> None:
        """仅供平台发布适配器保存远端 SKU 身份与执行结果。"""
        draft = self._db.load_draft_model(draft_id)
        targets = {
            f"{item['platform']}:{item['site']}".lower()
            for item in draft.get("target_sites", [])
        }
        if target_key not in targets:
            raise ValueError("SKU 发布目标不属于当前草稿")
        self._db.update_sku_publication(
            draft_id, sku_id, target_key, deepcopy(publication), expected=expected
        )

    def sku_publication(
        self, draft_id: str, sku_id: str, target_key: str
    ) -> dict[str, Any]:
        draft = self._db.load_draft_model(draft_id)
        row = next(
            (row for row in draft.get("sku_items", []) if row.get("sku_id") == sku_id),
            {},
        )
        return deepcopy(row.get("publications", {}).get(target_key, {}))

    @product_mutation("draft")
    def save_draft_publish_state(
        self,
        draft_id: str,
        platform: str,
        site: str,
        updates: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """可信服务端流程写入发布/预检状态，不接受普通草稿内容字段。"""

        draft_id = str(draft_id or "").strip()
        if not draft_id:
            return {}, {"ok": False, "error": "draft_id 不能为空"}, 400
        allowed_fields = set(_DRAFT_SERVER_OWNED_PUBLISH_FIELDS) | {"validation_errors"}
        unexpected = sorted(set(updates).difference(allowed_fields))
        if unexpected:
            return (
                {},
                {
                    "ok": False,
                    "error": "服务端发布状态更新包含非状态字段："
                    + "、".join(unexpected),
                    "draft_id": draft_id,
                },
                400,
            )
        existing = self._db.load_draft_model(draft_id)
        if not existing:
            return (
                {},
                {
                    "ok": False,
                    "error": "草稿不存在",
                    "draft_id": draft_id,
                },
                404,
            )
        product_id = str(existing.get("product_id") or "").strip()
        source_product_id = str(existing.get("source_product_id") or product_id).strip()
        draft_platform = str(existing.get("platform") or "").strip().lower()
        canonical = normalize_platform_draft(
            existing,
            draft_platform,
            {"product_id": product_id},
        )
        selected_identity = (
            str(platform or draft_platform).strip().lower(),
            str(site or canonical.get("site") or "").strip().upper(),
        )
        selected_index = next(
            (
                index
                for index, target in enumerate(canonical["target_sites"])
                if _draft_target_identity(target) == selected_identity
            ),
            None,
        )
        if selected_index is None:
            return (
                {},
                {
                    "ok": False,
                    "error": "草稿目标站点不存在",
                    "draft_id": draft_id,
                    "platform": selected_identity[0],
                    "site": selected_identity[1],
                },
                404,
            )

        target = dict(canonical["target_sites"][selected_index])
        for field in _TARGET_SERVER_OWNED_PUBLISH_FIELDS:
            if field in updates:
                target[field] = deepcopy(updates[field])
        if "validation_errors" in updates:
            target["validation_errors"] = deepcopy(updates["validation_errors"])
        canonical["target_sites"][selected_index] = target

        primary_identity = _draft_target_identity(
            canonical["target_sites"][0],
            fallback_platform=draft_platform,
            fallback_site=str(canonical.get("site") or ""),
        )
        if selected_identity == primary_identity:
            for field in _DRAFT_SERVER_OWNED_PUBLISH_FIELDS:
                if field in updates:
                    canonical[field] = deepcopy(updates[field])
            if "validation_errors" in updates:
                canonical["validation_errors"] = deepcopy(updates["validation_errors"])

        canonical = normalize_platform_draft(
            canonical,
            draft_platform,
            {"product_id": product_id},
        )
        saved_draft_id = self._db.upsert_draft_model(
            product_id,
            draft_platform,
            canonical,
        )
        draft = self._db.load_draft_model(saved_draft_id)
        product = normalize_persisted_product_fields(
            self._db.load_product_model(source_product_id or product_id)
        )
        return (
            {
                "ok": True,
                "draft": draft,
                "productContext": self.draft_product_context(product),
                "productsIndex": self.load_products_index(),
                "draftsIndex": self.load_draft_list_rows(scope="all"),
                "message": "草稿发布状态已保存。",
            },
            None,
            200,
        )

    @product_mutation("draft")
    def apply_image_assets_to_draft(
        self,
        draft_id: str,
        created_items: list[dict[str, Any]],
        strategy: str = "append",
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        draft_id = str(draft_id or "").strip()
        if not draft_id:
            return {}, {"ok": False, "error": "draft_id 不能为空"}, 400
        existing = self._db.load_draft_model(draft_id)
        if not existing:
            return {}, {"ok": False, "error": "草稿不存在", "draft_id": draft_id}, 404
        product_id = str(existing.get("product_id") or "").strip()
        platform = str(existing.get("platform") or "").strip().lower()
        if not product_id or platform not in PLATFORMS:
            return (
                {},
                {"ok": False, "error": "草稿关联商品或平台无效", "draft_id": draft_id},
                400,
            )
        product = self._db.load_product_model(
            str(existing.get("source_product_id") or product_id)
        )
        product = normalize_persisted_product_fields(product)
        next_images = apply_created_image_refs_to_draft(
            existing.get("images"), created_items, strategy
        )
        merged = {**existing, "images": next_images}
        if strategy == "replace_selected":
            merged["sku_items"] = deepcopy(existing.get("sku_items", []))
            replace_draft_sku_images(product, merged, created_items)
        product_for_status = dict(product or {})
        drafts = (
            product_for_status.get("drafts")
            if isinstance(product_for_status.get("drafts"), dict)
            else {}
        )
        product_for_status["drafts"] = {**drafts, platform: merged}
        merged["status"] = self.draft_workflow_status(product_for_status, platform)
        saved_draft_id = self._db.upsert_draft_model(product_id, platform, merged)
        draft = self._db.load_draft_model(saved_draft_id)
        product = self._db.load_product_model(
            str(draft.get("source_product_id") or product_id)
        )
        product = normalize_persisted_product_fields(product)
        return (
            {
                "ok": True,
                "draft": draft,
                "productContext": self.draft_product_context(product),
                "productsIndex": self.load_products_index(),
                "draftsIndex": self.load_draft_list_rows(scope="all"),
                "message": "草稿图片已更新。",
            },
            None,
            200,
        )

    @product_mutation("product")
    def save_draft_copy_result(
        self,
        product: dict[str, Any],
        target_market: str,
        copy: dict[str, Any],
        *,
        expected_sku_facts: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        # 当前草稿是本次操作的目标，不属于商品持久化字段；须在归一化前保留。
        raw_product = product if isinstance(product, dict) else {}
        draft_id = str(raw_product.get("current_draft_id") or "").strip()
        target_key = str(target_market or "").strip().lower() or "mercadolibre"
        incoming_copy = dict(copy or {})
        embedded_facts = incoming_copy.pop("_input_sku_facts", None)
        pre_product = normalize_product_fields(raw_product)
        product_id = str(pre_product.get("product_id") or "").strip()
        if not product_id:
            raise RuntimeError("product_id 不能为空")
        if target_key not in PLATFORMS:
            raise RuntimeError("不支持的平台")
        pre_drafts = pre_product.get("drafts") if isinstance(pre_product.get("drafts"), dict) else {}
        pre_draft = pre_drafts.get(target_key) if isinstance(pre_drafts.get(target_key), dict) else {}
        pre_draft_language = str(
            pre_draft.get("language") or incoming_copy.get("language") or ""
        ).strip()
        frozen_sku_facts: dict[str, str]
        if expected_sku_facts is not None:
            frozen_sku_facts = dict(expected_sku_facts)
        elif isinstance(embedded_facts, dict):
            frozen_sku_facts = {
                str(k).strip(): str(v).strip()
                for k, v in embedded_facts.items()
                if str(k).strip() and str(v).strip()
            }
        else:
            frozen_sku_facts = build_sku_copy_facts(
                pre_product,
                pre_draft,
                platform=target_key,
                language=pre_draft_language,
            )
        # 模型生成期间其他字段（价格/库存等）可能已更新；仅在影响文案的 SKU 事实未漂移时安全合入最新草稿。
        latest = self.load_product_from_index(product_id, "")
        drafts = latest.get("drafts") if isinstance(latest.get("drafts"), dict) else {}
        draft = (
            self._db.load_draft_model(draft_id)
            if draft_id
            else dict(drafts.get(target_key) or {})
        )
        if draft_id and not draft:
            raise ValueError("当前草稿已不存在，本次文案未保存。")
        apply_copy_payload_to_draft(
            draft,
            target_key,
            incoming_copy,
            product=latest,
            expected_sku_facts=frozen_sku_facts,
            title_limit=platform_title_limit(target_key),
        )
        draft.setdefault("platform", target_key)
        draft.setdefault("platforms", [target_key])
        product_for_status = dict(latest)
        merged_drafts = dict(drafts)
        merged_drafts[target_key] = draft
        product_for_status["drafts"] = merged_drafts
        draft["status"] = self.draft_workflow_status(product_for_status, target_key)
        saved_draft_id = self._db.upsert_draft_model(product_id, target_key, draft)
        saved = (
            self.find_draft_from_index(saved_draft_id)
            if draft_id
            else {}
        ) or self.load_product_from_index(product_id, "")
        saved["current_draft_id"] = saved_draft_id
        saved["current_draft_platform"] = target_key
        return saved


__all__ = [
    "ProductStore",
    "mask_secret",
    "normalize_product_fields",
    "normalize_persisted_product_fields",
    "normalize_space",
    "product_id_from_body",
]
