# -*- coding: utf-8 -*-
from __future__ import annotations

import re
import urllib.parse
from typing import Any

from erp_web.context import get_context
from erp_web.product_model import (
    default_collect_diagnostics,
    merge_source_partial_result,
)
from erp_web.schemas.collection import ExtensionSnapshotInput

from erp_web.services.desktop_connection_service import call_desktop, DesktopUnavailable
from erp_web.services.desktop_collection_service import apply_uploaded_assets
from .source_collect_1688_api import collect_1688_product_via_api
from erp_shared.collection import VERIFICATION_REASONS
from .source_collect_verification import same_collection_page, waiting_verification_result
from .source_sites import parse_source_snapshot, source_site
from .collect_helpers import (
    apply_claimed_platform_drafts,
    collect_error_code,
    collect_time_iso,
    detect_source_platform,
    finalize_collect_diagnostics,
    normalize_collect_mode,
    normalize_collect_source_images,
    parse_collect_urls,
    snapshot_field_flags,
)
from .image_pool_core import current_image_pool, current_source_images


def collect_source_product(
    url: str,
    mode: str = "browser",
    platform: str | None = None,
    claim_platforms: list[str] | None = None,
) -> dict[str, Any]:
    url = str(url or "").strip()
    if not url:
        raise RuntimeError("请先输入商品链接。")

    platform_detected = (platform or detect_source_platform(url)).lower() or "unknown"
    if normalize_collect_mode(mode) == "api":
        if not source_site(platform_detected).supports_api_collect:
            raise ValueError("API 采集仅支持 1688 商品链接。")
        return collect_1688_product_via_api(url, claim_platforms)
    return collect_browser_url(
        product_url=url, platform_hint=platform_detected,
        claim_platforms=claim_platforms, open_url=True,
    )


def collect_batch_products(
    urls: Any,
    mode: str = "browser",
    platform: str | None = None,
    platforms: list[str] | None = None,
) -> dict[str, Any]:
    mode = normalize_collect_mode(mode)
    parsed_urls = parse_collect_urls(urls)
    items: list[dict[str, Any]] = []
    waiting = False
    for url in parsed_urls:
        detected = (platform or detect_source_platform(url)).lower() or "unknown"
        row = {
            "url": url,
            "platform": detected,
            "status": "pending",
            "ok": False,
            "title": "",
            "image": "",
            "error": "",
            "error_code": "",
            "next_action": "",
            "product_id": "",
            "product": None,
        }
        if waiting:
            items.append(row)
            continue
        try:
            result = collect_source_product(url, mode, detected, platforms)
            product = result.get("product") if isinstance(result.get("product"), dict) else {}
            source = product.get("source") if isinstance(product.get("source"), dict) else {}
            image_pool = current_image_pool(product)
            diagnostics = result.get("diagnostics") if isinstance(result.get("diagnostics"), dict) else {}
            waiting = result.get("status") == "waiting_verification"
            if waiting:
                row["verification"] = result["verification"]
            row.update(
                {
                    "status": "waiting_verification" if waiting else "success" if result.get("ok") else ("partial" if diagnostics.get("partial_success") else "failed"),
                    "ok": bool(result.get("ok")),
                    "title": str(source.get("title") or product.get("name") or ""),
                    "image": str((image_pool[0] if image_pool else {}).get("preview_url") or (image_pool[0] if image_pool else {}).get("url") or ""),
                    "error": str(result.get("error") or ""),
                    "error_code": str(diagnostics.get("error_code") or ""),
                    "next_action": str(result.get("next_action") or diagnostics.get("next_action") or ""),
                    "product_id": str(product.get("product_id") or ""),
                    "product": product,
                }
            )
        except Exception as exc:
            row.update(
                {
                    "status": "failed",
                    "error": str(exc),
                    "error_code": "COLLECT_FAILED",
                    "next_action": "请检查商品链接及采集浏览器的登录状态后重试。",
                }
            )
        items.append(row)
    return {
        "ok": True,
        "total": len(items),
        "success_count": sum(1 for item in items if item["status"] == "success"),
        "partial_count": sum(1 for item in items if item["status"] == "partial"),
        "failed_count": sum(1 for item in items if item["status"] == "failed"),
        "items": items,
        "productsIndex": get_context().products.load_products_index(),
    }


