# -*- coding: utf-8 -*-
from __future__ import annotations

import base64
import os
import re
import time
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from erp_web.context import AppContext, get_context
from erp_web.db import new_product_id
from erp_web.marketplace_registry import marketplace_site, MARKETPLACE_SPECS
from erp_web.schemas.collection import DraftClaimTarget
from erp_web.product_model import (
    PLATFORMS,
    SOURCE_IMAGE_ORIGINS,
    default_draft,
    draft_image_refs_from_pool,
    image_pool_refs,
    merge_source_partial_result,
    normalize_image_pool,
    normalize_draft_image_refs,
    normalize_platforms,
)
from erp_web.product_model.common import normalize_list
from erp_web.product_model.image_pool_model import normalize_image_pool_item
from erp_web.product_model.sku_image_model import ensure_source_image_asset
from erp_web.product_model.sku_model import new_draft_sku_rows
from erp_web.services import image_service
from erp_web.services.desktop_connection_service import desktop_unavailable_reason
from erp_web.services.local_urls import file_url
from erp_web.services.mercadolibre_target_contract import mercadolibre_sales_target_selectors
from erp_web.stores.product_store import (
    normalize_persisted_product_fields,
    normalize_product_fields,
)

from .source_sites import detect_source_site, source_site

def collect_time_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def normalize_collect_mode(mode: str) -> str:
    value = str(mode or "browser").strip().lower()
    if value in {"browser", "playwright", "browser-session", "browser_session"}:
        return "browser"
    if value == "api":
        return "api"
    raise ValueError("采集方式仅支持浏览器采集和 API 采集。")


def collect_platform_reason(mode, urls):
    if parse_collect_urls(urls) and normalize_collect_mode(mode) == "browser":
        return desktop_unavailable_reason()
    return ""


def detect_source_platform(url: str) -> str:
    return detect_source_site(url)


def _private_collect_descriptor(path: Path, flags: int) -> int:
    descriptor = os.open(path, flags, 0o600)
    if os.name != "nt":
        try:
            os.fchmod(descriptor, 0o600)
        except BaseException:
            os.close(descriptor)
            raise
    return descriptor


def _write_private_collect_text(path: Path, text: str) -> None:
    descriptor = _private_collect_descriptor(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
    )
    with os.fdopen(
        descriptor,
        "w",
        encoding="utf-8",
        errors="ignore",
    ) as output:
        output.write(text)


def _write_private_collect_bytes(path: Path, value: bytes) -> None:
    descriptor = _private_collect_descriptor(
        path,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_TRUNC
        | getattr(os, "O_BINARY", 0),
    )
    with os.fdopen(descriptor, "wb") as output:
        output.write(value)


def collect_debug_path(kind: str, suffix: str) -> Path:
    collect_debug_dir = get_context().paths.collect_debug_dir
    collect_debug_dir.mkdir(
        mode=0o700,
        parents=True,
        exist_ok=True,
    )
    if os.name != "nt":
        collect_debug_dir.chmod(0o700)
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    rand = os.urandom(4).hex()
    safe_kind = re.sub(r"[^A-Za-z0-9._-]+", "_", kind or "collect").strip("_") or "collect"
    safe_suffix = suffix if suffix.startswith(".") else f".{suffix.lstrip('.')}"
    return collect_debug_dir / f"{stamp}_{safe_kind}_{rand}{safe_suffix}"


def write_collect_debug_html(url: str, html: str, platform: str = "collect") -> str:
    path = collect_debug_path(platform, ".html")
    _write_private_collect_text(
        path,
        "\n".join(
            [
                "<!doctype html>",
                "<html><head><meta charset=\"utf-8\"><title>collect snapshot</title></head><body>",
                f"<pre>URL: {url}</pre>",
                "<hr>",
                html,
                "</body></html>",
            ]
        ),
    )
    return str(path)


def write_collect_debug_text(platform: str, text: str, suffix: str = ".txt") -> str:
    path = collect_debug_path(platform, suffix)
    _write_private_collect_text(path, text)
    return str(path)


