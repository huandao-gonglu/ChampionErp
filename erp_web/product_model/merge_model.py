from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from erp_web.marketplace_registry import marketplace_site
from erp_web.schemas.product import (
    PRODUCT_SCHEMA_VERSION,
    DraftTargetSite,
    PlatformDraft,
    Product,
)

from .precheck_model import normalize_validation_errors, normalize_precheck
from .attribute_matching import infer_source_attribute_matches
from .common import PLATFORMS, SOURCE_IMAGE_ORIGINS, normalize_list, parse_dimensions_text, text_or_empty
from .copy_coverage import (
    PER_SKU_TITLE_PLATFORMS,
    build_copy_basis,
    build_sku_copy_facts,
    normalize_copy_basis,
    selected_active_sku_pairs,
    validate_generated_sku_titles,
)
from .defaults import default_collect_diagnostics, default_draft, default_pricing, default_product_model, default_source
from .draft_image_model import normalize_draft_image_refs
from .image_pool_model import image_pool_refs, normalize_image_pool
from .sku_model import normalize_product_skus, normalize_draft_skus, merge_collected_skus
from .package_facts import derive_package_estimates
from .sku_image_model import migrate_sku_image_addresses
from .source_facts import clean_draft_facts, migrate_source_facts, validate_draft_facts
from .video_model import normalize_source_videos


_REMOVED_PRODUCT_FIELDS = {
    "description",
    "selling_points",
    "selected_sku_indices",
    "id",
    "title",
    "source_images",
    "source_image_urls",
    "detail_images",
    "detail_image_urls",
    "gtin",
    "barcode",
    "detected_price",
    "detected_currency",
    "detected_price_display",
    "source_url",
    "source_platform",
    "category_id",
    "yandex_category_id",
    "ozon_category_id",
    "sale_price",
    "local_platform_categories",
}
_REMOVED_DRAFT_FIELDS = {
    "stock", "sku", "upc", "package_dimensions", "packageDimensions", "publication",
    "bullets",
    "barcode",
    "gtin",
    "category_attribute_schema",
    "categoryAttributeSchema",
}
_CANONICAL_PRODUCT_FIELDS = frozenset(Product.__annotations__)
_CANONICAL_DRAFT_FIELDS = frozenset(PlatformDraft.__annotations__)
_CANONICAL_TARGET_FIELDS = frozenset(DraftTargetSite.__annotations__)
_PRIMARY_TARGET_ROOT_FIELDS = (
    "category_id",
    "description_category_id",
    "category_path",
    "attributes",
)


def _strip_publish_logs(value: Any) -> Any:
    """Keep publish history in its table instead of product JSON."""
    if isinstance(value, dict):
        return {
            key: _strip_publish_logs(item)
            for key, item in value.items()
            if key != "publish_logs"
        }
    if isinstance(value, list):
        return [_strip_publish_logs(item) for item in value]
    return value


def _canonical_product_output(product: dict[str, Any]) -> dict[str, Any]:
    """Return only fields owned by the current product schema."""
    canonical = {
        key: value
        for key, value in product.items()
        if key in _CANONICAL_PRODUCT_FIELDS
    }
    return _strip_publish_logs(canonical)


def _reject_removed_product_fields(product: dict[str, Any]) -> None:
    removed = sorted(_REMOVED_PRODUCT_FIELDS.intersection(product))
    if removed:
        raise ValueError(
            "产品包含已删除的历史字段："
            + "、".join(removed)
            + "；请使用当前 canonical schema"
        )


def validate_product_root_fields(
    product: dict[str, Any],
    *,
    require_schema_version: bool = False,
) -> None:
    """Reject retired or unknown root keys at persistence boundaries."""

    _reject_removed_product_fields(product)
    if "cost" in product and int(product.get("schema_version") or PRODUCT_SCHEMA_VERSION) >= 5:
        raise ValueError("采购成本请在商品 SKU 中设置，不再保存商品级采购成本。")
    unknown = sorted(set(product).difference(_CANONICAL_PRODUCT_FIELDS | ({"cost"} if product.get("schema_version") == 4 else set())))
    if unknown:
        raise ValueError(
            "产品包含非 canonical 根字段："
            + "、".join(unknown)
        )
    if require_schema_version and product.get("schema_version") in (None, ""):
        raise ValueError(
            "持久化产品缺少有效 schema_version；"
            "请清空开发数据并按当前 schema 重建"
        )


def validate_platform_draft_root_fields(
    draft: dict[str, Any],
) -> None:
    """Reject retired or unknown draft root keys at persistence boundaries."""

    validate_draft_facts(draft)
    removed = sorted(_REMOVED_DRAFT_FIELDS.intersection(draft))
    if removed:
        raise ValueError(
            "草稿包含已删除的历史字段："
            + "、".join(removed)
            + "；请使用当前 canonical schema"
        )
    unknown = sorted(set(draft).difference(_CANONICAL_DRAFT_FIELDS))
    if unknown:
        raise ValueError(
            "草稿包含非 canonical 根字段："
            + "、".join(unknown)
        )