def collect_browser_url(
    product_url: str, platform_hint: str = "",
    claim_platforms: list[str] | None = None,
    browser_tab_id: str = "", open_url: bool = False,
) -> dict[str, Any]:
    original_product = get_context().products.load_product()
    started_at = collect_time_iso()
    status = {}
    try:
        facts = call_desktop('collect.read', {
            'platform_hint': platform_hint, 'product_url': product_url,
            'browser_tab_id': browser_tab_id, 'open_url': open_url,
        }, timeout=900)
        snapshot = facts['snapshot']
        status = facts.get('browserStatus') or {}
        final_url = str(snapshot.get("final_url") or snapshot.get("url") or product_url or "")
        original_product = get_context().products.collection_product(product_url or final_url)
        html_text = str(snapshot.get("html") or "")
        text = str(snapshot.get("text") or "")
        title = str(snapshot.get("title") or snapshot.get("page_title") or "")
        platform_detected = (detect_source_platform(product_url or final_url) or platform_hint or detect_source_platform(title) or "unknown").lower()
        site = source_site(platform_detected)
        diagnostics = default_collect_diagnostics()
        diagnostics.update(
            {
                "collect_mode": "browser_debugging",
                "source_url": product_url or final_url,
                "normalized_url": final_url,
                "platform_detected": platform_detected,
                "started_at": started_at,
                "finished_at": collect_time_iso(),
                "final_url": final_url,
                "page_title": title,
                "html_snapshot_path": str(snapshot.get("html_snapshot_path") or ""),
                "screenshot_path": str(snapshot.get("screenshot_path") or ""),
                "browser_connected": True,
                "debug_port": status.get("port"),
                "tab_url": final_url,
                "tab_title": title,
            }
        )
        page_diagnostics, error_reason = site.diagnose(
            final_url,
            html_text,
            text,
            title,
            detect_slider=True,
            expected_product_url=product_url,
        )
        if snapshot.get("verification_reason") in VERIFICATION_REASONS:
            error_reason = snapshot["verification_reason"]
            page_diagnostics["is_login_page"] = error_reason == "LOGIN"
            page_diagnostics["is_captcha_page"] = error_reason in {"CAPTCHA", "SLIDER", "ROBOT"}
            page_diagnostics["is_security_check_page"] = error_reason != "LOGIN"
        diagnostics.update(page_diagnostics)
        waiting = waiting_verification_result(snapshot, product_url or final_url, platform_detected, diagnostics, error_reason)
        if waiting:
            return {**waiting, "browserStatus": status}
        if browser_tab_id and not same_collection_page(product_url, final_url):
            raise RuntimeError("TAB_NOT_ACCESSIBLE：原标签页已离开目标商品，请返回商品页后重试。")
        parsed = parse_source_snapshot(site.key, snapshot, final_url)
        source_updates = parsed.get("source") if isinstance(parsed.get("source"), dict) else {}
        source_updates = apply_uploaded_assets(source_updates, facts.get('uploaded_assets') or {})
        source_updates = normalize_collect_source_images(source_updates, platform_detected, "browser", claim_platforms)
        flags = snapshot_field_flags(source_updates)
        error_reason = site.quality_reason(flags, error_reason)
        diagnostics["error_code"] = collect_error_code(platform_detected, "browser", error_reason) if error_reason else ""
        diagnostics["error_message"] = "浏览器采集成功" if not diagnostics["error_code"] else diagnostics["error_code"]
        diagnostics["partial_success"] = any([flags["title_found"], flags["images_found_count"], flags["dimensions_found"], flags["weight_found"]])
        diagnostics["success"] = bool(flags["title_found"] and not diagnostics["error_code"])
        diagnostics = finalize_collect_diagnostics(diagnostics, source_updates, platform_detected)
        merged = merge_source_partial_result(original_product, source_updates, diagnostics)
        if diagnostics["partial_success"]:
            merged["source"]["source_url"] = product_url or final_url
            merged["source"]["source_platform"] = platform_detected
            original_url = str((original_product.get("source") or {}).get("source_url") or "").strip()
            if final_url and not same_collection_page(original_url, final_url):
                merged.pop("product_id", None)
                merged.pop("id", None)
        merged["source"]["collect_status"] = "success" if diagnostics["success"] else ("partial" if diagnostics["partial_success"] else "failed")
        merged["source"]["collect_logs"] = list(merged["source"].get("collect_logs") or [])
        merged["source"]["collect_logs"].append({"started_at": started_at, "finished_at": diagnostics["finished_at"], "mode": "browser_debugging", "platform": platform_detected, "success": diagnostics["success"], "partial_success": diagnostics["partial_success"], "error_code": diagnostics["error_code"], "error_message": diagnostics["error_message"]})
        merged["source"]["collect_diagnostics"] = diagnostics
        merged = apply_claimed_platform_drafts(merged, claim_platforms)
        saved = get_context().products.save_product(merged)
        return {"ok": diagnostics["success"], "product": saved, "imagePool": current_image_pool(saved), "sourceImages": current_source_images(saved), "productsIndex": get_context().products.load_products_index(), "diagnostics": diagnostics, "browserStatus": status, "error": "" if diagnostics["success"] else diagnostics["error_message"], "next_action": diagnostics.get("next_action", ""), "real_publish_called": False}
    except Exception as exc:
        message = str(exc)
        code = getattr(exc, "code", "") or ("NO_PRODUCT_TAB_FOUND" if "NO_PRODUCT_TAB_FOUND" in message else "TAB_NOT_ACCESSIBLE" if "TAB_NOT_ACCESSIBLE" in message else "REMOTE_DEBUGGING_NOT_CONNECTED")
        diagnostics = default_collect_diagnostics()
        diagnostics.update({"collect_mode": "browser_debugging", "started_at": started_at, "finished_at": collect_time_iso(), "success": False, "partial_success": False, "error_code": code, "error_message": message, "browser_connected": bool(status.get("connected")), "debug_port": status.get("port"), "next_action": "请确认采集浏览器中原商品页可访问，完成登录或验证码后重试该链接。", "checked_at": collect_time_iso()})
        # 目标页失效、快照失败等情况只返回诊断，不修改之前采集的商品。
        if isinstance(exc, DesktopUnavailable):
            diagnostics["next_action"] = message
        return {"ok": False, "product": original_product, "imagePool": current_image_pool(original_product), "productsIndex": get_context().products.load_products_index(), "diagnostics": diagnostics, "browserStatus": status, "error": message, "next_action": diagnostics["next_action"], "real_publish_called": False}