def save_collect_snapshot_artifacts(
    platform: str,
    url: str,
    html: str = "",
    screenshot_base64: str = "",
    text: str = "",
) -> dict[str, str]:
    artifacts: dict[str, str] = {"html_snapshot_path": "", "screenshot_path": ""}
    if html:
        artifacts["html_snapshot_path"] = write_collect_debug_html(url, html, platform)
    elif text:
        artifacts["html_snapshot_path"] = write_collect_debug_text(platform, text, ".html.txt")
    if screenshot_base64:
        path = collect_debug_path(platform, ".png")
        try:
            _write_private_collect_bytes(
                path,
                base64.b64decode(screenshot_base64),
            )
            artifacts["screenshot_path"] = str(path)
        except Exception:
            artifacts["screenshot_path"] = ""
    return artifacts


def collect_debug_file_url(path: str) -> str:
    if not path:
        return ""
    return file_url(Path(path))


def is_1688_login_page(url: str, html: str, text: str, title: str) -> bool:
    return source_site("1688").login_check(url, html, text, title)


def is_1688_security_check_page(html: str, text: str) -> bool:
    return source_site("1688").captcha_check("", html, text, "")


def is_amazon_robot_check_page(url: str, html: str, text: str, title: str) -> bool:
    return source_site("amazon").captcha_check(url, html, text, title)


def is_amazon_region_blocked_page(html: str, text: str) -> bool:
    return source_site("amazon").region_check("", html, text, "")


def snapshot_field_flags(source: dict[str, Any]) -> dict[str, Any]:
    from erp_web.product_model.package_facts import can_allocate_product_dimensions_to_skus

    dimensions = source.get("dimensions") if isinstance(source.get("dimensions"), dict) else {}
    pkg_dimensions = source.get("package_dimensions") if isinstance(source.get("package_dimensions"), dict) else {}
    skus = [row for row in source.get("skus", []) if isinstance(row, dict)] if isinstance(source.get("skus"), list) else []
    packages = [row.get("package_dimensions") if isinstance(row.get("package_dimensions"), dict) else {} for row in skus]
    sku_products = [row.get("product_dimensions") if isinstance(row.get("product_dimensions"), dict) else {} for row in skus]

    def positive(value: Any) -> bool:
        try:
            number = Decimal(str(value))
            return number.is_finite() and number > 0
        except (InvalidOperation, ValueError):
            return False

    def has_edges(mapping: dict[str, Any]) -> bool:
        return all(positive(mapping.get(part)) for part in ("length_cm", "width_cm", "height_cm"))

    allocate = can_allocate_product_dimensions_to_skus(skus)
    source_prod_ok = has_edges(dimensions)
    source_pkg_ok = has_edges(pkg_dimensions)
    if skus:
        product_dimensions_found = all(has_edges(prod) or (allocate and source_prod_ok) for prod in sku_products)
        direct_pkg_found = all(has_edges(pkg) or (allocate and source_pkg_ok) for pkg in packages)
        dimensions_found = direct_pkg_found or product_dimensions_found
        any_supplier_origin = any(str(row.get("package_dimensions_origin") or "").lower() == "supplier" for row in skus)
        if direct_pkg_found:
            package_status = "declared" if (any_supplier_origin or source_pkg_ok) else "measured"
        elif product_dimensions_found:
            package_status = "derived"
        else:
            package_status = "missing"
        weight_found = all(
            positive(pkg.get("weight_kg"))
            or positive(prod.get("weight_kg"))
            or (allocate and (positive(source.get("package_weight_kg")) or positive(source.get("product_weight_kg")) or positive(source.get("weight_kg"))))
            for pkg, prod in zip(packages, sku_products)
        )
    else:
        product_dimensions_found = source_prod_ok
        direct_pkg_found = source_pkg_ok
        dimensions_found = direct_pkg_found or product_dimensions_found
        package_status = "declared" if direct_pkg_found else ("derived" if product_dimensions_found else "missing")
        weight_found = positive(source.get("package_weight_kg")) or positive(source.get("product_weight_kg")) or positive(source.get("weight_kg"))

    return {
        "images_found_count": len(normalize_list(source.get("images"))),
        "title_found": bool(str(source.get("title") or "").strip()),
        "price_found": bool(str(source.get("price") or "").strip()),
        "sku_found_count": len(skus),
        "dimensions_found": dimensions_found,
        "product_dimensions_found": product_dimensions_found,
        "package_dimensions_status": package_status,
        "weight_found": weight_found,
    }


