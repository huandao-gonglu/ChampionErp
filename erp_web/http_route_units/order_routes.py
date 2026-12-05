"""订单通知薄路由；平台回调仅校验和落库，不执行远端读取。"""

import sqlite3
from pydantic import ValidationError
from urllib.parse import parse_qs, urlsplit

from erp_web.facades import order_notification_facade as facade
from erp_web.facades import order_procurement_facade as procurement
from erp_web.facades import alibaba_self_purchase_facade
from erp_web.schemas.requests import validate_request_payload
from erp_web.schemas.order_center import ORDER_CENTER_FILTER_KEYS
from erp_web.facades import order_address_note_facade as address_notes
from erp_web.facades import order_chat_facade as chat
from erp_web.schemas.platform_errors import PublishAdapterError
from erp_web.schemas.order_address_notes import AddressNoteConflict
from erp_web.schemas.external_requests import ExternalRequestBlocked


def _receive(handler, platform):
    query = parse_qs(urlsplit(handler.path).query)
    try:
        if int(handler.headers.get("Content-Length", "0")) > 256 * 1024:
            handler.send_json({"ok": False, "error": "订单回调请求体过大"}, 413)
            return
        result = facade.receive_notification(
            platform,
            (query.get("token") or [""])[0],
            validate_request_payload(handler.read_body(), endpoint=handler.path),
        )
        handler.send_json(result, 200)
    except sqlite3.OperationalError:
        handler.send_json({"ok": False, "error": "通知尚未保存，请稍后重投"}, 503)
    except PermissionError as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 403)
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_mercadolibre(handler):
    _receive(handler, "mercadolibre")


def handle_ozon(handler):
    _receive(handler, "ozon")


def handle_yandex(handler):
    _receive(handler, "yandex")


def _command(handler, action):
    try:
        handler.send_json(
            facade.command(
                action,
                validate_request_payload(handler.read_body(), endpoint=handler.path),
            )
        )
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_sync(handler):
    _command(handler, "sync")


def handle_retry(handler):
    _command(handler, "retry")


def handle_acknowledge(handler):
    _command(handler, "acknowledge")


def handle_configure(handler):
    _command(handler, "configure")


def _procurement_command(handler, action):
    try:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
        handler.send_json(procurement.command(action, body))
    except ExternalRequestBlocked as exc:
        handler.send_json({"ok": False, "error": f"1688 请求已暂停：{exc}，请检查授权配置后重试"}, 409)
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_source(handler):
    _procurement_command(handler, "select-source")


def handle_purchase(handler):
    _procurement_command(handler, "record-purchase")


def handle_cancel_purchase(handler):
    _procurement_command(handler, "cancel-purchase")


def _sku_source_command(handler, action):
    try:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
        handler.send_json(procurement.sku_source_command(action, body))
    except ExternalRequestBlocked as exc:
        handler.send_json({"ok": False, "error": f"1688 请求已暂停：{exc}，请检查授权配置后重试"}, 409)
    except ValidationError:
        handler.send_json({"ok": False, "error": "SKU 采购来源参数无效，请核对链接与规格后重试"}, 400)
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_sku_source_resolve_1688(handler):
    _sku_source_command(handler, "resolve-1688")


def handle_sku_source_query(handler):
    _sku_source_command(handler, "query")


def handle_sku_source_bind(handler):
    _sku_source_command(handler, "bind")


def handle_sku_source_bind_bundle(handler):
    _sku_source_command(handler, "bind-bundle")


def handle_sku_source_set_default(handler):
    _sku_source_command(handler, "set-default")


def handle_sku_source_remove(handler):
    _sku_source_command(handler, "remove")


def handle_sku_source_link_master(handler):
    _sku_source_command(handler, "link-master")


def handle_purchase_query(handler):
    try:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
        handler.send_json(procurement.query_purchase(body))
    except ExternalRequestBlocked as exc:
        handler.send_json({"ok": False, "error": f"1688 请求已暂停：{exc}，请检查授权配置后重试"}, 409)
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_purchase_sync(handler):
    try:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
        handler.send_json(procurement.sync_purchase(body))
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_address_note(handler):
    try:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
        handler.send_json(address_notes.save(body))
    except AddressNoteConflict as exc:
        handler.send_json({"ok": False, "error": str(exc), "code": "ADDRESS_NOTE_CONFLICT",
                           "current": exc.current.model_dump(mode="json")}, 409)
    except ValidationError:
        handler.send_json({"ok": False, "error": "备注格式无效，最多可填写 4000 字"}, 400)
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def _self_purchase(handler, action):
    try:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
        handler.send_json(alibaba_self_purchase_facade.command(action, body))
    except ExternalRequestBlocked as exc:
        handler.send_json({"ok": False, "error": f"1688 请求已暂停：{exc}，请检查授权配置后重试"}, 409)
    except ValidationError:
        handler.send_json({"ok": False, "error": "采购参数无效，请核对数量、地址及确认状态"}, 400)
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_self_purchase_preview(handler):
    _self_purchase(handler, "preview")