def normalize_category_block(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    code = str(value.get("code") or "").strip().upper()
    reason = str(value.get("reason") or "").strip()
    if not code and not reason:
        return {}
    matched_category_ids = [
        str(item).strip()
        for item in (
            value.get("matched_category_ids")
            if isinstance(value.get("matched_category_ids"), list)
            else []
        )
        if str(item).strip()
    ]
    matched_forbidden_ids = [
        str(item).strip()
        for item in (
            value.get("matched_forbidden_ids")
            if isinstance(value.get("matched_forbidden_ids"), list)
            else []
        )
        if str(item).strip()
    ]
    checked_at = str(value.get("checked_at") or "").strip()
    result: dict[str, Any] = {
        "code": code,
        "reason": reason,
    }
    if matched_category_ids:
        result["matched_category_ids"] = list(dict.fromkeys(matched_category_ids))
    if matched_forbidden_ids:
        result["matched_forbidden_ids"] = list(dict.fromkeys(matched_forbidden_ids))
    if checked_at:
        result["checked_at"] = checked_at
    return result


def _target_text(
    raw: dict[str, Any],
    field: str,
    alias: str,
) -> str:
    """读取 target 自身字段；缺失与显式空值都归一化为空字符串。"""

    if field in raw:
        value = raw.get(field)
    elif alias in raw:
        value = raw.get(alias)
    else:
        value = ""
    return str(value or "").strip()


def normalize_draft_target_site(
    value: Any,
    platform: str,
    identity_defaults: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize a target-site boundary payload to current schema fields."""
    raw = value if isinstance(value, dict) else {}
    defaults = (
        identity_defaults
        if isinstance(identity_defaults, dict)
        else {}
    )
    target_platform = str(
        raw.get("platform")
        or defaults.get("platform")
        or platform
    ).strip().lower()
    raw_site = str(
        raw.get("site")
        or raw.get("site_id")
        or defaults.get("site")
        or defaults.get("site_id")
        or ""
    ).strip()
    selected = marketplace_site(target_platform, raw_site)
    if (
        target_platform == "mercadolibre"
        and str(selected.get("code") or raw_site).strip().upper() != "CBT"
    ):
        raise ValueError(
            "Mercado Libre Global Selling 只允许 CBT/Siteless 一级草稿；"
            "MLM、MLB、MLC、MCO 等站点只能通过 sites_to_sell 选择"
        )
    # target_sites[] 是刊登事实的唯一 owner；defaults 仅提供身份与语言默认。
    raw_publish_status = (
        raw.get("publish_status")
        if "publish_status" in raw
        else raw.get("publishStatus")
        if "publishStatus" in raw
        else ""
    )
    raw_status = (
        raw.get("status")
        if "status" in raw
        else ""
    )
    canonical = {
        "platform": target_platform,
        "site": str(selected.get("code") or raw_site),
        "language": str(
            raw.get("language")
            or defaults.get("language")
            or selected.get("language")
            or ""
        ),
        "listing_currency": str(
            raw.get("listing_currency")
            or raw.get("listingCurrency")
            or (
                raw.get("currency")
                if target_platform != "ozon"
                else ""
            )
            or ""
        ).strip().upper(),
        # 币种指纹是核价时的店铺配置快照，只透传，不由静态来源生成。
        "currency_fingerprint": str(
            raw.get("currency_fingerprint")
            or raw.get("currencyFingerprint")
            or ""
        ).strip(),
        "category_id": _target_text(
            raw,
            "category_id",
            "categoryId",
        ),
        "description_category_id": _target_text(
            raw,
            "description_category_id",
            "descriptionCategoryId",
        ),
        "category_path": _target_text(
            raw,
            "category_path",
            "categoryPath",
        ),
        # Mercado Libre Global Selling 的实际销售国家属于当前刊登目标；
        # 不得从 target.site=CBT 或草稿 shipping 自动推导。
        "sites_to_sell": normalize_mercadolibre_sites_to_sell(
            raw.get("sites_to_sell")
            if isinstance(raw.get("sites_to_sell"), list)
            else raw.get("sitesToSell")
            if isinstance(raw.get("sitesToSell"), list)
            else []
        ),
        "attributes": deepcopy(
            raw.get("attributes")
            if isinstance(raw.get("attributes"), dict)
            else {}
        ),
        "validation_errors": deepcopy(
            raw.get("validation_errors")
            if isinstance(raw.get("validation_errors"), list)
            else raw.get("validationErrors")
            if isinstance(raw.get("validationErrors"), list)
            else []
        ),
        "category_precheck": deepcopy(
            raw.get("category_precheck")
            if isinstance(raw.get("category_precheck"), dict)
            else raw.get("categoryPrecheck")
            if isinstance(raw.get("categoryPrecheck"), dict)
            else {}
        ),
        "category_block": normalize_category_block(
            raw.get("category_block")
            if isinstance(raw.get("category_block"), dict)
            else raw.get("categoryBlock")
        ),
        "publish_status": str(
            raw_publish_status or ""
        ).strip(),
        "status": str(
            raw_status or ""
        ).strip(),
        "last_precheck": deepcopy(
            raw.get("last_precheck")
            if isinstance(raw.get("last_precheck"), dict)
            else raw.get("lastPrecheck")
            if isinstance(raw.get("lastPrecheck"), dict)
            else {}
        ),
        "last_precheck_target": deepcopy(
            raw.get("last_precheck_target")
            if isinstance(raw.get("last_precheck_target"), dict)
            else raw.get("lastPrecheckTarget")
            if isinstance(raw.get("lastPrecheckTarget"), dict)
            else {}
        ),
        "last_publish_task": deepcopy(
            raw.get("last_publish_task")
            if isinstance(raw.get("last_publish_task"), dict)
            else raw.get("lastPublishTask")
            if isinstance(raw.get("lastPublishTask"), dict)
            else {}
        ),
    }
    canonical["validation_errors"] = normalize_validation_errors(canonical["validation_errors"])
    for field in ("last_precheck", "category_precheck"):
        canonical[field] = normalize_precheck(canonical[field])
    return {
        key: item
        for key, item in canonical.items()
        if key in _CANONICAL_TARGET_FIELDS
    }


def normalize_mercadolibre_sites_to_sell(value: Any) -> list[dict[str, Any]]:
    """规范化 Global Selling 销售目标及其独立销售条件。

    ``site_id`` 与 ``logistic_type`` 标识一个 marketplace operation；价格、
    listing type、配送和 sale terms 都属于该 operation，不能在产品持久化时
    丢弃。缺省值由 payload builder 在发布边界补齐，这里只保留显式事实。
    """

    rows = value if isinstance(value, list) else []
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        site_id = str(
            raw.get("site_id")
            or raw.get("siteId")
            or raw.get("site")
            or ""
        ).strip().upper()
        logistic_type = str(
            raw.get("logistic_type")
            or raw.get("logisticType")
            or ""
        ).strip().lower()
        if not site_id and not logistic_type:
            continue
        key = (site_id, logistic_type)
        if key in seen:
            continue
        seen.add(key)
        target: dict[str, Any] = {
            "site_id": site_id,
            "logistic_type": logistic_type,
        }
        price = raw.get("price")
        if price not in (None, ""):
            target["price"] = price
        net_proceeds = raw.get("net_proceeds")
        if net_proceeds in (None, ""):
            net_proceeds = raw.get("netProceeds")
        if net_proceeds not in (None, ""):
            target["net_proceeds"] = net_proceeds
        listing_type_id = str(
            raw.get("listing_type_id")
            or raw.get("listingTypeId")
            or raw.get("listing_type")
            or ""
        ).strip()
        if listing_type_id:
            target["listing_type_id"] = listing_type_id
        status = str(raw.get("status") or "").strip().lower()
        if status:
            target["status"] = status
        if raw.get("free_shipping") not in (None, ""):
            target["free_shipping"] = bool(raw.get("free_shipping"))
        elif raw.get("freeShipping") not in (None, ""):
            target["free_shipping"] = bool(raw.get("freeShipping"))
        sale_terms = (
            raw.get("sale_terms")
            if isinstance(raw.get("sale_terms"), list)
            else raw.get("saleTerms")
            if isinstance(raw.get("saleTerms"), list)
            else None
        )
        if sale_terms is not None:
            target["sale_terms"] = deepcopy(sale_terms)
        normalized.append(target)
    return sorted(
        normalized,
        key=lambda item: (item["site_id"], item["logistic_type"]),
    )


def mercadolibre_sales_operation_keys(value: Any) -> tuple[tuple[str, str], ...]:
    """返回 CBT 销售 operation 身份，不把派生价格当作市场选择变化。"""

    return tuple(
        (item["site_id"], item["logistic_type"])
        for item in normalize_mercadolibre_sites_to_sell(value)
    )


def mercadolibre_sales_condition_basis(value: Any) -> list[dict[str, Any]]:
    """返回会影响 CBT 核价有效性的销售条件，排除本轮派生金额。"""

    return [
        {
            key: deepcopy(item)
            for key, item in target.items()
            if key not in {"price", "net_proceeds"}
        }
        for target in normalize_mercadolibre_sites_to_sell(value)
    ]


def _snake_pricing_key(value: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", str(value)).lower()


def _canonical_pricing_mapping(
    value: Any,
    *,
    preserve_mapping_keys: bool = False,
) -> Any:
    if isinstance(value, list):
        return [_canonical_pricing_mapping(item) for item in value]
    if not isinstance(value, dict):
        return deepcopy(value)
    result: dict[str, Any] = {}
    for key, item in value.items():
        normalized_key = (
            str(key)
            if preserve_mapping_keys
            else _snake_pricing_key(str(key))
        )
        if normalized_key == key:
            result[normalized_key] = _canonical_pricing_mapping(
                item,
                preserve_mapping_keys=normalized_key
                in {"targets", "exchange_rates"},
            )
    for key, item in value.items():
        normalized_key = (
            str(key)
            if preserve_mapping_keys
            else _snake_pricing_key(str(key))
        )
        if normalized_key not in result:
            result[normalized_key] = _canonical_pricing_mapping(
                item,
                preserve_mapping_keys=normalized_key
                in {"targets", "exchange_rates"},
            )
    return result


def _invalidate_legacy_pricing_targets(pricing: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(pricing)
    targets = result.get("targets") if isinstance(result.get("targets"), dict) else {}
    normalized_targets: dict[str, Any] = {}
    for key, value in targets.items():
        record = deepcopy(value) if isinstance(value, dict) else {}
        applied = record.get("applied_price") if isinstance(record.get("applied_price"), dict) else {}
        basis = record.get("calculation_basis") if isinstance(record.get("calculation_basis"), dict) else {}
        fingerprint = str(record.get("calculation_fingerprint") or "").strip()
        valid_current_contract = bool(
            str(applied.get("amount") or "").strip()
            and str(applied.get("currency") or "").strip()
            and basis
            and fingerprint
        )
        if not valid_current_contract:
            for field in (
                "suggested_price",
                "applied_price",
                "minimum_price",
                "converted_prices",
                "calculation_basis",
                "calculation_fingerprint",
            ):
                record.pop(field, None)
            record["stale_reason"] = "legacy_pricing_contract"
        normalized_targets[str(key).strip().lower()] = record
    result["targets"] = normalized_targets
    return result


def _canonical_platform_draft_output(
    draft: dict[str, Any],
) -> dict[str, Any]:
    return _strip_publish_logs(
        {
            key: value
            for key, value in draft.items()
            if key in _CANONICAL_DRAFT_FIELDS
        }
    )


def _merge_source(product: dict[str, Any]) -> dict[str, Any]:
    source = default_source()
    incoming = product.get("source") if isinstance(product.get("source"), dict) else {}
    source["source_url"] = str(
        incoming.get("source_url")
        or ""
    ).strip()
    source["source_platform"] = str(
        incoming.get("source_platform")
        or ""
    ).strip()
    source["title"] = str(
        incoming.get("title")
        or product.get("name")
        or ""
    ).strip()
    source["price"] = str(
        incoming.get("price")
        or product.get("cost")
        or ""
    ).strip()
    source["currency"] = str(incoming.get("currency") or "").strip()
    image_pool = incoming.get("image_pool") if isinstance(incoming.get("image_pool"), list) else []
    source["source_videos"] = normalize_source_videos(incoming.get("source_videos"))
    source["video_pool"] = deepcopy(incoming.get("video_pool") or [])
    source_images = (
        incoming.get("images")
        if isinstance(incoming.get("images"), list)
        else []
    )
    source["image_pool"] = normalize_image_pool(
        image_pool or source_images,
        "source",
    )
    source["images"] = image_pool_refs(
        source["image_pool"],
        SOURCE_IMAGE_ORIGINS,
    )
    source["attributes"] = deepcopy(incoming.get("attributes") if isinstance(incoming.get("attributes"), dict) else product.get("attributes") if isinstance(product.get("attributes"), dict) else {})
    source["attribute_matches"] = infer_source_attribute_matches(source["attributes"])
    matches = source["attribute_matches"]
    product_match = matches.get("product_dimensions") if isinstance(matches.get("product_dimensions"), dict) else {}
    if not product_match:
        dim_match = matches.get("dimensions") if isinstance(matches.get("dimensions"), dict) else {}
        if dim_match.get("scope") == "product":
            product_match = dim_match
    matched_product_dims = product_match.get("normalized") if isinstance(product_match.get("normalized"), dict) else {}
    package_match = matches.get("package_dimensions") if isinstance(matches.get("package_dimensions"), dict) else {}
    matched_package_dims = package_match.get("normalized") if isinstance(package_match.get("normalized"), dict) else {}
    raw_dimensions = incoming.get("dimensions") if isinstance(incoming.get("dimensions"), dict) else {}
    fallback_dimensions = parse_dimensions_text(
        product.get("dimensions"),
        default_unit="mm" if source["source_platform"].lower() == "1688" else "cm",
    )
    source["dimensions"] = {
        "length_cm": str(raw_dimensions.get("length_cm") or fallback_dimensions["length_cm"] or matched_product_dims.get("length_cm") or "").strip(),
        "width_cm": str(raw_dimensions.get("width_cm") or fallback_dimensions["width_cm"] or matched_product_dims.get("width_cm") or "").strip(),
        "height_cm": str(raw_dimensions.get("height_cm") or fallback_dimensions["height_cm"] or matched_product_dims.get("height_cm") or "").strip(),
    }
    raw_pkg_dimensions = incoming.get("package_dimensions") if isinstance(incoming.get("package_dimensions"), dict) else {}
    source["package_dimensions"] = {
        "length_cm": str(raw_pkg_dimensions.get("length_cm") or matched_package_dims.get("length_cm") or "").strip(),
        "width_cm": str(raw_pkg_dimensions.get("width_cm") or matched_package_dims.get("width_cm") or "").strip(),
        "height_cm": str(raw_pkg_dimensions.get("height_cm") or matched_package_dims.get("height_cm") or "").strip(),
    }
    prod_weight_match = matches.get("product_weight") if isinstance(matches.get("product_weight"), dict) else {}
    pkg_weight_match = matches.get("package_weight") if isinstance(matches.get("package_weight"), dict) else {}
    source["product_weight_kg"] = str(incoming.get("product_weight_kg") or prod_weight_match.get("weight_kg") or "").strip()
    source["package_weight_kg"] = str(incoming.get("package_weight_kg") or pkg_weight_match.get("weight_kg") or "").strip()
    source["weight_kg"] = str(incoming.get("weight_kg") or product.get("weight_kg") or source["package_weight_kg"] or source["product_weight_kg"] or "").strip()
    source["material"] = str(incoming.get("material") or ((product.get("materials") or [""])[0]) or "").strip()
    source["package_contents"] = normalize_list(incoming.get("package_contents") or product.get("package_includes"))
    source["variants"] = deepcopy(incoming.get("variants") or [])
    source["skus"] = deepcopy(incoming.get("skus") or [])
    source["brand"] = str(incoming.get("brand") or product.get("brand") or "").strip()
    source["model"] = str(incoming.get("model") or product.get("model") or "").strip()
    source["sku"] = str(incoming.get("sku") or product.get("sku") or "").strip()
    source["collect_status"] = str(incoming.get("collect_status") or product.get("collect_status") or "").strip()
    source["collect_logs"] = deepcopy(incoming.get("collect_logs") or product.get("collect_logs") or [])
    diagnostics = incoming.get("collect_diagnostics") if isinstance(incoming.get("collect_diagnostics"), dict) else {}
    source["collect_diagnostics"] = _merge_collect_diagnostics({}, diagnostics)
    return source


def _draft_sources(
    product: dict[str, Any],
    platform: str,
    *,
    copy_inputs: bool = True,
) -> dict[str, Any]:
    drafts = product.get("drafts") if isinstance(product.get("drafts"), dict) else {}
    existing_draft = drafts.get(platform)
    if isinstance(existing_draft, dict):
        current = deepcopy(existing_draft) if copy_inputs else existing_draft
    else:
        current = default_draft(platform)
    overrides = product.get("listing_overrides") if isinstance(product.get("listing_overrides"), dict) else {}
    copy_results = product.get("copy_results") if isinstance(product.get("copy_results"), dict) else {}
    copy = copy_results.get(platform) if isinstance(copy_results.get(platform), dict) else {}
    override = overrides.get(platform) if isinstance(overrides.get(platform), dict) else {}
    for field in ["title", "description", "search_terms", "language"]:
        value = copy.get(field) if copy.get(field) not in (None, "") else override.get(field)
        if value not in (None, ""):
            current[field] = deepcopy(value) if copy_inputs else value
    return current


def _apply_source_mappings_to_draft(
    product: dict[str, Any],
    platform: str,
    current: dict[str, Any],
    *,
    copy_inputs: bool = True,
) -> dict[str, Any]:
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    if isinstance(current, dict):
        current = deepcopy(current) if copy_inputs else current
    else:
        current = default_draft(platform)
    site_config = marketplace_site(
        platform,
        str(
            current.get("site")
            or current.get("site_id")
            or ""
        ),
    )

    current["category_id"] = str(current.get("category_id") or "").strip()
    current["category_path"] = str(current.get("category_path") or "").strip()

    if site_config["code"]:
        current["site"] = site_config["code"]
        current["language"] = str(current.get("language") or product.get("marketplace_terms", {}).get(platform, {}).get("language") or site_config["language"]).strip()
        current["country"] = str(current.get("country") or site_config["label"]).strip()

    current = clean_draft_facts(current, copy_input=False)
    # 平台属性只属于当前平台草稿。来源站属性保留在 source.attributes，
    # 不得因为草稿为空而复制进 Mercado/Ozon/Yandex 的发布字段。
    attrs = current.get("attributes")
    current["attributes"] = (
        deepcopy(attrs) if copy_inputs else attrs
    ) if isinstance(attrs, dict) else {}
    return current


def _merge_platform_draft(
    product: dict[str, Any],
    platform: str,
    *,
    copy_inputs: bool = True,
) -> dict[str, Any]:
    # _draft_sources 返回的 current 已保证所有权独立，后续映射与 SKU 规范化无需重复整棵深拷贝。
    current = _apply_source_mappings_to_draft(
        product,
        platform,
        _draft_sources(product, platform, copy_inputs=copy_inputs),
        copy_inputs=False,
    )
    platform_values = []
    for item in normalize_list(
        current.get("platforms")
        or current.get("platforms_json")
    ):
        value = str(item or "").strip().lower()
        if value in PLATFORMS and value not in platform_values:
            platform_values.append(value)
    current["platform"] = platform
    current["platforms"] = platform_values or [platform]
    current["draft_id"] = str(
        current.get("draft_id")
        or current.get("draftId")
        or ""
    ).strip()
    current["product_id"] = str(
        current.get("product_id")
        or product.get("product_id")
        or ""
    ).strip()
    current["source_product_id"] = str(
        current.get("source_product_id")
        or current.get("sourceProductId")
        or current["product_id"]
    ).strip()
    current["enabled"] = bool(current.get("enabled", True))
    current["site"] = str(
        current.get("site")
        or current.get("site_id")
        or ""
    ).strip()
    current["category_id"] = str(
        current.get("category_id")
        or current.get("categoryId")
        or ""
    ).strip()
    current["description_category_id"] = str(
        current.get("description_category_id")
        or current.get("descriptionCategoryId")
        or ""
    ).strip()
    current["category_path"] = str(
        current.get("category_path")
        or current.get("categoryPath")
        or ""
    ).strip()
    current["global_title"] = str(
        current.get("global_title")
        or current.get("globalTitle")
        or ""
    ).strip()
    current.setdefault("video_asset_ids", [])
    current["images"] = normalize_draft_image_refs(current.get("images"))
    current["search_terms"] = normalize_list(
        current.get("search_terms")
        or current.get("searchTerms")
    )
    current["copy_warnings"] = normalize_list(
        current.get("copy_warnings")
        or current.get("copyWarnings")
    )
    current["validation_errors"] = normalize_validation_errors(
        current.get("validation_errors")
        if isinstance(current.get("validation_errors"), list)
        else current.get("validationErrors")
        if isinstance(current.get("validationErrors"), list)
        else []
    )
    current["attributes"] = current.get("attributes") if isinstance(current.get("attributes"), dict) else {}
    pricing = (
        _invalidate_legacy_pricing_targets(
            _canonical_pricing_mapping(current.get("pricing"))
        )
        if isinstance(current.get("pricing"), dict)
        else {}
    )
    merged_pricing = default_pricing(platform)
    merged_pricing.update({key: value for key, value in pricing.items() if key in merged_pricing and value not in (None, "")})
    merged_pricing["platform"] = platform
    current["pricing"] = merged_pricing
    current["allow_gtin_exemption"] = bool(
        current.get("allow_gtin_exemption")
        or current.get("allowGtinExemption")
        or current.get("gtin_exempt")
    )
    current["sale_terms"] = (
        current.get("sale_terms")
        if isinstance(current.get("sale_terms"), list)
        else current.get("saleTerms")
        if isinstance(current.get("saleTerms"), list)
        else current.get("warranty")
        if isinstance(current.get("warranty"), list)
        else []
    )
    current["guarantee_period"] = current.get("guarantee_period") if isinstance(current.get("guarantee_period"), dict) else {}
    current["shipping"] = (
        current.get("shipping")
        if isinstance(current.get("shipping"), dict)
        else {}
    )
    current["publish_status"] = str(
        current.get("publish_status")
        or current.get("publishStatus")
        or ""
    ).strip()
    raw_targets = (
        current.get("target_sites")
        if isinstance(current.get("target_sites"), list)
        else current.get("targetSites")
        if isinstance(current.get("targetSites"), list)
        else []
    )
    normalized_targets = [
        normalize_draft_target_site(item, platform)
        for item in raw_targets
        if isinstance(item, dict)
    ]
    identity_defaults = {
        "platform": current.get("platform") or platform,
        "site": current.get("site") or current.get("site_id") or "",
    }
    current["target_sites"] = normalized_targets or [
        normalize_draft_target_site(
            {},
            platform,
            identity_defaults,
        )
    ]
    primary_target = current["target_sites"][0]
    primary_platform = str(
        primary_target.get("platform") or ""
    ).strip().lower()
    if primary_platform != platform:
        raise ValueError(
            "草稿 primary target 与草稿平台不一致："
            f"{primary_platform or '<empty>'} != {platform}"
        )
    current["site"] = str(primary_target.get("site") or "").strip()
    current["language"] = str(primary_target.get("language") or "").strip()
    for field, alias in (
        ("category_precheck", "categoryPrecheck"),
        ("last_precheck", "lastPrecheck"),
        ("last_precheck_target", "lastPrecheckTarget"),
        ("last_publish_task", "lastPublishTask"),
    ):
        current[field] = (
            current.get(field)
            if isinstance(current.get(field), dict)
            else current.get(alias)
            if isinstance(current.get(alias), dict)
            else {}
        )
    primary_block = normalize_category_block(primary_target.get("category_block"))
    root_block = normalize_category_block(
        current.get("category_block")
        if isinstance(current.get("category_block"), dict)
        else current.get("categoryBlock")
    )
    if not normalized_targets and root_block and not primary_block:
        primary_target["category_block"] = deepcopy(root_block)
        primary_block = deepcopy(root_block)
    current["category_block"] = primary_block or (
        {} if primary_target.get("category_id") else root_block
    )
    for field in ("last_precheck", "category_precheck"):
        current[field] = normalize_precheck(current[field])
    # target_sites[] 是平台类目内容的唯一事实来源。根类目字段只是首个
    # （primary）目标的派生投影，不能保留编辑器当前选中兄弟市场的值；
    # 否则会形成 platform=yandex、category_id=Ozon 的混合草稿。根状态与
    # 校验结果仍表示整份多市场草稿，不在这里改写。
    for field in _PRIMARY_TARGET_ROOT_FIELDS:
        current[field] = deepcopy(primary_target[field])
    current["ai_copy_ready"] = bool(
        current.get("ai_copy_ready")
        or current.get("aiCopyReady")
    )
    for field, alias in (
        ("copy_generated_at", "copyGeneratedAt"),
        ("copy_source", "copySource"),
        ("copy_operation_key", "copyOperationKey"),
        ("created_at", "createdAt"),
        ("updated_at", "updatedAt"),
    ):
        current[field] = str(
            current.get(field)
            or current.get(alias)
            or ""
        ).strip()
    raw_copy_sku_ids = (
        current.get("copy_sku_ids")
        if isinstance(current.get("copy_sku_ids"), list)
        else current.get("copySkuIds")
    )
    current["copy_sku_ids"] = list(
        dict.fromkeys(
            str(item or "").strip()
            for item in (raw_copy_sku_ids if isinstance(raw_copy_sku_ids, list) else [])
            if str(item or "").strip()
        )
    )
    raw_copy_basis = (
        current.get("copy_basis")
        if isinstance(current.get("copy_basis"), dict)
        else current.get("copyBasis")
    )
    current["copy_basis"] = normalize_copy_basis(raw_copy_basis)
    current["sku_items"] = normalize_draft_skus(
        current.get("sku_items"),
        product.get("sku_items", []),
        current["draft_id"],
        copy_inputs=False,
    )
    grouping = current.get("grouping") if isinstance(current.get("grouping"), dict) else {}
    mode = str(grouping.get("mode") or "combined")
    if mode not in {"combined", "separate"}:
        raise ValueError("不支持的 SKU 分组方式")
    current["grouping"] = {"mode": mode, "name": str(grouping.get("name") or current.get("title") or "").strip()}
    return _canonical_platform_draft_output(current)


def normalize_platform_draft(
    draft: dict[str, Any] | None,
    platform: str,
    product_context: dict[str, Any] | None = None,
    *,
    copy_inputs: bool = True,
) -> dict[str, Any]:
    """Canonicalize a standalone draft at every persistence boundary.

    Current HTTP boundary aliases are normalized here; the returned mapping
    contains only ``PlatformDraft`` fields.
    """
    platform_key = str(platform or "").strip().lower()
    if platform_key not in PLATFORMS:
        raise ValueError(f"不支持的平台：{platform_key or '<empty>'}")
    if copy_inputs:
        product = (
            {
                key: deepcopy(val)
                for key, val in product_context.items()
                if key != "drafts"
            }
            if isinstance(product_context, dict)
            else {}
        )
        drafts = {
            platform_key: deepcopy(draft) if isinstance(draft, dict) else {}
        }
    else:
        product = (
            {key: val for key, val in product_context.items() if key != "drafts"}
            if isinstance(product_context, dict)
            else {}
        )
        drafts = {platform_key: draft if isinstance(draft, dict) else {}}
    product["drafts"] = drafts
    migrate_sku_image_addresses(product)
    return _merge_platform_draft(product, platform_key, copy_inputs=False)


def _merge_collect_diagnostics(existing: dict[str, Any] | None, incoming: dict[str, Any] | None) -> dict[str, Any]:
    merged = default_collect_diagnostics()
    existing = existing if isinstance(existing, dict) else {}
    incoming = incoming if isinstance(incoming, dict) else {}
    merged.update({key: value for key, value in existing.items() if key in merged and value not in (None, "")})
    for key, value in incoming.items():
        if key not in merged:
            merged[key] = deepcopy(value)
            continue
        if isinstance(merged[key], bool):
            merged[key] = bool(value)
        elif isinstance(merged[key], int):
            try:
                merged[key] = int(value)
            except Exception:
                pass
        elif value not in (None, ""):
            merged[key] = deepcopy(value)
    return merged


def merge_source_partial_result(
    product: dict[str, Any] | None,
    source_updates: dict[str, Any] | None,
    diagnostics_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    normalized = normalize_product_model(product or {})
    source = deepcopy(normalized.get("source") or default_source())
    updates = source_updates if isinstance(source_updates, dict) else {}
    if updates.get("image_pool"):
        # 重新采集不得移除人工素材或仍被商品/草稿引用的资产。
        referenced = {row.get("image_asset_id") for row in normalized.get("sku_items", [])}
        for draft in normalized.get("drafts", {}).values():
            referenced.update(ref.get("asset_id") for ref in draft.get("images", []))
            referenced.update((row.get("overrides") or {}).get("image_asset_id") for row in draft.get("sku_items", []))
        incoming_pool = deepcopy(updates["image_pool"])
        incoming_ids = {item.get("id") for item in incoming_pool}
        retained = [item for item in source.get("image_pool", []) if item.get("id") not in incoming_ids
                    and (item.get("id") in referenced or item.get("origin") not in SOURCE_IMAGE_ORIGINS)]
        updates = {**updates, "image_pool": incoming_pool + retained}
    diagnostics = diagnostics_updates if isinstance(diagnostics_updates, dict) else updates.get("collect_diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    try:
        diagnostics_image_count = int(diagnostics.get("images_found_count") or 0)
    except (TypeError, ValueError):
        diagnostics_image_count = 0
    has_incoming_images = bool(updates.get("images")) or bool(updates.get("image_pool"))
    should_clear_collect_images = (
        not has_incoming_images
        and bool(diagnostics)
        and not bool(diagnostics.get("success"))
        and diagnostics_image_count <= 0
        and (bool(diagnostics.get("error_code")) or "images_found_count" in diagnostics)
    )

    def apply_if_present(target: dict[str, Any], key: str, value: Any) -> None:
        if value in (None, "", [], {}):
            return
        if isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            for nested_key, nested_value in value.items():
                if nested_value in (None, "", [], {}):
                    continue
                target[key][nested_key] = deepcopy(nested_value)
            return
        if isinstance(value, list):
            if value:
                target[key] = deepcopy(value)
            return
        target[key] = deepcopy(value)

    for field in ["source_url", "source_platform", "title", "price", "currency", "weight_kg", "product_weight_kg", "package_weight_kg", "material", "brand", "model", "sku", "collect_status"]:
        apply_if_present(source, field, updates.get(field))
    for field in ["images", "image_pool", "package_contents", "variants", "skus", "collect_logs"]:
        apply_if_present(source, field, updates.get(field))
    if diagnostics.get("success") and isinstance(updates.get("source_videos"), list):
        source["source_videos"] = normalize_source_videos(updates["source_videos"])
    else:
        apply_if_present(source, "source_videos", normalize_source_videos(updates.get("source_videos")))
    if diagnostics.get("success") and isinstance(updates.get("skus"), list):
        source["skus"] = deepcopy(updates["skus"])
    if diagnostics.get("success") and isinstance(updates.get("attributes"), dict):
        # 成功采集是新的来源快照；人工属性另有归属，不保留来源已删除的噪声。
        source["attributes"] = deepcopy(updates["attributes"])
    else:
        apply_if_present(source, "attributes", updates.get("attributes"))
    apply_if_present(source, "dimensions", updates.get("dimensions"))
    apply_if_present(source, "package_dimensions", updates.get("package_dimensions"))
    source["attribute_matches"] = infer_source_attribute_matches(source.get("attributes"))
    if should_clear_collect_images:
        kept_pool: list[dict[str, Any]] = []
        for item in source.get("image_pool") if isinstance(source.get("image_pool"), list) else []:
            if not isinstance(item, dict):
                continue
            origin = text_or_empty(item.get("origin")) or "source"
            if origin not in SOURCE_IMAGE_ORIGINS:
                kept_pool.append(deepcopy(item))
        source["image_pool"] = kept_pool
        source["images"] = []
        kept_asset_ids = {
            asset_id
            for item in kept_pool
            for asset_id in [text_or_empty(item.get("id") or item.get("asset_id"))]
            if asset_id
        }
        kept_image_refs = {
            ref
            for item in kept_pool
            for ref in [text_or_empty(item.get("url") or item.get("path") or item.get("preview_url"))]
            if ref
        }
        drafts = normalized.get("drafts") if isinstance(normalized.get("drafts"), dict) else {}
        for draft in drafts.values():
            if not isinstance(draft, dict):
                continue
            draft["images"] = [
                ref
                for ref in normalize_draft_image_refs(draft.get("images"))
                if text_or_empty(ref.get("asset_id")) in kept_asset_ids
            ] if kept_asset_ids else []
        for sku_item in normalized.get("sku_items", []):
            if text_or_empty(sku_item.get("image_asset_id")) not in kept_asset_ids:
                sku_item["image_asset_id"] = ""
        for sku_item in source.get("skus", []):
            if text_or_empty(sku_item.get("image")) not in kept_image_refs:
                sku_item["image"] = ""
    if isinstance(source.get("image_pool"), list):
        source["images"] = image_pool_refs(
            normalize_image_pool(source["image_pool"], "source"),
            SOURCE_IMAGE_ORIGINS,
        ) or source.get("images", [])

    current_diag = source.get("collect_diagnostics") if isinstance(source.get("collect_diagnostics"), dict) else default_collect_diagnostics()
    source["collect_diagnostics"] = _merge_collect_diagnostics(current_diag, diagnostics_updates or updates.get("collect_diagnostics"))

    normalized["source"] = source
    normalized["name"] = str(source.get("title") or normalized.get("name") or "").strip()
    normalized["brand"] = str(source.get("brand") or normalized.get("brand") or "").strip()
    normalized["model"] = str(source.get("model") or normalized.get("model") or "").strip()
    normalized["sku"] = str(source.get("sku") or normalized.get("sku") or "").strip()
    if updates.get("title") or "skus" in updates:
        normalized["sku_items"] = merge_collected_skus(normalized.get("sku_items"), source)
    normalized["materials"] = normalize_list(normalized.get("materials") or [source.get("material")])
    normalized["package_includes"] = normalize_list(normalized.get("package_includes") or source.get("package_contents"))
    normalized["weight_kg"] = str(normalized.get("weight_kg") or source.get("weight_kg") or "").strip()
    derive_package_estimates(normalized)
    normalized["collect_status"] = str(normalized.get("collect_status") or source.get("collect_status") or "").strip()
    normalized["collect_logs"] = deepcopy(normalized.get("collect_logs") or source.get("collect_logs") or [])
    dimensions = source.get("dimensions") if isinstance(source.get("dimensions"), dict) else {}
    if any(str(dimensions.get(part) or "").strip() for part in ["length_cm", "width_cm", "height_cm"]):
        normalized["dimensions"] = " x ".join(
            str(dimensions.get(part) or "").strip() for part in ["length_cm", "width_cm", "height_cm"] if str(dimensions.get(part) or "").strip()
        ) + (" cm" if all(str(dimensions.get(part) or "").strip() for part in ["length_cm", "width_cm", "height_cm"]) else "")
    return _canonical_product_output(normalized)


def normalize_product_model(product: dict[str, Any] | None) -> dict[str, Any]:
    incoming = deepcopy(product or {})
    if incoming.get("schema_version") == 4:
        keys = list((incoming.get("drafts") or {}).keys())
        incoming, migrated, _ = migrate_source_facts(incoming, list((incoming.get("drafts") or {}).values()))
        incoming["drafts"] = dict(zip(keys, migrated))
    migrate_sku_image_addresses(incoming)
    _reject_removed_product_fields(incoming)
    raw_schema_version = incoming.get("schema_version")
    if raw_schema_version not in (None, ""):
        try:
            incoming_schema_version = int(raw_schema_version)
        except (TypeError, ValueError) as exc:
            raise ValueError("产品 schema_version 必须是整数") from exc
        if incoming_schema_version != PRODUCT_SCHEMA_VERSION:
            raise ValueError(
                "产品 schema_version "
                f"{incoming_schema_version} 不符合当前版本 "
                f"{PRODUCT_SCHEMA_VERSION}，拒绝降级写入或读取"
            )
    normalized = default_product_model()
    normalized.update({key: value for key, value in incoming.items() if key not in {"source", "drafts"}})
    normalized["schema_version"] = PRODUCT_SCHEMA_VERSION
    normalized["product_id"] = str(
        incoming.get("product_id") or ""
    ).strip()
    normalized["upc"] = str(
        incoming.get("upc") or ""
    ).strip()
    normalized["sku_items"] = normalize_product_skus(incoming.get("sku_items", []))
    normalized["source"] = _merge_source(incoming)
    draft_input = deepcopy(incoming)
    draft_input["source"] = normalized["source"]
    normalized["drafts"] = {
        platform: _merge_platform_draft(draft_input, platform)
        for platform in PLATFORMS
    }

    normalized["name"] = str(normalized["source"].get("title") or normalized.get("name") or "").strip()
    category_match = normalized["source"].get("attribute_matches", {}).get("category") if isinstance(normalized["source"].get("attribute_matches"), dict) else {}
    normalized["category"] = str(normalized.get("category") or (category_match.get("value") if isinstance(category_match, dict) else "") or "").strip()
    normalized["materials"] = normalize_list(normalized.get("materials") or [normalized["source"].get("material")])
    normalized["package_includes"] = normalize_list(normalized.get("package_includes") or normalized["source"].get("package_contents"))
    derive_package_estimates(normalized)

    normalized["collect_status"] = str(normalized.get("collect_status") or normalized["source"].get("collect_status") or "").strip()
    normalized["collect_logs"] = deepcopy(normalized.get("collect_logs") or normalized["source"].get("collect_logs") or [])
    if not isinstance(normalized["source"].get("collect_diagnostics"), dict):
        normalized["source"]["collect_diagnostics"] = default_collect_diagnostics()
    else:
        normalized["source"]["collect_diagnostics"] = _merge_collect_diagnostics(default_collect_diagnostics(), normalized["source"].get("collect_diagnostics"))

    return _canonical_product_output(normalized)


def apply_copy_payload_to_draft(
    draft: dict[str, Any],
    target_market: str,
    copy: dict[str, Any],
    *,
    product: dict[str, Any] | None = None,
    generated_at: str = "",
    operation_key: str = "",
    expected_sku_facts: dict[str, str] | None = None,
    title_limit: int | None = None,
) -> None:
    """将本地化文案结果、运营告警与 Yandex/Ozon 逐 SKU 标题应用到草稿，并写入 copy_basis。

    在写前严格校验：
    1. 若提供 expected_sku_facts 且当前影响文案的 SKU 事实发生漂移，拒绝用旧结果覆盖；
    2. 逐 SKU 标题平台（Yandex/Ozon）多 SKU 场景下若 sku_titles 缺漏、为空、重复、含未知 ID 或超长，
       拒绝写入，且不得清空已有 sku_title 或打上覆盖标记。
    """
    target_key = str(target_market or draft.get("platform") or "").strip().lower()
    language = str(copy.get("language") or draft.get("language") or "").strip()
    title = str(copy.get("title") or "").strip()
    description = str(copy.get("description") or "").strip()
    if not title or not description:
        raise ValueError("文案结果缺少有效标题或描述，拒绝写入。")

    if product is not None:
        selected_sku_ids = [
            str(fact.get("id") or "").strip()
            for fact, _row in selected_active_sku_pairs(product, draft)
            if str(fact.get("id") or "").strip()
        ]
    else:
        selected_sku_ids = [
            str(row.get("sku_id") or "").strip()
            for row in (draft.get("sku_items") if isinstance(draft.get("sku_items"), list) else [])
            if isinstance(row, dict) and row.get("selected") and str(row.get("sku_id") or "").strip()
        ]
    selected_sku_ids = list(dict.fromkeys(selected_sku_ids))

    current_sku_facts: dict[str, str] | None = None
    if product is not None:
        # 漂移核对使用草稿原有语言（不把生成结果细化后的语言如 es -> es-MX 误判为草稿漂移）。
        current_sku_facts = build_sku_copy_facts(
            product,
            draft,
            platform=target_key,
            language=str(draft.get("language") or language).strip(),
        )
    if expected_sku_facts is not None:
        comparable_current = (
            current_sku_facts
            if current_sku_facts is not None
            else build_sku_copy_facts(
                product,
                draft,
                platform=target_key,
                language=str(draft.get("language") or language).strip(),
            )
        )
        if comparable_current != dict(expected_sku_facts):
            raise ValueError(
                "文案生成期间草稿 SKU 选择或影响文案的规格/组合事实已变化，已拒绝旧结果覆盖，请重新生成文案。"
            )

    sku_titles: dict[str, str] = {}
    if target_key in PER_SKU_TITLE_PLATFORMS:
        require_all = len(selected_sku_ids) >= 2
        sku_titles = validate_generated_sku_titles(
            copy.get("sku_titles"),
            selected_sku_ids,
            require_all=require_all,
            title_limit=title_limit,
        )

    draft.update(
        {
            "title": title,
            "description": description,
            "search_terms": normalize_list(copy.get("search_keywords")),
            "copy_warnings": normalize_list(copy.get("warnings")),
            "language": language,
            "copy_source": "ai",
            "copy_generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
            "copy_sku_ids": list(selected_sku_ids),
            **({"copy_operation_key": operation_key} if operation_key else {}),
        }
    )
    if "global_title" in copy:
        draft["global_title"] = str(copy.get("global_title") or "").strip()
    if target_key in PER_SKU_TITLE_PLATFORMS and isinstance(draft.get("sku_items"), list):
        for row in draft["sku_items"]:
            if not isinstance(row, dict) or not row.get("selected"):
                continue
            sku_id = str(row.get("sku_id") or "").strip()
            row["title"] = sku_titles.get(sku_id, "")
    if product is not None:
        draft["copy_basis"] = build_copy_basis(
            product,
            draft,
            platform=target_key,
            language=language,
            review_mode="generated",
        )
