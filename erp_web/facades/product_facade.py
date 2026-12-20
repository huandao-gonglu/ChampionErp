from __future__ import annotations

from typing import Any

from erp_web.context import get_context
from erp_web.schemas.business_data import CatalogSelection
from erp_web.services.catalog_selection import SelectionChanged, delete_checked, resolve
from erp_web.runtime_units.draft_category_resolution import (
    resolve_draft_category_pairs as _resolve_draft_category_pairs,
)
from erp_web.runtime_units.image_pool import current_image_pool, current_source_images
from erp_web.schemas.upc_capabilities import UpcAssignRequest
from erp_web.schemas.api import ApiResponse
from erp_web.schemas.sku_ocr import OcrReceipts, PrepareOcrOriginals
from erp_web.schemas.product import Product
from erp_web.stores.product_store import RetiredCategorySchemaFieldError
from erp_web.services import (
    draft_transfer_service,
    export_archive_store,
    product_transfer_service,
)

ResponseWithStatus = tuple[ApiResponse, int]


def assign_upc(body: dict[str, Any]) -> ResponseWithStatus:
    request = UpcAssignRequest.model_validate(body)
    context = get_context()
    try:
        assignments, saved = context.products.assign_upcs_to_product({"product_id": request.product_id}, request.sku_ids)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "error_code": "UPC_ASSIGN_FAILED"}, 400
    return {"ok": True, "assignments": assignments, "product": saved,
            "productsIndex": context.products.load_products_index(), "imagePool": current_image_pool(saved),
            "upcPool": context.db.upc_pool_stats(), "message": f"已为 {len(assignments)} 个 SKU 分配 UPC"}, 200


def save_product_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    try:
        product: Product = products.save_product_profile(
            body.get("product", {})
        )
    except RetiredCategorySchemaFieldError as exc:
        return {"ok": False, "error": str(exc), "error_code": exc.code}, 400
    except ValueError as exc:
        message = str(exc)
        status = 409 if "已更新" in message else 400
        return {"ok": False, "error": message, "error_code": "PRODUCT_SAVE_FAILED"}, status
    return {
        "ok": True,
        "product": product,
        "publishedSkuIds": products.published_sku_ids(str(product.get("product_id") or "")),
        "productsIndex": products.load_products_index(),
        "draftsIndex": products.load_draft_list_rows(scope="all"),
        "imagePool": current_image_pool(product),
    }, 200


def prepare_ocr_originals(body: dict[str, Any]) -> ResponseWithStatus:
    context = get_context()
    try:
        request = PrepareOcrOriginals.model_validate(body)
    except ValueError:
        return {"ok": False, "error": "请指定商品及最多 24 个规格。"}, 400
    product = context.products.find_indexed_product(request.product_id, include_drafts=False)
    if not product:
        return {"ok": False, "error": "商品不存在。"}, 404
    try:
        count = context.sku_ocr.originals.prepare(product, request.sku_ids)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 409
    return {"ok": True, "available": count}, 200


def save_sku_ocr_payload(body: dict[str, Any]) -> ResponseWithStatus:
    context = get_context()
    try:
        receipts = OcrReceipts.model_validate(body)
    except ValueError:
        return {"ok": False, "error": "原图识别版本或回执无效，请刷新后重试。"}, 400
    product = context.products.find_indexed_product(receipts.product_id, include_drafts=False)
    if not product:
        return {"ok": False, "error": "商品不存在。"}, 404
    try:
        context.sku_ocr.save(product, receipts)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 409
    return {"ok": True}, 200


def confirm_sku_package_measured_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    try:
        result = products.confirm_sku_package_measured(body)
    except ValueError as exc:
        message = str(exc)
        status = 409 if "已更新" in message else 400
        return {"ok": False, "error": message, "error_code": "SKU_PACKAGE_CONFIRM_FAILED"}, status
    return {
        "ok": True,
        "product_id": result["product_id"],
        "updated_at": result["updated_at"],
        "changed_count": result["changed_count"],
        "confirmed_field_count": result["confirmed_field_count"],
        "sku_ids": result["sku_ids"],
        "product": result["product"],
        "productsIndex": products.load_products_index(),
        "draftsIndex": products.load_draft_list_rows(scope="all"),
    }, 200


def load_product_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    product = products.find_indexed_product(
        body.get("product_id", ""),
        body.get("product_file_path", ""),
    )
    if not product:
        return {"ok": False, "error": "商品不存在，请刷新采集箱后重试。"}, 404
    published_sku_ids = products.published_sku_ids(str(product.get("product_id") or ""))
    if body.get("editor_only") is True:
        return {
            "ok": True,
            "product": product,
            "publishedSkuIds": published_sku_ids,
            "imagePool": current_image_pool(product),
        }, 200
    return {
        "ok": True,
        "product": product,
        "publishedSkuIds": published_sku_ids,
        "productsIndex": products.load_products_index(),
        "draftsIndex": products.load_draft_list_rows(scope="all"),
        "imagePool": current_image_pool(product),
        "sourceImages": current_source_images(product),
    }, 200


def load_draft_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    result, error, status = products.load_draft_detail_from_index(
        body.get("draft_id", "") or body.get("draftId", ""), editor_only=body.get("editor_only") is True,
    )
    return (error or result), status


def save_draft_bundle_sku_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    result, error, status = products.save_draft_bundle_sku(body)
    return (error or result), status


def duplicate_product_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    product_ids = body.get("product_ids")
    if product_ids is None:
        product_ids = body.get("productIds")
    if product_ids is not None:
        result, error, status = products.duplicate_products_from_index(
            product_ids,
            include_indexes=body.get("include_indexes", True),
        )
        return (error or result), status
    result, error, status = products.duplicate_product_from_index(
        body.get("product_id", "") or body.get("productId", "")
    )
    return (error or result), status