def collect_field_summary(source: dict[str, Any]) -> dict[str, list[str]]:
    flags = snapshot_field_flags(source)
    collected: list[str] = []
    missing: list[str] = []
    checks = {
        "title": flags["title_found"],
        "price": flags["price_found"],
        "images": flags["images_found_count"] > 0,
        "skus": flags["sku_found_count"] > 0,
        "dimensions": flags["dimensions_found"],
        "weight": flags["weight_found"],
        "brand": bool(str(source.get("brand") or "").strip()),
    }
    for field, ok in checks.items():
        (collected if ok else missing).append(field)
    return {"collected_fields": collected, "missing_fields": missing}


def collect_next_action(platform: str, error_code: str) -> str:
    return source_site(platform).next_action(error_code)


def finalize_collect_diagnostics(diagnostics: dict[str, Any], source: dict[str, Any], platform: str) -> dict[str, Any]:
    flags = snapshot_field_flags(source)
    diagnostics.update(flags)
    diagnostics.update(collect_field_summary(source))
    diagnostics["next_action"] = collect_next_action(platform, str(diagnostics.get("error_code") or ""))
    if diagnostics.get("success"):
        missing_package = [label for field, label in (("dimensions", "包装长宽高"), ("weight", "包装重量")) if field in diagnostics["missing_fields"]]
        if missing_package:
            diagnostics["next_action"] = "采集已完成，本次未采到完整的" + "、".join(missing_package) + "。请在商品或草稿的 SKU 页补齐后再核价、发布。"
        elif flags.get("package_dimensions_status") == "derived":
            diagnostics["next_action"] = "采集已完成，已按产品尺寸估算包装区间，核价将按上端点保守计算；确认实测后可锁定。"
        elif flags.get("package_dimensions_status") == "declared":
            diagnostics["next_action"] = "采集已完成，已录入供应商申报包装（未核实），核价将按上端点保守计算；确认实测后可锁定。"
    diagnostics["checked_at"] = collect_time_iso()
    return diagnostics


def collect_error_code(platform: str, mode: str, reason: str = "") -> str:
    del mode  # 错误命名由采集源拥有；模式不再改变同一原因的语义。
    return source_site(platform).error_code(reason)


def current_browser_profile_name(platform: str) -> str:
    return source_site(platform).browser_profile


def collect_image_origin(platform: str, mode: str = "") -> str:
    platform = (platform or "").strip().lower()
    mode = (mode or "").strip().lower()
    if mode in {"extension", "manual", "html_import", "browser"}:
        return mode
    site = source_site(platform)
    if site.key != "generic":
        return site.key
    return "source"


