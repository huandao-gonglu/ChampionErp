# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Any

from erp_web.context import get_context
from erp_web.product_model import (
    default_collect_diagnostics,
    merge_source_partial_result,
)
from erp_web.schemas.collection import ExtensionSnapshotInput

from erp_web.services.desktop_connection_service import call_desktop, DesktopUnavailable
from erp_web.services.desktop_collection_service import apply_uploaded_assets
from .source_collect_1688_api import collect_1688_product_via_api, extract_1688_offer_id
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


def _existing_extension_1688_product(canonical_url: str, offer_id: str) -> dict[str, Any]:
    products = get_context().products
    existing = products.collection_product(canonical_url)
    if existing.get("product_id") or not offer_id.isdigit():
        return existing
    for row in products.load_product_list_rows():
        row_url = str(row.get("source_url") or "")
        row_platform = str(row.get("source_platform") or "").lower()
        if row_platform and row_platform != "1688" and "1688.com" not in row_url.lower():
            continue
        if extract_1688_offer_id(row_url) == offer_id:
            loaded = products.load_product_from_index(str(row.get("product_id") or ""), "")
            if loaded.get("product_id"):
                return loaded
    return existing


def _verification_error_message(reason: str) -> str:
    if reason == "LOGIN":
        return "当前 1688 页面尚未登录买家账号，请在 1688 页面登录后重新点击采集。"
    if reason == "SLIDER":
        return "当前 1688 页面触发了滑块验证，请完成验证后重新点击采集。"
    return "当前 1688 页面触发了安全验证，请完成验证后重新点击采集。"