def duplicate_draft_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    draft_ids = body.get("draft_ids")
    if draft_ids is None:
        draft_ids = body.get("draftIds")
    if draft_ids is not None:
        result, error, status = products.duplicate_drafts_from_index(draft_ids, include_indexes=body.get("include_indexes", True))
        return (error or result), status
    result, error, status = products.duplicate_draft_from_index(
        body.get("draft_id", "") or body.get("draftId", "")
    )
    return (error or result), status


def save_draft_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    draft = body.get("draft") if isinstance(body.get("draft"), dict) else body
    try:
        resolved_draft = _resolve_draft_category_pairs(draft)
    except (RuntimeError, TimeoutError, ValueError) as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "OZON_CATEGORY_PAIR_RESOLVE_FAILED",
        }, 400
    with get_context().image_batches.lock:
        get_context().image_batches.assert_draft_idle(str(draft.get("draft_id") or draft.get("draftId") or ""))
        result, error, status = products.save_draft_detail(resolved_draft, user_image_edit=True)
    return (error or result), status


def catalog_selection_payload(body, *, preview=False):
    try:
        return resolve(get_context().products, CatalogSelection.model_validate(body), preview=preview), 200
    except SelectionChanged as exc:
        return {'ok': False, 'error': str(exc)}, 409
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}, 400


def _delete_checked(products, kind, ids, body):
    try:
        result = delete_checked(products, kind, ids, body)
        return result, 200 if result.get('ok') else 409
    except SelectionChanged as exc:
        return {'ok': False, 'error': str(exc), 'error_code': 'SELECTION_CHANGED'}, 409
    except ValueError as exc:
        return {'ok': False, 'error': str(exc)}, 400


def delete_products_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    product_ids = (
        body.get("product_ids")
        if isinstance(body.get("product_ids"), list)
        else []
    )
    if 'confirmation' in body or 'list_action' in body:
        return _delete_checked(products, 'products', product_ids, body)
    result = products.delete_products_from_index(product_ids)
    return result, 200 if result.get("ok") else 400


def export_products_archive(body: dict[str, Any]) -> tuple[bytes, str, int, list[str]]:
    context = get_context()
    product_ids = (
        body.get("product_ids")
        if isinstance(body.get("product_ids"), list)
        else []
    )
    return product_transfer_service.export_products_archive(
        context.products,
        context.paths.app_dir,
        product_ids,
    )


def export_products_ticket(body: dict[str, Any]) -> ResponseWithStatus:
    context = get_context()
    product_ids = (
        body.get("product_ids")
        if isinstance(body.get("product_ids"), list)
        else []
    )
    return product_transfer_service.export_products_to_file(
        context.products,
        context.paths.app_dir,
        product_ids,
    ), 200


def import_products_archive(raw_zip: bytes) -> ResponseWithStatus:
    context = get_context()
    return product_transfer_service.import_products_archive(
        context.products,
        context.paths.app_dir,
        raw_zip,
    ), 200


def export_drafts_archive(body: dict[str, Any]) -> tuple[bytes, str, int, list[str]]:
    context = get_context()
    draft_ids = (
        body.get("draft_ids")
        if isinstance(body.get("draft_ids"), list)
        else []
    )
    return draft_transfer_service.export_drafts_archive(
        context.products,
        context.paths.app_dir,
        draft_ids,
    )


def export_drafts_ticket(body: dict[str, Any]) -> ResponseWithStatus:
    context = get_context()
    draft_ids = (
        body.get("draft_ids")
        if isinstance(body.get("draft_ids"), list)
        else []
    )
    return draft_transfer_service.export_drafts_to_file(
        context.products,
        context.paths.app_dir,
        draft_ids,
    ), 200


def resolve_export_download(token: str) -> export_archive_store.ExportArchiveEntry | None:
    context = get_context()
    return export_archive_store.resolve_export_archive(context.paths.app_dir, token)


def import_drafts_archive(raw_zip: bytes) -> ResponseWithStatus:
    context = get_context()
    return draft_transfer_service.import_drafts_archive(
        context.products,
        context.paths.app_dir,
        raw_zip,
    ), 200


def delete_draft_payload(body: dict[str, Any]) -> ResponseWithStatus:
    products = get_context().products
    draft_ids = body.get("draft_ids")
    if draft_ids is None:
        draft_ids = body.get("draftIds")
    if draft_ids is None:
        draft_ids = body.get("draft_id", "") or body.get("draftId", "")
    delete_product = bool(body.get("delete_product", False))
    if 'confirmation' in body or 'list_action' in body:
        return _delete_checked(products, 'drafts', draft_ids, body)
    result = products.delete_draft_from_index(draft_ids, delete_product=delete_product)
    return result, 200 if result.get("ok") else 404


def import_upcs_payload(body: dict[str, Any]) -> ResponseWithStatus:
    database = get_context().db
    values = body.get("values")
    if not isinstance(values, list):
        return {"ok": False, "error": "values 必须是 UPC 数组"}, 400
    added = database.import_upcs(values)
    return {
        "ok": True,
        "imported": added,
        "upcPool": database.upc_pool_stats(),
    }, 200


__all__ = [
    "assign_upc",
    "catalog_selection_payload",
    "confirm_sku_package_measured_payload",
    "delete_draft_payload",
    "delete_products_payload",
    "duplicate_draft_payload",
    "export_drafts_archive",
    "export_drafts_ticket",
    "export_products_archive",
    "export_products_ticket",
    "import_drafts_archive",
    "import_products_archive",
    "resolve_export_download",
    "import_upcs_payload",
    "load_draft_payload",
    "load_product_payload",
    "save_draft_payload",
    "save_product_payload",
]