_OZON_SKU_URL_RE = re.compile(r"/product/(?:[^/?#]*-)?(\d{4,})/?$")


def _canonical_extension_url(url: str, platform: str) -> str:
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if platform == "ozon" and "/product/" in parsed.path:
        clean_path = parsed.path.rstrip("/") + "/"
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, clean_path, "", ""))
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _extract_ozon_sku_from_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    match = _OZON_SKU_URL_RE.search(parsed.path)
    return match.group(1) if match else ""


def _existing_extension_product(canonical_url: str, platform: str, sku: str) -> dict[str, Any]:
    products = get_context().products
    existing = products.collection_product(canonical_url)
    if existing.get("product_id") or platform != "ozon" or not sku.isdigit():
        return existing
    for row in products.load_product_list_rows():
        if str(row.get("source_platform") or "").lower() != "ozon":
            continue
        if _extract_ozon_sku_from_url(str(row.get("source_url") or "")) == sku:
            loaded = products.load_product_from_index(str(row.get("product_id") or ""), "")
            if loaded.get("product_id"):
                return loaded
    return existing


def collect_extension_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """接收浏览器选品插件手动推送的商品快照，下载图片入池并写入采集箱。"""

    snapshot = ExtensionSnapshotInput.model_validate(payload)
    started_at = collect_time_iso()
    platform_detected = (
        snapshot.platform.lower()
        or detect_source_platform(snapshot.source_url).lower()
        or "generic"
    )
    site = source_site(platform_detected)
    canonical_url = _canonical_extension_url(snapshot.source_url, platform_detected)
    sku = snapshot.sku or (_extract_ozon_sku_from_url(canonical_url) if platform_detected == "ozon" else "")
    original_product = _existing_extension_product(canonical_url, platform_detected, sku)
    already_existed = bool(original_product.get("product_id"))

    attributes = dict(snapshot.attributes)
    if snapshot.original_price and "原价" not in attributes:
        attributes["原价"] = f"{snapshot.original_price} {snapshot.currency}".strip()
    if sku and platform_detected == "ozon" and "Ozon SKU" not in attributes:
        attributes["Ozon SKU"] = sku

    source_updates: dict[str, Any] = {
        "source_platform": platform_detected,
        "source_url": canonical_url,
        "title": snapshot.title,
        "price": snapshot.price,
        "currency": snapshot.currency,
        "sku": sku,
        "brand": snapshot.brand,
        "model": snapshot.model,
        "material": snapshot.material,
        "weight_kg": snapshot.weight_kg,
        "dimensions": dict(snapshot.dimensions),
        "images": list(snapshot.images),
        "attributes": attributes,
        "package_contents": list(snapshot.package_contents),
        "skus": list(snapshot.skus),
        "variants": list(snapshot.variants),
    }
    source_updates = normalize_collect_source_images(
        source_updates,
        platform_detected,
        "extension",
        snapshot.claim_platforms or None,
    )
    flags = snapshot_field_flags(source_updates)
    error_reason = site.quality_reason(flags)
    diagnostics = default_collect_diagnostics()
    diagnostics.update(
        {
            "collect_mode": "browser_extension",
            "source_url": canonical_url,
            "normalized_url": canonical_url,
            "platform_detected": platform_detected,
            "started_at": started_at,
            "finished_at": collect_time_iso(),
            "final_url": canonical_url,
            "page_title": snapshot.title,
            "error_code": collect_error_code(platform_detected, "extension", error_reason) if error_reason else "",
            "error_message": "插件推送采集成功" if not error_reason else collect_error_code(platform_detected, "extension", error_reason),
            "partial_success": any([flags["title_found"], flags["images_found_count"], flags["dimensions_found"], flags["weight_found"]]),
            "success": bool(flags["title_found"] and not error_reason),
        }
    )
    diagnostics = finalize_collect_diagnostics(diagnostics, source_updates, platform_detected)

    merged = merge_source_partial_result(original_product, source_updates, diagnostics)
    merged["source"]["source_url"] = canonical_url
    merged["source"]["source_platform"] = platform_detected
    merged["source"]["collect_status"] = (
        "success" if diagnostics["success"] else ("partial" if diagnostics["partial_success"] else "failed")
    )
    merged["source"]["collect_logs"] = list(merged["source"].get("collect_logs") or [])
    merged["source"]["collect_logs"].append(
        {
            "started_at": started_at,
            "finished_at": diagnostics["finished_at"],
            "mode": "browser_extension",
            "platform": platform_detected,
            "success": diagnostics["success"],
            "partial_success": diagnostics["partial_success"],
            "error_code": diagnostics["error_code"],
            "error_message": diagnostics["error_message"],
        }
    )
    merged["source"]["collect_diagnostics"] = diagnostics
    merged = apply_claimed_platform_drafts(merged, snapshot.claim_platforms or None)
    saved = get_context().products.save_product(merged)
    image_pool = current_image_pool(saved)
    downloaded_count = sum(
        1
        for item in image_pool
        if isinstance(item, dict) and str(item.get("status") or "") == "ready"
    )
    return {
        "ok": bool(diagnostics["success"] or diagnostics["partial_success"]),
        "product_id": str(saved.get("product_id") or ""),
        "already_existed": already_existed,
        "title": str((saved.get("source") or {}).get("title") or saved.get("name") or ""),
        "source_url": str((saved.get("source") or {}).get("source_url") or canonical_url),
        "source_platform": platform_detected,
        "collect_status": str((saved.get("source") or {}).get("collect_status") or ""),
        "image_count": len(image_pool),
        "downloaded_image_count": downloaded_count,
        "diagnostics": diagnostics,
        "error": "" if diagnostics["success"] else diagnostics["error_message"],
        "next_action": diagnostics.get("next_action", ""),
    }


def collect_1688_payload_service(body: dict[str, Any]) -> dict[str, Any]:
    return collect_source_product(
        str(body.get('url') or ''),
        str(body.get('mode') or 'browser'),
        '1688',
        body.get('platforms'),
    )


__all__ = [
    "collect_1688_payload_service",
    "collect_batch_products",
    "collect_browser_url",
    "collect_extension_snapshot",
    "collect_source_product",
]