def collect_extension_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """接收浏览器插件直接抓取的 1688 商品页 HTML 快照，复用统一 1688 解析器入库采集箱。"""

    snapshot = ExtensionSnapshotInput.model_validate(payload)
    started_at = collect_time_iso()
    offer_id = extract_1688_offer_id(snapshot.source_url)
    if not offer_id:
        raise ValueError("未能识别 1688 商品编号，请在 detail.1688.com/offer/{id}.html 商品详情页或有效商品卡片上点击采集。")
    canonical_url = f"https://detail.1688.com/offer/{offer_id}.html"
    final_url = snapshot.final_url or canonical_url
    site = source_site("1688")

    diagnostics = default_collect_diagnostics()
    diagnostics.update(
        {
            "collect_mode": "browser_extension",
            "source_url": canonical_url,
            "normalized_url": canonical_url,
            "platform_detected": "1688",
            "started_at": started_at,
            "finished_at": collect_time_iso(),
            "final_url": final_url,
            "page_title": snapshot.title,
        }
    )

    page_diagnostics, error_reason = site.diagnose(
        final_url,
        snapshot.html,
        snapshot.text,
        snapshot.title,
        detect_slider=True,
        expected_product_url=canonical_url,
    )
    if snapshot.frame_reason in VERIFICATION_REASONS:
        error_reason = snapshot.frame_reason
        page_diagnostics["is_login_page"] = error_reason == "LOGIN"
        page_diagnostics["is_captcha_page"] = error_reason in {"CAPTCHA", "SLIDER", "ROBOT"}
        page_diagnostics["is_security_check_page"] = error_reason != "LOGIN"
    diagnostics.update(page_diagnostics)

    if error_reason in VERIFICATION_REASONS:
        error_code = collect_error_code("1688", "extension", error_reason)
        message = _verification_error_message(error_reason)
        next_action = "请在 1688 商品详情页完成登录或安全验证后，再点击「采集入 ERP 采集箱」。"
        diagnostics.update(
            {
                "error_code": error_code,
                "error_message": message,
                "success": False,
                "partial_success": False,
                "next_action": next_action,
            }
        )
        return {
            "ok": False,
            "partial": False,
            "status": "verification_required",
            "verification_reason": error_reason,
            "error_code": error_code,
            "error": message,
            "next_action": next_action,
            "offer_id": offer_id,
            "source_url": canonical_url,
            "source_platform": "1688",
            "diagnostics": diagnostics,
        }

    if snapshot.final_url and not same_collection_page(canonical_url, final_url):
        error_code = "1688_REDIRECTED"
        message = "当前页面已跳转离开目标 1688 商品页，请打开商品详情页后重试。"
        next_action = "请确认页面已完整打开目标 1688 商品详情页。"
        diagnostics.update(
            {
                "error_code": error_code,
                "error_message": message,
                "success": False,
                "partial_success": False,
                "next_action": next_action,
            }
        )
        return {
            "ok": False,
            "partial": False,
            "status": "verification_required",
            "verification_reason": "SECURITY",
            "error_code": error_code,
            "error_message": message,
            "error": message,
            "next_action": next_action,
            "offer_id": offer_id,
            "source_url": canonical_url,
            "source_platform": "1688",
            "diagnostics": diagnostics,
        }

    raw_snapshot: dict[str, Any] = {
        "url": canonical_url,
        "final_url": final_url,
        "html": snapshot.html,
        "text": snapshot.text,
        "title": snapshot.title,
        "image_urls": list(snapshot.image_urls),
    }
    if snapshot.detail_html.strip():
        raw_snapshot["detail_html"] = snapshot.detail_html

    try:
        parsed = parse_source_snapshot("1688", raw_snapshot, canonical_url)
    except ValueError:
        if "detail_html" not in raw_snapshot:
            raise
        raw_snapshot.pop("detail_html", None)
        try:
            parsed = parse_source_snapshot("1688", raw_snapshot, canonical_url)
        except (ValueError, RuntimeError) as exc:
            return {
                "ok": False,
                "partial": False,
                "error_code": "1688_DETAIL_FETCH_FAILED",
                "error": str(exc),
                "next_action": "请刷新当前 1688 商品页并向下滚动加载详情图后重试采集。",
                "offer_id": offer_id,
                "source_url": canonical_url,
                "source_platform": "1688",
                "diagnostics": diagnostics,
            }
    except RuntimeError as exc:
        return {
            "ok": False,
            "partial": False,
            "error_code": "1688_DETAIL_FETCH_FAILED",
            "error": str(exc),
            "next_action": "请刷新当前 1688 商品页并向下滚动加载详情图后重试采集。",
            "offer_id": offer_id,
            "source_url": canonical_url,
            "source_platform": "1688",
            "diagnostics": diagnostics,
        }

    original_product = _existing_extension_1688_product(canonical_url, offer_id)
    already_existed = bool(original_product.get("product_id"))
    source_updates = parsed.get("source") if isinstance(parsed.get("source"), dict) else {}
    source_updates = normalize_collect_source_images(
        source_updates,
        "1688",
        "extension",
        snapshot.claim_platforms or None,
    )
    flags = snapshot_field_flags(source_updates)
    quality_error = site.quality_reason(flags)
    diagnostics.update(
        {
            "finished_at": collect_time_iso(),
            "error_code": collect_error_code("1688", "extension", quality_error) if quality_error else "",
            "error_message": "插件采集 1688 成功" if not quality_error else collect_error_code("1688", "extension", quality_error),
            "partial_success": any([flags["title_found"], flags["images_found_count"], flags["dimensions_found"], flags["weight_found"]]),
            "success": bool(flags["title_found"] and not quality_error),
        }
    )
    diagnostics = finalize_collect_diagnostics(diagnostics, source_updates, "1688")

    if not diagnostics["success"] and not diagnostics["partial_success"]:
        return {
            "ok": False,
            "partial": False,
            "error_code": diagnostics["error_code"] or "1688_SELECTOR_FAILED",
            "error": "未能从当前 1688 页面解析到有效商品标题或图片，请等待页面加载完成后重试。",
            "next_action": diagnostics.get("next_action", ""),
            "offer_id": offer_id,
            "source_url": canonical_url,
            "source_platform": "1688",
            "diagnostics": diagnostics,
        }

    merged = merge_source_partial_result(original_product, source_updates, diagnostics)
    merged["source"]["source_url"] = canonical_url
    merged["source"]["source_platform"] = "1688"
    if source_updates.get("brand"):
        merged["brand"] = source_updates["brand"]
    if source_updates.get("model"):
        merged["model"] = source_updates["model"]
    merged["source"]["collect_status"] = (
        "success" if diagnostics["success"] else "partial"
    )
    merged["source"]["collect_logs"] = list(merged["source"].get("collect_logs") or [])
    merged["source"]["collect_logs"].append(
        {
            "started_at": started_at,
            "finished_at": diagnostics["finished_at"],
            "mode": "browser_extension",
            "platform": "1688",
            "success": diagnostics["success"],
            "partial_success": diagnostics["partial_success"],
            "error_code": diagnostics["error_code"],
            "error_message": diagnostics["error_message"],
        }
    )
    merged["source"]["collect_diagnostics"] = diagnostics
    merged = apply_claimed_platform_drafts(merged, snapshot.claim_platforms or None)
    saved = get_context().products.save_product(merged)
    saved_source = saved.get("source") if isinstance(saved.get("source"), dict) else {}
    image_pool = current_image_pool(saved)
    downloaded_count = sum(
        1
        for item in image_pool
        if isinstance(item, dict) and str(item.get("status") or "") == "ready"
    )
    sku_count = len(saved.get("sku_items") or saved_source.get("skus") or [])
    attribute_count = len(saved_source.get("attributes") or {})
    partial = bool(diagnostics["partial_success"] and not diagnostics["success"])
    return {
        "ok": bool(diagnostics["success"]),
        "partial": partial,
        "product_id": str(saved.get("product_id") or ""),
        "offer_id": offer_id,
        "already_existed": already_existed,
        "title": str(saved_source.get("title") or saved.get("name") or ""),
        "price": str(saved_source.get("price") or ""),
        "currency": str(saved_source.get("currency") or "CNY"),
        "source_url": str(saved_source.get("source_url") or canonical_url),
        "source_platform": "1688",
        "collect_status": str(saved_source.get("collect_status") or ""),
        "sku_count": sku_count,
        "attribute_count": attribute_count,
        "image_count": len(image_pool),
        "downloaded_image_count": downloaded_count,
        "diagnostics": diagnostics,
        "error": "" if diagnostics["success"] else diagnostics["error_message"],
        "error_code": "" if diagnostics["success"] else diagnostics["error_code"],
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