def normalize_collect_source_images(source_updates: dict[str, Any], platform: str, mode: str = "", claim_platforms: list[str] | None = None) -> dict[str, Any]:
    source = deepcopy(source_updates if isinstance(source_updates, dict) else {})
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    refs: list[Any] = list(pool)
    if not refs:
        refs.extend(normalize_list(source.get("images")))
    # 完整保留公共主图、详情图与规格图；同一原图只入池一次。
    assets: list[dict[str, Any]] = []
    for index, item in enumerate(refs):
        if isinstance(item, str):
            asset_id = ensure_source_image_asset(assets, item)
            asset = next((value for value in assets if value["id"] == asset_id), None)
            if asset:
                asset.update({"selected": True, "is_main": index == 0, "is_sku": False, "usage": "main" if index == 0 else "detail"})
        else:
            asset = normalize_image_pool_item(item, index)
            original = asset.get("url") or asset.get("path")
            if re.fullmatch(r"img_\d+", asset["id"]) and original:
                stable: list[dict[str, Any]] = []
                asset["id"] = ensure_source_image_asset(stable, original)
            assets.append(asset)
    refs = assets
    for sku in source.get("skus", []):
        ensure_source_image_asset(refs, sku.get("image"))
    origin = collect_image_origin(platform, mode)
    platforms = normalize_platforms(claim_platforms)
    normalized_pool = image_service.materialize_image_values(
        get_context().paths.app_dir,
        refs,
        str(source.get("source_url") or source.get("title") or "collected"),
        platforms,
        origin,
    )
    if normalized_pool:
        source["image_pool"] = normalize_image_pool(normalized_pool, origin)
        source["images"] = image_pool_refs(
            source["image_pool"],
            SOURCE_IMAGE_ORIGINS,
        )
        if not source.get("images"):
            fallback_refs: list[str] = []
            for raw in refs:
                if isinstance(raw, dict):
                    value = str(raw.get("url") or raw.get("preview_url") or raw.get("path") or "").strip()
                else:
                    value = str(raw or "").strip()
                if value:
                    fallback_refs.append(value)
            source["images"] = fallback_refs[: len(source["image_pool"])]
    return source


