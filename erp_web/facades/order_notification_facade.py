"""订单通知装配及 HTTP/AI 共用的有界本地读取入口。"""

from __future__ import annotations

from erp_web.services.alibaba_authorization_service import alibaba_runtime_config
from erp_web.context import get_context
from erp_web.runtime_units.order_notifications import parse_notification, order_request_scopes
from erp_web.runtime_units.orders_mercadolibre import MercadoLibreOrderAdapter
from erp_web.runtime_units.orders_ozon import OzonOrderAdapter
from erp_web.runtime_units.orders_yandex import YandexOrderAdapter
from erp_web.schemas.orders import PLATFORMS, OrderView, OrderSyncStatus
from erp_web.services.order_notification_service import OrderNotificationService
from erp_web.services.order_query_service import OrderQueryService
from erp_web.services.order_center_query_service import OrderCenterQueryService
from erp_web.schemas.platform_query_capabilities import PlatformOrdersQueryRequest
from erp_web.services.order_progress_sync_service import sync_order_progress
from erp_web.stores.order_notification_migration import import_historical_notifications
from erp_web.stores.order_notification_store import OrderNotificationStore


def create_order_notification_service(context, *, start_worker=True):
    store = OrderNotificationStore(
        context.paths.data_dir / "order-notifications.sqlite3"
    )
    import_historical_notifications(store, context.paths.db_path)
    def refresh_progress(order_id, checkpoint):
        return sync_order_progress(context.order_procurement, context.fulfillment,
                                   lambda: alibaba_runtime_config(context.config),
                                   order_id, checkpoint, cancel=context.order_notifications.stop_event)

    service = OrderNotificationService(
        store,
        context.config.load_store_config,
        config_store=context.config,
        owner_id=context.user_id,
        adapters={
            "mercadolibre": MercadoLibreOrderAdapter,
            "ozon": OzonOrderAdapter,
            "yandex": lambda config: YandexOrderAdapter(config,
                shops={row.account_id: row.name for row in service.shops(config) if row.platform == "yandex"},
                on_shops=lambda names: service.save_yandex_shops(config, names)),
        },
        parser=parse_notification,
        external_manager=context.external_requests,
        request_scopes=order_request_scopes,
        progress_sync=refresh_progress,
        auto_sync_interval_provider=lambda: context.config.system_settings()["orders_auto_sync_interval_hours"] * 3600,
        start_worker=False,
    )
    if start_worker:
        service.start_workers()
    return service


def query_orders(*, context=None, **query):
    context = context or get_context()
    request = PlatformOrdersQueryRequest.model_validate(query)
    if request.platform and request.platform not in PLATFORMS:
        raise ValueError("不支持的平台")
    return OrderQueryService(context.order_procurement, context.order_notifications).query(request)


def read_orders(*, platform="", state="", limit=50, offset=0, q="", **filters):
    if platform and platform not in PLATFORMS:
        raise ValueError("不支持的平台")
    if state and state not in {
        "pending_shipment",
        "processing",
        "shipped",
        "delivered",
        "cancelled",
        "unknown",
    }:
        raise ValueError("订单状态无效")
    service = get_context().order_notifications
    procurement = get_context().order_procurement
    result = OrderCenterQueryService(procurement, service, get_context().fulfillment.store).read(
        platform=platform,
        state=state,
        limit=max(1, min(int(limit), 100)),
        offset=max(0, int(offset)),
        q=str(q).strip()[:200],
        **filters,
    )
    orders = procurement.present_orders(
        [OrderView.model_validate(row) for row in result["items"]]
    )
    fulfillment_summaries = get_context().fulfillment.store.summaries(orders)
    records = procurement.store.records_many(orders)
    components_by_order = procurement.line_components_for_orders(orders)
    result["items"] = [
        {
            **order.model_dump(mode="json"),
            "procurement_status": procurement.store.progress_for_records(
                order, records[order.id], line_components=components_by_order.get(order.id)
            ),
            "fulfillment_summary": fulfillment_summaries.get(order.id),
        }
        for order in orders
    ]
    shops = service.shops()
    names = {(shop.platform, shop.account_id): shop.name for shop in shops}
    for order in result["items"]:
        order["shop_name"] = names.get((order["platform"], order["account_id"]), order["account_id"])
    result["shops"] = [row.model_dump(mode="json") for row in shops]
    result["sync_status"] = [row.model_dump(mode="json") for row in _sync_status(service)]
    result["pagination"] = {
        "limit": max(1, min(int(limit), 100)),
        "offset": max(0, int(offset)),
        "total": result["total"],
    }
    return result


def _sync_status(service):
    return [OrderSyncStatus.model_validate(row) for row in service.sync_status()]


def summary(*, context=None):
    service = (context or get_context()).order_notifications
    result = service.store.summary(service.accounts())
    result["sync_status"] = [row.model_dump(mode="json") for row in _sync_status(service)]
    result["attention_count"] = sum(row["status"] in {"failed", "retry", "blocked", "cooldown"} for row in result["sync_status"])
    return result


def receive_notification(platform, token, body):
    return get_context().order_notifications.receive(platform, token, body)


def integrations():
    return get_context().order_notifications.integrations()


def command(action, body):
    service = get_context().order_notifications
    if action == "sync":
        platform = str(body.get("platform") or "")
        if platform and platform not in PLATFORMS:
            raise ValueError("不支持的平台")
        return service.sync(platform, automatic=body.get("automatic", False))
    if action == "configure":
        return service.configure(str(body.get("public_url") or ""))
    if action == "retry":
        service.store.retry(int(body.get("event_id") or 0), service.accounts())
    elif action == "acknowledge":
        service.store.acknowledge(int(body.get("through_id") or 0), service.accounts())
    else:
        raise ValueError("不支持的订单通知操作")
    return {"ok": True}