def handle_self_purchase_batch_preview(handler):
    _self_purchase(handler, "batch-preview")


def handle_self_purchase_parse_address(handler):
    _self_purchase(handler, "parse-address")


def handle_self_purchase_create(handler):
    _self_purchase(handler, "create")


def handle_self_purchase_reconcile(handler):
    _self_purchase(handler, "reconcile")


def handle_self_purchase_cashier(handler):
    _self_purchase(handler, "cashier")


def handle_self_purchase_payment_status(handler):
    _self_purchase(handler, "payment-status")


def handle_self_purchase_pay(handler):
    _self_purchase(handler, "pay")


def _chat_command(handler, action):
    try:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
        handler.send_json(chat.command(action, body))
    except PublishAdapterError as exc:
        handler.send_json({"ok": False, "error": str(exc), "code": exc.code}, 409 if isinstance(exc, ExternalRequestBlocked) else 502)
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)


def handle_chat_history(handler):
    _chat_command(handler, "history")


def handle_chat_send(handler):
    _chat_command(handler, "send")


POST_HANDLERS = {
    "/api/orders/chat/history": handle_chat_history,
    "/api/orders/chat/send": handle_chat_send,
    "/api/orders/alibaba-purchase/parse-address": handle_self_purchase_parse_address,
    "/api/orders/alibaba-purchase/preview": handle_self_purchase_preview,
    "/api/orders/alibaba-purchase/batch-preview": handle_self_purchase_batch_preview,
    "/api/orders/alibaba-purchase/create": handle_self_purchase_create,
    "/api/orders/alibaba-purchase/reconcile": handle_self_purchase_reconcile,
    "/api/orders/alibaba-purchase/cashier": handle_self_purchase_cashier,
    "/api/orders/alibaba-purchase/payment-status": handle_self_purchase_payment_status,
    "/api/orders/alibaba-purchase/pay": handle_self_purchase_pay,

    "/api/orders/purchase-sync": handle_purchase_sync,
    "/api/orders/purchase-query": handle_purchase_query,
    "/api/orders/address-note": handle_address_note,
    "/api/mercadolibre/notifications": handle_mercadolibre,
    "/api/ozon/notifications": handle_ozon,
    "/api/yandex/notifications": handle_yandex,
    "/api/orders/sync": handle_sync,
    "/api/orders/retry": handle_retry,
    "/api/orders/acknowledge": handle_acknowledge,
    "/api/orders/configure": handle_configure,
    "/api/orders/select-source": handle_source,
    "/api/orders/record-purchase": handle_purchase,
    "/api/orders/cancel-purchase": handle_cancel_purchase,
    "/api/sku-sources/resolve-1688": handle_sku_source_resolve_1688,
    "/api/sku-sources/query": handle_sku_source_query,
    "/api/sku-sources/bind": handle_sku_source_bind,
    "/api/sku-sources/bind-bundle": handle_sku_source_bind_bundle,
    "/api/sku-sources/set-default": handle_sku_source_set_default,
    "/api/sku-sources/remove": handle_sku_source_remove,
    "/api/sku-sources/link-master": handle_sku_source_link_master,
}
HANDLED_PATHS = frozenset(POST_HANDLERS)
GET_HANDLERS = {
    "/api/orders/alibaba-purchase/addresses": alibaba_self_purchase_facade.addresses,
    "/api/orders/alibaba-purchase": alibaba_self_purchase_facade.options,
    "/api/orders/alibaba-purchase/batch": alibaba_self_purchase_facade.batch_options,
    "/api/orders/address-note": address_notes.read,
    "/api/orders": facade.read_orders,
    "/api/orders/integrations": facade.integrations,
    "/api/orders/summary": facade.summary,
    "/api/orders/detail": procurement.detail,
}
GET_API_ROUTES = frozenset(GET_HANDLERS)


def handle_post(handler, parsed):
    callback = POST_HANDLERS.get(parsed.path)
    if callback is None:
        return False
    callback(handler)
    return True


def handle_get(handler, parsed):
    callback = GET_HANDLERS.get(parsed.path)
    if callback is None:
        return False
    query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    try:
        allowed = {
            key: value
            for key, value in query.items()
            if key in {"platform", "state", "limit", "offset", "q"} | ORDER_CENTER_FILTER_KEYS
        }
        handler.send_json(
            callback(**allowed)
            if parsed.path == "/api/orders"
            else callback(order_id=query.get("order_id", ""), shipment_id=query.get("shipment_id", ""), address=query.get("address", ""))
            if parsed.path == "/api/orders/address-note"
            else callback(order_id=query.get("order_id", ""))
            if parsed.path == "/api/orders/detail"
            else callback(query)
            if parsed.path in {"/api/orders/alibaba-purchase", "/api/orders/alibaba-purchase/addresses", "/api/orders/alibaba-purchase/batch"}
            else callback()
        )
    except (ValueError, TypeError) as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)
    return True
