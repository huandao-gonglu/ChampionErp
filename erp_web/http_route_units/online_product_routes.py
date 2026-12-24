from __future__ import annotations

from urllib.parse import parse_qs
from erp_web.facades import online_product_facade
from erp_web.schemas.requests import validate_request_payload


def handle_sync(handler):
    result, status = online_product_facade.mutate("sync", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_refresh_status(handler):
    result, status = online_product_facade.mutate("refresh-status", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_refresh_sales(handler):
    result, status = online_product_facade.mutate("refresh-sales", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_refresh_detail(handler):
    result, status = online_product_facade.mutate("refresh-detail", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_change(handler):
    result, status = online_product_facade.mutate("change", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_selection(handler):
    result, status = online_product_facade.mutate("selection", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_change_batch_preview(handler):
    result, status = online_product_facade.mutate("change-batch/preview", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_change_batch(handler):
    result, status = online_product_facade.mutate("change-batch", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_reconcile(handler):
    result, status = online_product_facade.mutate("reconcile", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_retry(handler):
    result, status = online_product_facade.mutate("retry", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_close(handler):
    result, status = online_product_facade.mutate("close", validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_ozon_export_commission(handler):
    body = validate_request_payload(handler.read_body(), endpoint=handler.path)
    result, status = online_product_facade.ozon_commission(body)
    handler.send_json(result, status)


def handle_ozon_export_preview(handler):
    result, status = online_product_facade.export_ozon(validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


def handle_ozon_export_download(handler):
    result, status = online_product_facade.export_ozon(validate_request_payload(handler.read_body(), endpoint=handler.path), download=True)
    handler.send_json(result, status)


def handle_ozon_export_ai_fill(handler):
    result, status = online_product_facade.export_ozon_ai_fill(validate_request_payload(handler.read_body(), endpoint=handler.path))
    handler.send_json(result, status)


POST_HANDLERS = {
    "/api/online-products/ozon-export/commission": handle_ozon_export_commission,
    "/api/online-products/ozon-export/preview": handle_ozon_export_preview,
    "/api/online-products/ozon-export/ai-fill": handle_ozon_export_ai_fill,
    "/api/online-products/ozon-export/download": handle_ozon_export_download,
    "/api/online-products/refresh-sales": handle_refresh_sales,
    "/api/online-products/refresh-status": handle_refresh_status,
    "/api/online-products/refresh-detail": handle_refresh_detail,
    "/api/online-products/sync": handle_sync,
    "/api/online-products/change": handle_change,
    "/api/online-products/selection": handle_selection,
    "/api/online-products/change-batch/preview": handle_change_batch_preview,
    "/api/online-products/change-batch": handle_change_batch,
    "/api/online-products/reconcile": handle_reconcile,
    "/api/online-products/retry": handle_retry,
    "/api/online-products/close": handle_close,
}
HANDLED_PATHS = frozenset(POST_HANDLERS)
GET_HANDLERS = {
    "/api/online-products/yandex-shop-names": online_product_facade.read_yandex_shop_names,
    "/api/online-products": online_product_facade.read,
    "/api/online-products/source-images": online_product_facade.read_source_images,
    "/api/online-products/attributes": online_product_facade.read_attributes,
}
GET_API_ROUTES = frozenset(GET_HANDLERS)


def handle_post(handler, parsed):
    callback = POST_HANDLERS.get(parsed.path)
    if callback is None:
        return False
    callback(handler)
    return True


def handle_get(handler, parsed):
    if parsed.path not in GET_API_ROUTES:
        return False
    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    try:
        handler.send_json(GET_HANDLERS[parsed.path](query))
    except ValueError as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)
    return True