def parse_collect_urls(value: Any) -> list[str]:
    if isinstance(value, list):
        raw_items = value
    else:
        raw_items = re.split(r"[\r\n,，\s]+", str(value or ""))
    urls: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        url = str(raw or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls


def apply_claimed_platform_drafts(product: dict[str, Any], claim_platforms: list[str] | None = None) -> dict[str, Any]:
    normalized = normalize_product_fields(product)
    source = normalized.get("source") if isinstance(normalized.get("source"), dict) else {}
    platforms = normalize_platforms(claim_platforms)
    if not platforms:
        return get_context().products.sync_product_workflow_statuses(
            normalized
        )
    placeholder_titles = {"", "-", "unknown", "draft title", "untitled", "未命名"}

    def use_existing(value: Any) -> bool:
        return str(value or "").strip().lower() not in placeholder_titles

    for platform in platforms:
        draft = default_draft(platform)
        normalized.setdefault("drafts", {})[platform] = draft
        if not isinstance(draft, dict):
            continue
        image_refs = draft_image_refs_from_pool(normalized, platform)
        draft["enabled"] = True
        draft["sku_items"] = new_draft_sku_rows(normalized.get("sku_items", []))
        draft["title"] = draft.get("title") if use_existing(draft.get("title")) else source.get("title") or normalized.get("name") or ""
        draft["images"] = normalize_draft_image_refs(draft.get("images")) or image_refs
        draft["status"] = "claimed"

    return get_context().products.sync_product_workflow_statuses(normalized)


def save_collection_result(
    source_updates: dict[str, Any],
    diagnostics: dict[str, Any],
    claim_platforms: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """各采集入口先取得资料，再按来源合并最新的商品主档。"""
    products = get_context().products
    url = diagnostics["source_url"]
    platform = diagnostics["platform_detected"]
    with products.collection_mutation(url) as original:
        existed = bool(original.get("product_id"))
        merged = merge_source_partial_result(original, source_updates, diagnostics)
        source = merged["source"]
        source["source_url"] = url
        source["source_platform"] = platform
        source["collect_status"] = (
            "success" if diagnostics["success"] else "partial" if diagnostics["partial_success"] else "failed"
        )
        source["collect_logs"] = list(source.get("collect_logs") or [])
        source["collect_logs"].append({
            "mode": diagnostics["collect_mode"], "platform": platform,
            **{key: diagnostics[key] for key in (
                "started_at", "finished_at", "success", "partial_success", "error_code", "error_message",
            )},
        })
        source["collect_diagnostics"] = diagnostics
        merged["collect_status"] = source["collect_status"]
        merged["collect_logs"] = source["collect_logs"]
        merged["in_library"] = True
        if not existed:
            merged["product_id"] = new_product_id()
        # 合并图片时需要草稿引用，但只有本次明确认领的平台才写入草稿。
        merged["drafts"] = {}
        if claim_platforms:
            merged = apply_claimed_platform_drafts(merged, claim_platforms)
        return products.save_product(merged), existed


def draft_copy_from_product(
    product: dict[str, Any],
    platform: str,
    *,
    prenormalized: bool = False,
) -> dict[str, Any]:
    normalized = product if prenormalized else normalize_product_fields(product)
    source = normalized.get("source") if isinstance(normalized.get("source"), dict) else {}
    product_id = str(normalized.get("product_id") or "").strip()
    draft = default_draft(platform)
    draft.update(
        {
            "enabled": True,
            "platform": platform,
            "platforms": [platform],
            "source_product_id": product_id,
            "sku_items": new_draft_sku_rows(normalized.get("sku_items", [])),
            "title": str(source.get("title") or normalized.get("name") or ""),
            "images": draft_image_refs_from_pool(normalized, platform),
            "status": "claimed",
        }
    )
    return draft


def _selected_market_groups(
    selected_markets: list[DraftClaimTarget],
    store_config: dict[str, Any],
) -> list[list[dict[str, Any]]]:
    if not isinstance(selected_markets, list) or not selected_markets:
        raise ValueError("请至少选择一个目标市场。")
    groups: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str]] = set()
    for raw in selected_markets:
        if not isinstance(raw, dict) or any(not isinstance(raw.get(key), str) for key in ("platform", "site", "language")):
            raise ValueError("目标市场必须包含平台、站点和语言。")
        platform = raw["platform"].strip().lower()
        site = raw["site"].strip()
        registered = marketplace_site(platform, site)
        if not site or not registered["code"] or registered["code"].lower() != site.lower() or (platform == "mercadolibre" and site.upper() == "CBT"):
            raise ValueError(f"无效的销售市场：{platform} · {site}。")
        language = registered["language"]
        if raw["language"].strip().lower() != language.lower():
            raise ValueError(f"市场 {platform} · {site} 的语言必须是 {language}。")
        site = registered["code"]
        key = (platform, site)
        if key in seen:
            continue
        seen.add(key)
        group = groups.setdefault(language.lower(), [])
        if platform == "mercadolibre":
            config = store_config.get("mercadolibre") or {}
            listing_model = str(config.get("listing_model") or "")
            if listing_model not in {"user_products", "traditional_global_items"}:
                raise ValueError("美客多店铺缺少有效刊登模式，请先验证店铺授权。")
            operations = [selector.split(":", 1)[1] for selector in mercadolibre_sales_target_selectors(
                config.get("marketplace_bindings"),
                listing_model=listing_model,
                require_user_products=listing_model == "user_products",
                language=language,
            ) if selector.split(":", 1)[0] == site]
            if not operations:
                raise ValueError(f"美客多市场 {site} 当前不可选，请刷新店铺授权后重试。")
            # 与市场选择器一致，默认优先采用 remote；后续仍可在草稿中调整。
            operation = min(operations, key=lambda value: (value != "remote", value))
            target = next((item for item in group if item["platform"] == platform), None)
            if target is None:
                target = {"platform": platform, "site": "CBT", "language": language, "sites_to_sell": []}
                group.append(target)
            target["sites_to_sell"].append({"site_id": site, "logistic_type": operation})
        else:
            group.append({"platform": platform, "site": site, "language": language})
    return list(groups.values())


def claim_products_to_markets(product_ids, targets=None, *, context=None):
    """AI 与市场选择器共用认领行为；全部市场从注册表和真实店铺绑定解析。"""
    active = context or get_context()
    if targets is None:
        config = active.config.load_store_config().get("mercadolibre") or {}
        listing_model = str(config.get("listing_model") or "")
        enabled_ml = {item.split(":", 1)[0] for item in mercadolibre_sales_target_selectors(
            config.get("marketplace_bindings"), listing_model=listing_model,
            require_user_products=listing_model == "user_products",
        )}
        targets = [{"platform": spec.key, "site": site["code"], "language": site["language"]}
                   for spec in MARKETPLACE_SPECS for site in spec.sites
                   if spec.key != "mercadolibre" or site["code"] in enabled_ml]
    return claim_products_to_platforms(product_ids, selected_markets=targets, context=active)


def claim_products_to_platforms(
    product_ids: list[str],
    platforms: list[str] | None = None,
    *,
    selected_markets: list[DraftClaimTarget] | None = None,
    include_indexes: bool = True,
    context: AppContext | None = None,
) -> dict[str, Any]:
    active_context = context or get_context()
    products = active_context.products
    if selected_markets is not None:
        groups = _selected_market_groups(selected_markets, active_context.config.load_store_config())
    else:
        # AI 认领与市场准备任务仍显式按平台创建；与采集箱共用复制及持久化流程。
        targets = normalize_platforms(platforms) or ["mercadolibre"]
        groups = [default_draft(platform)["target_sites"] for platform in targets if platform in PLATFORMS]
    targets = list(dict.fromkeys(target["platform"] for group in groups for target in group))
    if not groups:
        return {"ok": False, "claimed_count": 0, "items": [], "error": "没有可用的草稿目标"}
    items: list[dict[str, Any]] = []
    for product_id in dict.fromkeys(str(item or "").strip() for item in product_ids if str(item or "").strip()):
        loaded = active_context.db.load_product_model(
            product_id,
            include_drafts=False,
        )
        loaded_id = str(loaded.get("product_id") or "").strip() if isinstance(loaded, dict) else ""
        if not loaded or loaded_id != product_id:
            items.append({"product_id": product_id, "ok": False, "error": "商品不存在"})
            continue
        product = normalize_persisted_product_fields(loaded)
        draft_ids: list[str] = []
        for group in groups:
            primary = group[0]
            platform = primary["platform"]
            draft = draft_copy_from_product(product, platform, prenormalized=True)
            draft.update({
                "platforms": list(dict.fromkeys(target["platform"] for target in group)),
                "language": primary["language"],
                "site": primary["site"],
                "target_sites": deepcopy(group),
            })
            draft_id = active_context.db.upsert_draft_model(
                product_id,
                platform,
                draft,
            )
            if draft_id:
                draft_ids.append(draft_id)
        items.append(
            {
                "product_id": product_id,
                "source_product_id": product_id,
                "ok": bool(draft_ids),
                "platforms": targets,
                "draft_ids": draft_ids,
                "draft_statuses": {platform: "claimed" for platform in targets},
            }
        )
    return {
        "ok": True,
        "claimed_count": sum(1 for item in items if item.get("ok")),
        "draft_count": sum(len(item.get("draft_ids", [])) for item in items),
        "items": items,
        **({
            "productsIndex": products.load_products_index(),
            "draftsIndex": products.load_draft_list_rows(scope="all"),
        } if include_indexes else {}),
    }


def productImages_from_source(product: dict[str, Any]) -> list[str]:
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    refs = [str(item.get("url") or item.get("path") or item.get("preview_url") or "").strip() for item in pool if isinstance(item, dict)]
    return [item for item in refs if item] or normalize_list(source.get("images"))


__all__ = [
    "apply_claimed_platform_drafts",
    "claim_products_to_markets",
    "claim_products_to_platforms",
    "collect_error_code",
    "collect_field_summary",
    "collect_image_origin",
    "collect_next_action",
    "collect_time_iso",
    "detect_source_platform",
    "finalize_collect_diagnostics",
    "normalize_collect_mode",
    "collect_platform_reason",
    "normalize_collect_source_images",
    "parse_collect_urls",
    "productImages_from_source",
    "save_collection_result",
    "snapshot_field_flags",
]
