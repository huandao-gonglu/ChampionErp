"""通知接收、后台恢复、三平台归一化与本地读取的回归测试。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.server import ThreadingHTTPServer

import pytest
import requests

from erp_web.context import get_context
from erp_web.http_handler import Handler
from erp_web.runtime_units.order_notifications import parse_notification
from erp_web.runtime_units.orders_mercadolibre import MercadoLibreOrderAdapter
from erp_web.runtime_units.orders_ozon import OzonOrderAdapter
from erp_web.runtime_units.orders_yandex import YandexOrderAdapter
from erp_web.schemas.orders import OrderEvent, OrderSnapshot
from erp_web.services.order_notification_service import OrderNotificationService
from erp_web.stores.order_notification_migration import import_historical_notifications
from erp_web.stores.order_notification_store import OrderNotificationStore

CONFIG = {
    "mercadolibre": {"user_id": "1", "app_id": "2", "access_token": "ml-secret"},
    "ozon": {"client_id": "3", "api_key": "ozon-secret"},
    "yandex": {"campaign_id": "4", "business_id": "5", "api_token": "ya-secret"},
}


def event(**kwargs):
    return OrderEvent(
        platform="ozon",
        account_id="3",
        topic="TYPE_NEW_POSTING",
        resource="10-1",
        payload={
            "message_type": "TYPE_NEW_POSTING",
            "posting_number": "10-1",
            **kwargs,
        },
    )


def snapshot(**kwargs):
    return OrderSnapshot(
        platform="ozon",
        account_id="3",
        order_id="10-1",
        fulfillment="fbs",
        title="测试商品",
        status="awaiting_packaging",
        **kwargs,
    )


@pytest.fixture
def store(tmp_path):
    return OrderNotificationStore(tmp_path / "orders.sqlite3")


def save(store, value, payload=None, now=None):
    now = time.time() if now is None else now
    store.enqueue(event(sequence=payload or value.model_dump()))
    job = store.claim({"ozon": "3"}, now=now)
    assert job
    assert store.save_snapshot(job, value, now=now)
    store.finish(job, now=now)
    return job


def service(store, adapters):
    return OrderNotificationService(
        store,
        lambda: deepcopy(CONFIG), config_store=get_context().config,
        adapters=adapters,
        parser=parse_notification,
        start_worker=False,
    )


def test_duplicate_callbacks_are_atomic_and_survive_restart(store):
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(lambda _: store.enqueue(event()), range(30)))
    assert len(set(ids)) == 1
    reopened = OrderNotificationStore(store.path)
    assert len(reopened.read({"ozon": "3"})["notifications"]) == 1
    assert reopened.claim({"ozon": "3"}, now=time.time())["attempts"] == 1


def test_order_state_is_latest_not_union_of_old_notifications(store):
    save(store, snapshot(state="pending_shipment", updated_at="2026-10-05T10:00:00Z"))
    save(store, snapshot(state="shipped", updated_at="2026-10-05T11:00:00Z"))
    save(store, snapshot(state="pending_shipment", updated_at="2026-10-05T09:00:00Z"))
    page = store.read({"ozon": "3"})
    assert page["counts"] == {"shipped": 1}
    assert page["unread"] == 0
    assert page["latest_alert_id"] == 1


def test_missing_version_cannot_overwrite_versioned_state(store):
    save(store, snapshot(state="shipped", updated_at="2026-10-05T10:00:00Z"))
    save(store, snapshot(state="pending_shipment"))
    assert store.read({"ozon": "3"})["counts"] == {"shipped": 1}


def test_unknown_state_does_not_count_as_pending(store):
    save(store, snapshot())
    page = store.read({"ozon": "3"})
    assert page["counts"] == {"unknown": 1}
    assert page["unread"] == 0


def test_same_state_does_not_duplicate_alert_and_ack_is_bounded(store):
    save(store, snapshot(state="pending_shipment"), payload="first")
    first = store.read({"ozon": "3"})["latest_alert_id"]
    save(store, snapshot(state="pending_shipment"), payload="second")
    assert store.read({"ozon": "3"})["unread"] == 1
    other = snapshot(state="pending_shipment").model_copy(update={"order_id": "11-1"})
    save(store, other, payload="third")
    store.acknowledge(first, {"ozon": "3"})
    assert store.read({"ozon": "3"})["unread"] == 1


def test_counts_are_not_limited_to_latest_notifications_or_page(store):
    for index in range(55):
        save(
            store,
            snapshot(state="pending_shipment").model_copy(
                update={"order_id": str(index)}
            ),
            payload=str(index),
        )
    page = store.read({"ozon": "3"}, limit=10, offset=50)
    assert page["total"] == 55
    assert len(page["items"]) == 5
    assert page["counts"]["pending_shipment"] == 55
    assert page["unread"] == 55


def test_accounts_are_isolated_for_reads_claims_retry_and_ack(store):
    save(store, snapshot(state="pending_shipment"))
    store.enqueue(
        OrderEvent(platform="ozon", account_id="another", topic="sync", resource="")
    )
    assert store.claim({"ozon": "another"}, now=time.time())["account_id"] == "another"
    page = store.read({"ozon": "another"})
    assert page["items"] == [] and page["unread"] == 0
    store.acknowledge(100, {"ozon": "another"})
    assert store.read({"ozon": "3"})["unread"] == 1
    with pytest.raises(ValueError):
        store.retry(1, {"ozon": "another"})


def test_expired_lease_is_reclaimed_and_late_result_is_fenced(store):
    store.enqueue(event())
    now = time.time()
    old = store.claim({"ozon": "3"}, now=now)
    assert store.claim({"ozon": "3"}, now=now + 1) is None
    fresh = store.claim({"ozon": "3"}, now=now + 181)
    assert fresh["claim"] != old["claim"]
    assert (
        store.save_snapshot(old, snapshot(state="pending_shipment"), now=now + 182)
        is False
    )
    store.finish(old, now=now + 182)
    assert store.read({"ozon": "3"})["notifications"][0]["status"] == "running"
    assert store.save_snapshot(fresh, snapshot(state="shipped"), now=now + 182)


def test_schedule_coalesces_active_manual_requests(store):
    now = time.time()
    store.schedule({"ozon": "3"}, now=now)
    store.schedule({"ozon": "3"}, now=now)
    assert len(store.read({"ozon": "3"})["notifications"]) == 1
    job = store.claim({"ozon": "3"}, now=now)
    store.finish(job, now=now)
    store.schedule({"ozon": "3"}, now=now + 100)
    assert len(store.read({"ozon": "3"})["notifications"]) == 2


def test_receive_only_persists_and_does_not_run_adapter(store):
    def forbidden(_):
        raise AssertionError("回调不得访问远端")

    svc = service(store, {"ozon": forbidden})
    body = {
        "message_type": "TYPE_NEW_POSTING",
        "seller_id": 3,
        "posting_number": "10-1",
    }
    token = get_context().config.order_notification_token("ozon")
    result = svc.receive("ozon", token, body)
    assert result["name"] == "Champion ERP"
    assert store.read({"ozon": "3"})["notifications"][0]["status"] == "queued"
    with pytest.raises(PermissionError):
        svc.receive("ozon", "invalid", body)
    with pytest.raises(ValueError):
        svc.receive("ozon", token, {**body, "seller_id": 99})


@pytest.mark.parametrize(
    ("platform", "body"),
    [("ozon", {"message_type": "TYPE_PING"}), ("yandex", {"notificationType": "PING"})],
)
def test_platform_ping_has_required_response_without_enqueue(store, platform, body):
    result = service(store, {}).receive(
        platform, get_context().config.order_notification_token(platform), body
    )
    assert set(result) == {"name", "version", "time"}
    assert store.read({"ozon": "3", "yandex": "4"})["notifications"] == []


def test_ml_resource_whitelist_and_retry_dedup():
    body = {
        "_id": "notification-1",
        "topic": "orders_v2",
        "user_id": 1,
        "application_id": 2,
        "resource": "/orders/7",
        "attempts": 1,
    }
    first, _ = parse_notification("mercadolibre", body, CONFIG)
    second, _ = parse_notification("mercadolibre", {**body, "attempts": 5}, CONFIG)
    assert first.dedup_key == second.dedup_key
    for resource in [
        "/users/me",
        "//other/orders/7",
        "/orders/7?token=bad",
        "https://api.mercadolibre.com/orders/7",
        "/orders/../users/me",
    ]:
        with pytest.raises(ValueError):
            parse_notification("mercadolibre", {**body, "resource": resource}, CONFIG)


def test_transient_failure_retries_after_backoff_without_leaking_secret(store):
    class Adapter:
        def __init__(self, _):
            pass

        def read(self, _):
            raise TimeoutError("ozon-secret")

    svc = service(store, {"ozon": Adapter})
    store.enqueue(event())
    assert svc.process_one("ozon")
    row = store.read({"ozon": "3"})["notifications"][0]
    assert row["status"] == "retry"
    assert "ozon-secret" not in row["error"]
    assert not svc.process_one("ozon")
    store.retry(row["id"], {"ozon": "3"})

    class Ready(Adapter):
        def read(self, _):
            yield snapshot(state="pending_shipment")

    svc.adapters["ozon"] = Ready
    assert svc.process_one("ozon")
    assert store.read({"ozon": "3"})["counts"]["pending_shipment"] == 1


def test_sync_rechecks_tracked_orders_outside_list_window(store):
    save(store, snapshot(state="pending_shipment"))

    class Adapter:
        def __init__(self, _):
            pass

        def sync(self):
            return iter(())

        def read(self, request):
            assert request.resource == "10-1"
            yield snapshot(state="delivered")

    svc = service(store, {"ozon": Adapter})
    store.schedule({"ozon": "3"}, now=time.time())
    assert svc.process_one("ozon")
    assert store.read({"ozon": "3"})["counts"] == {"delivered": 1}


def test_ozon_fbs_fbo_mapping_and_list_pagination(monkeypatch):
    adapter = OzonOrderAdapter(CONFIG)
    calls = []

    def request(path, body):
        calls.append((path, body))
        row = {
            "posting_number": "10-1" if not body.get("cursor") else "10-2",
            "status": "awaiting_packaging",
        }
        if "/fbs/" in path:
            return {"postings": [row], "has_next": not body["cursor"], "cursor": "next"}
        return {"postings": [row], "has_next": False, "cursor": ""}

    monkeypatch.setattr(adapter, "request", request)
    rows = list(adapter.sync())
    assert [row.state for row in rows] == [
        "pending_shipment",
        "pending_shipment",
        "processing",
    ]
    assert calls[1][1]["cursor"] == "next"
    assert calls[0][0] == "/v4/posting/fbs/list"
    assert calls[-1][0] == "/v3/posting/fbo/list"
    assert all("offset" not in body for _, body in calls)
    assert rows[0].identity != rows[2].identity
    assert (
        adapter.normalize({"posting_number": "x", "status": "unexpected"}, "fbs").state
        == "unknown"
    )


def test_yandex_current_business_contract_and_page_token(monkeypatch):
    calls = []

    def request(method, path, token, body=None, **kwargs):
        if method == "GET":
            return {"campaigns": [{"id": 4, "domain": "测试店铺", "business": {"id": 5}}]}
        calls.append((method, path, body, kwargs))
        cursor = kwargs["query"].get("pageToken")
        return {
            "orders": [
                {
                    "orderId": 11 if not cursor else 12,
                    "campaignId": 4,
                    "programType": "FBS",
                    "status": "PROCESSING",
                    "substatus": "READY_TO_SHIP",
                    "updateDate": "2026-10-05T11:00:00+03:00",
                }
            ],
            "paging": {"nextPageToken": "next"} if not cursor else {},
        }

    monkeypatch.setattr(
        "erp_web.runtime_units.orders_yandex.request_yandex_json", request
    )
    rows = list(YandexOrderAdapter(CONFIG).sync())
    assert len(rows) == 2 and all(row.state == "pending_shipment" for row in rows)
    assert calls[0][1] == "/v1/businesses/5/orders"
    assert calls[0][2] == {"campaignIds": [4]}
    assert calls[1][3]["query"]["pageToken"] == "next"


def test_ml_shipping_detail_and_fraud_prevent_false_pending(monkeypatch):
    adapter = MercadoLibreOrderAdapter(CONFIG)
    shipping = {
        "status": "ready_to_ship",
        "logistic_type": "cross_docking",
        "last_updated": "2026-10-05T10:00:00Z",
    }
    monkeypatch.setattr(adapter, "request", lambda path: shipping)
    row = {"id": 7, "seller": {"id": 1}, "status": "paid", "shipping": {"id": 8}}
    assert adapter.normalize(row).state == "pending_shipment"
    assert (
        adapter.normalize({**row, "tags": ["fraud_risk_detected"]}).state
        == "processing"
    )
    shipping["status"] = "shipped"
    assert adapter.normalize(row).state == "shipped"
    with pytest.raises(ValueError):
        adapter.normalize({**row, "seller": {"id": 99}})


def test_historical_import_is_idempotent_and_keeps_source(store, tmp_path):
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as conn:
        conn.execute(
            "CREATE TABLE order_notifications(id INTEGER,topic TEXT,resource TEXT,raw_json TEXT)"
        )
        conn.execute(
            "INSERT INTO order_notifications VALUES (1,?,?,?)",
            (
                "orders_v2",
                "/orders/7",
                json.dumps({"user_id": "1", "raw": {"_id": "old"}}),
            ),
        )
    import_historical_notifications(store, source)
    import_historical_notifications(store, source)
    assert len(store.read({"mercadolibre": "1"})["notifications"]) == 1
    with sqlite3.connect(source) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM order_notifications").fetchone()[0] == 1
        )


def test_http_callback_and_reads_are_separate_from_remote_availability(store):
    ctx = get_context()
    svc = service(store, {})
    ctx._order_notifications = svc
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    from tests.account_test_utils import authenticated_headers
    client = requests.Session()
    client.headers.update(authenticated_headers(server))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        callback = (
            base + "/api/yandex/notifications?token=" + get_context().config.order_notification_token("yandex")
        )
        response = client.post(
            callback,
            json={"notificationType": "ORDER_CREATED", "orderId": 10, "campaignId": 4},
            timeout=3,
        )
        assert response.status_code == 200
        assert response.json()["version"] == "1.0.0"
        page = client.get(base + "/api/orders", timeout=3)
        assert page.status_code == 200 and len(page.json()["notifications"]) == 1
        assert (
            client.get(base + "/api/mercadolibre/orders", timeout=3).status_code
            == 404
        )
        assert (
            client.post(
                base + "/api/orders/retry", json={"event_id": -1}, timeout=3
            ).status_code
            == 400
        )
        assert (
            client.post(
                base + "/api/yandex/notifications",
                json={"notificationType": "PING"},
                timeout=3,
            ).status_code
            == 403
        )
        assert (
            client.get(
                base + "/api/orders", headers={"Host": "evil.example"}, timeout=3
            ).status_code
            == 403
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize("cursor", ["", "repeated"])
def test_ozon_current_cursor_protocol_never_silently_truncates(monkeypatch, cursor):
    adapter = OzonOrderAdapter(CONFIG)
    calls = []

    def request(path, body):
        calls.append(path)
        return {
            "postings": [{"posting_number": str(len(calls)), "status": "delivering"}],
            "has_next": True,
            "cursor": cursor,
        }

    monkeypatch.setattr(adapter, "request", request)
    with pytest.raises(ValueError, match="游标"):
        list(adapter.sync())
    assert all(path == "/v4/posting/fbs/list" for path in calls)


def test_ozon_order_and_fbo_notifications_use_unique_event_id():
    first, _ = parse_notification(
        "ozon",
        {
            "message_type": "TYPE_ORDER_NEW",
            "order_id": 42,
            "order_number": "10-2",
            "uuid": "event-42",
            "seller_id": 3,
        },
        CONFIG,
    )
    repeated = first.model_copy(
        update={"payload": {**first.payload, "time": "2026-10-05T10:00:00Z"}}
    )
    assert first.dedup_key == repeated.dedup_key
    fbo, _ = parse_notification(
        "ozon",
        {
            "message_type": "TYPE_FBO_POSTING_NEW",
            "posting_number": "10-2-1",
            "uuid": "event-43",
            "seller_id": 3,
        },
        CONFIG,
    )
    assert fbo.resource == "10-2-1"


def test_stale_snapshot_renews_live_lease_without_changing_order(store):
    now = time.time()
    save(store, snapshot(state="shipped", updated_at="2026-10-05T10:00:00Z"), now=now)
    store.enqueue(event(sequence="stale"))
    job = store.claim({"ozon": "3"}, now=now)
    assert store.save_snapshot(
        job,
        snapshot(state="pending_shipment", updated_at="2026-10-05T09:00:00Z"),
        now=now + 170,
    )
    assert store.claim({"ozon": "3"}, now=now + 181) is None
    store.finish(job, now=now + 181)
    page = store.read({"ozon": "3"})
    assert page["items"][0]["state"] == "shipped"
    assert page["notifications"][0]["status"] == "done"


def test_expired_worker_cannot_finish_before_reclaim(store):
    now = time.time()
    store.enqueue(event())
    job = store.claim({"ozon": "3"}, now=now)
    store.finish(job, now=now + 181)
    assert store.read({"ozon": "3"})["notifications"][0]["status"] == "running"
    assert store.claim({"ozon": "3"}, now=now + 182)["claim"] != job["claim"]


def yandex_price_row(prices, count=1):
    return {
        "orderId": 62668010304,
        "campaignId": 4,
        "programType": "FBS",
        "status": "PROCESSING",
        "substatus": "READY_TO_SHIP",
        "prices": prices,
        "items": [{"offerId": "example", "count": count, "prices": prices}],
    }


def money_part(value, currency="CNY"):
    return {"value": value, "currencyId": currency}


def test_yandex_order_amount_includes_subsidy_and_excludes_delivery(store):
    row = yandex_price_row(
        {
            "payment": money_part(48.1),
            "subsidy": money_part(25.9),
            "delivery": {"payment": money_part(10), "subsidy": money_part(5)},
        }
    )
    row["items"] = [
        {
            "offerId": sku,
            "count": 1,
            "prices": {
                "payment": money_part(24.05),
                "subsidy": money_part(12.95),
            },
        }
        for sku in ("sku-a", "sku-b")
    ]
    result = YandexOrderAdapter(CONFIG).normalize(row)
    assert result.amount == "74.00" and result.currency == "CNY"
    assert result.amount_breakdown.payment == "48.10"
    assert result.amount_breakdown.subsidy == "25.90"
    assert [item.amount for item in result.items] == ["37.00", "37.00"]
    # 新金额与明细须经持久化后原样返回，而不是仅在适配器中有效。
    store.enqueue(
        OrderEvent(
            platform="yandex",
            account_id="4",
            topic="ORDER_UPDATED",
            resource="62668010304",
        )
    )
    now = time.time()
    job = store.claim({"yandex": "4"}, now=now)
    assert store.save_snapshot(job, result, now=now)
    saved = store.read({"yandex": "4"})["items"][0]
    assert saved["amount_breakdown"]["subsidy"] == "25.90"
    assert saved["items"][0]["amount"] == "37.00"


def test_yandex_cashback_decimal_sum_is_not_multiplied_by_quantity():
    result = YandexOrderAdapter(CONFIG).normalize(
        yandex_price_row(
            {
                "payment": money_part(0.1),
                "subsidy": money_part(0.2),
                "cashback": money_part(0.3),
            },
            count=3,
        )
    )
    assert result.amount == result.items[0].amount == "0.60"
    assert result.amount_breakdown.cashback == "0.30"


@pytest.mark.parametrize(
    "prices,amount",
    [
        (None, ""),
        ({"subsidy": money_part(25.9)}, ""),
        ({"payment": money_part(0)}, "0.00"),
        ({"payment": money_part(48.1), "subsidy": None, "cashback": None}, "48.10"),
    ],
)
def test_yandex_missing_amount_is_distinct_from_zero(prices, amount):
    result = YandexOrderAdapter(CONFIG).normalize(yandex_price_row(prices))
    assert result.amount == amount
    assert (result.amount_breakdown is None) == (amount == "")


@pytest.mark.parametrize(
    "part",
    [
        money_part("NaN"),
        money_part("Infinity"),
        money_part(-1),
        money_part("oops"),
        money_part(25.9, "RUR"),
    ],
)
def test_yandex_invalid_amount_or_mixed_currency_is_rejected(part):
    from erp_web.schemas.orders import OrderDataError

    with pytest.raises(OrderDataError):
        YandexOrderAdapter(CONFIG).normalize(
            yandex_price_row(
                {
                    "payment": money_part(48.1),
                    "subsidy": part,
                }
            )
        )


def test_persisted_old_order_retains_payment_without_inventing_subsidy(store):
    old = yandex_price_row(None)
    result = YandexOrderAdapter(CONFIG).normalize(old)
    raw = result.model_dump(exclude={"amount_breakdown"})
    raw["amount"] = "48.1"
    raw["currency"] = "CNY"
    for item in raw["items"]:
        for key in ("amount", "currency", "amount_breakdown"):
            item.pop(key)
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO orders VALUES (?,?,?,?,?,?,?)",
            (
                result.identity,
                "yandex",
                "4",
                result.state,
                json.dumps(raw),
                0,
                "",
            ),
        )
        conn.commit()
    saved = store.read({"yandex": "4"})["items"][0]
    assert saved["amount"] == "48.1"
    assert saved["amount_breakdown"] is None
    assert saved["items"][0]["amount"] == ""


@pytest.mark.parametrize(
    ("shipment", "expected"),
    [
        ({"shipmentDate": "2026-10-13"}, "2026-10-13"),
        (
            {"shipmentDate": "2026-10-13", "shipmentTime": "12:30:00"},
            "2026-10-13T12:30:00",
        ),
        ({"shipmentDate": "2026-10-13", "shipmentTime": None}, "2026-10-13"),
        ({}, ""),
    ],
)
def test_yandex_shipment_preserves_platform_precision(shipment, expected):
    row = yandex_price_row(None)
    row["delivery"] = {"shipment": shipment, "dates": {"toDate": "2026-10-20"}}
    assert YandexOrderAdapter(CONFIG).normalize(row).shipment_deadline == expected


def test_yandex_shipment_date_rejects_invalid_calendar():
    row = yandex_price_row(None)
    row["delivery"] = {"shipment": {"shipmentDate": "2026-02-30"}}
    with pytest.raises(ValueError, match="发货日期或时间格式无效"):
        YandexOrderAdapter(CONFIG).normalize(row)


def test_yandex_resync_fills_old_snapshot_shipment_date(store, monkeypatch):
    row = yandex_price_row(None)
    monkeypatch.setattr(
        "erp_web.runtime_units.orders_yandex.request_yandex_json",
        lambda method, *args, **kwargs: {"result": {"shipments": []}} if method == "PUT" else {"orders": [row]},
    )
    svc = service(store, {"yandex": YandexOrderAdapter})
    for sequence in (1, 2):
        if sequence == 2:
            row["delivery"] = {"shipment": {"shipmentDate": "2026-10-13"}}
        store.enqueue(
            OrderEvent(
                platform="yandex",
                account_id="4",
                topic="ORDER_UPDATED",
                resource="62668010304",
                payload={"sequence": sequence},
            )
        )
        assert svc.process_one("yandex")
    saved = store.read({"yandex": "4"})["items"][0]
    assert saved["shipment_deadline"] == "2026-10-13"


@pytest.mark.parametrize(("site", "prefix"), [("CBT", "/marketplace"), ("MLM", "")])
def test_ml_dispatch_deadline_uses_sla(monkeypatch, site, prefix):
    config = deepcopy(CONFIG)
    config["mercadolibre"]["account_site_id"] = site
    adapter = MercadoLibreOrderAdapter(config)
    calls = []

    def request(path):
        calls.append(path)
        if path.endswith("/sla"):
            return {"expected_date": "2026-10-13T18:00:00-03:00"}
        return {"status": "ready_to_ship", "logistic_type": "cross_docking"}

    monkeypatch.setattr(adapter, "request", request)
    row = {"id": 7, "seller": {"id": 1}, "status": "paid", "shipping": {"id": 8}}
    result = adapter.normalize(row)
    assert calls[-1] == f"{prefix}/shipments/8/sla"
    assert result.shipment_deadline == "2026-10-13T18:00:00-03:00"
    calls.clear()
    adapter.normalize({**row, "status": "cancelled"})
    assert not any(path.endswith("/sla") for path in calls)


def test_ozon_dispatch_date_uses_shipment_field():
    row = {
        "posting_number": "10-1",
        "status": "awaiting_packaging",
        "shipment_date": "2026-10-13T12:00:00Z",
        "delivery_date": "2026-10-20T12:00:00Z",
    }
    assert (
        OzonOrderAdapter(CONFIG).normalize(row, "fbs").shipment_deadline
        == row["shipment_date"]
    )


def test_order_sync_health_uses_business_scope_and_ignores_old_credentials(store):
    from erp_web.runtime_units.order_notifications import order_request_scopes
    from erp_web.schemas.external_requests import RequestFailure
    from erp_web.services.external_request_context import credential_fingerprint
    from dataclasses import replace
    external = get_context().external_requests
    scopes = order_request_scopes(CONFIG)
    svc = OrderNotificationService(store, lambda: deepcopy(CONFIG), config_store=get_context().config, adapters={}, parser=parse_notification,
                                   start_worker=False, external_manager=external, request_scopes=order_request_scopes)
    yandex = scopes['yandex'][0]
    assert yandex.account_id == '5'  # 订单以 campaign 归属，请求控制按 business 归属。
    old = replace(yandex, credential_id=credential_fingerprint('old-key'))
    external.limiter.record_failure(old, 'req-1', RequestFailure('YANDEX_AUTH_FAILED', '旧凭据失效', 'credential'), sent_at=time.time())
    external.limiter.record_failure(replace(yandex, interface='/unrelated'), 'req-2', RequestFailure('YANDEX_AUTH_FAILED', '其他接口', 'interface', status=403), sent_at=time.time())
    assert next(r for r in svc.sync_status() if r['platform'] == 'yandex')['status'] == 'idle'
    external.limiter.record_failure(yandex, 'req-3', RequestFailure('YANDEX_RATE_LIMITED', '平台限流', 'interface', resume_at=time.time()+60, status=420), sent_at=time.time())
    health = next(r for r in svc.sync_status() if r['platform'] == 'yandex')
    assert health['status'] == 'cooldown'
    external.limiter.record_success(yandex, 'req-4')
    svc.sync('yandex')
    job = store.claim({'yandex': '4'}, now=time.time())
    assert job is not None
    store.finish(job, now=time.time())
    external.limiter._cooldowns.pop(('yandex', '5', 'interface', yandex.interface), None)
    health = next(r for r in svc.sync_status() if r['platform'] == 'yandex')
    assert health['status'] == 'done' and health['last_success_at']


def test_order_sync_cooling_does_not_exhaust_retry_and_manual_sync_wakes_job(store):
    from erp_web.runtime_units.order_notifications import order_request_scopes
    from erp_web.schemas.external_requests import ExternalRequestBlocked, RequestFailure
    external = get_context().external_requests
    scope = order_request_scopes(CONFIG)['yandex'][0]
    resume = time.time() + 120
    failure = RequestFailure('YANDEX_RATE_LIMITED', '平台限流', 'interface', resume_at=resume, status=420)
    external.limiter.record_failure(scope, 'req-cool', failure, sent_at=time.time())
    class Adapter:
        def sync(self):
            raise ExternalRequestBlocked(failure)
    svc = OrderNotificationService(store, lambda: deepcopy(CONFIG), config_store=get_context().config, adapters={'yandex': lambda c: Adapter()}, parser=parse_notification,
                                   start_worker=False, external_manager=external, request_scopes=order_request_scopes)
    svc.sync('yandex')
    with store.connect() as conn:
        conn.execute("UPDATE inbox SET attempts=8")
        conn.commit()
    svc.process_one('yandex')
    row = store.read({'yandex': '4'})['notifications'][0]
    assert row['status'] == 'failed'
    assert not svc.process_one('yandex', now=resume + 1)
    svc.sync('yandex')
    assert store.claim({'yandex': '4'}, now=time.time()) is not None


def test_idle_worker_does_not_schedule_platform_queries(store, monkeypatch):
    svc = service(store, {})
    monkeypatch.setattr(svc.stop_event, "wait", lambda _: svc.stop_event.set())
    svc._run("ozon")
    assert store.read({"ozon": "3"})["notifications"] == []


def test_explicit_sync_failure_waits_for_next_user_request(store):
    calls = []
    class Adapter:
        def sync(self):
            calls.append("sync")
            raise TimeoutError("平台不可用")
    svc = service(store, {"ozon": lambda _: Adapter()})
    svc.sync("ozon")
    assert svc.process_one("ozon")
    assert store.read({"ozon": "3"})["notifications"][0]["status"] == "failed"
    assert not svc.process_one("ozon", now=time.time() + 86400)
    assert calls == ["sync"]
    svc.sync("ozon")
    assert svc.process_one("ozon")
    assert calls == ["sync", "sync"]


@pytest.mark.parametrize("status", ["retry", "running"])
def test_legacy_sync_retry_and_expired_lease_require_manual_restart(store, status):
    now = time.time()
    store.schedule({"ozon": "3"}, now=now)
    with store.connect() as conn:
        conn.execute("UPDATE inbox SET status=?,next_attempt=0,lease_until=0", (status,))
        conn.commit()
    assert store.claim({"ozon": "3"}, now=now) is None
    assert store.read({"ozon": "3"})["notifications"][0]["status"] == "failed"
    assert store.sync_status({"ozon": "3"})[0]["next_attempt"] == 0
    store.schedule({"ozon": "3"}, now=now)
    assert store.claim({"ozon": "3"}, now=now) is not None


def test_manual_sync_reclaims_expired_task_before_background_scan(store):
    now = time.time()
    first = store.schedule({"ozon": "3"}, now=now)
    stale = store.claim({"ozon": "3"}, now=now)
    assert store.schedule({"ozon": "3"}, now=now+181) == first
    fresh = store.claim({"ozon": "3"}, now=now+181)
    assert fresh is not None and fresh["claim"] != stale["claim"]
    assert not store.save_snapshot(stale, snapshot(state="pending_shipment"), now=now+182)


def test_order_sync_refreshes_persisted_progress_once_per_order_and_not_on_local_reads(store):
    class Adapter:
        def __init__(self, _): pass
        def sync(self):
            yield snapshot(state='pending_shipment')
            yield snapshot(state='pending_shipment')
    calls = []
    def progress(order_id, checkpoint):
        assert store.read({'ozon': '3'})['items'][0]['id'] == order_id
        checkpoint()
        calls.append(order_id)
        return True
    svc = service(store, {'ozon': Adapter})
    svc.progress_sync = progress
    svc.sync('ozon')
    svc.process_one('ozon')
    assert calls == [snapshot().identity]
    assert svc.sync_status()[1]['status'] == 'done'
    store.read({'ozon': '3'}); store.summary({'ozon': '3'})
    assert len(calls) == 1
    svc.sync('ozon'); svc.process_one('ozon')
    assert len(calls) == 2


def test_domain_refresh_failure_does_not_rollback_orders_or_skip_other_orders(store):
    class Adapter:
        def __init__(self, _): pass
        def sync(self):
            yield snapshot(state='pending_shipment')
            yield snapshot(state='pending_shipment').model_copy(update={'order_id': 'other'})
    calls = []
    def progress(order_id, checkpoint):
        calls.append(order_id)
        return len(calls) != 1
    svc = service(store, {'ozon': Adapter}); svc.progress_sync = progress
    svc.sync('ozon'); svc.process_one('ozon')
    page = store.read({'ozon': '3'})
    assert page['total'] == 2 and len(calls) == 2
    assert page['notifications'][0]['status'] == 'failed'
    assert '部分采购或仓库状态未更新' in page['notifications'][0]['error']
    assert not svc.process_one('ozon')


def test_progress_checkpoint_stops_after_account_switch(store):
    class Adapter:
        def __init__(self, _): pass
        def sync(self): yield snapshot(state='pending_shipment')
    svc = service(store, {'ozon': Adapter})
    def progress(order_id, checkpoint):
        svc.config_provider = lambda: {}
        checkpoint()
        pytest.fail('切换账号后不得继续查询')
    svc.progress_sync = progress
    svc.sync('ozon'); svc.process_one('ozon')
    assert store.read({'ozon': '3'})['notifications'][0]['status'] == 'failed'


def test_progress_cannot_revive_expired_order_lease(store):
    store.enqueue(event())
    job = store.claim({'ozon': '3'}, now=time.time())
    now = time.time()
    assert store.renew_claim(job, now=now+100)
    assert not store.renew_claim(job, now=now+281)


def test_notification_also_refreshes_progress_after_snapshot(store):
    class Adapter:
        def __init__(self, _): pass
        def read(self, _): yield snapshot(state='pending_shipment')
    calls = []
    svc = service(store, {'ozon': Adapter})
    svc.progress_sync = lambda order_id, checkpoint: calls.append(order_id) or True
    store.enqueue(event()); svc.process_one('ozon')
    assert calls == [snapshot().identity]


def test_automatic_sync_cooldown_survives_restart_and_failure_but_manual_bypasses(store):
    now = time.time()
    first = store.schedule({'ozon': '3'}, now=now, automatic=True)
    job = store.claim({'ozon': '3'}, now=now)
    store.finish(job, error='模拟失败', now=now+1)
    reopened = OrderNotificationStore(store.path)
    assert reopened.schedule({'ozon': '3'}, now=now+5*3600-1, automatic=True) == []
    manual = reopened.schedule({'ozon': '3'}, now=now+2)
    assert manual and manual != first
    job = reopened.claim({'ozon': '3'}, now=now+2)
    reopened.finish(job, now=now+3)
    assert reopened.schedule({'ozon': '3'}, now=now+5*3600, automatic=True)


def test_automatic_sync_cooldown_is_atomic_and_scoped_to_platform_account(store):
    now = time.time()
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda _: store.schedule({'ozon': '3'}, now=now, automatic=True), range(5)))
    assert sum(bool(result) for result in results) == 1
    assert store.schedule({'ozon': 'other'}, now=now+1, automatic=True)
    assert store.schedule({'yandex': '3'}, now=now+1, automatic=True)
    assert store.schedule({'ozon': '3', 'yandex': '3'}, now=now+2, automatic=True) == []


def test_automatic_sync_request_contract_and_service_forwarding(store):
    from erp_web.schemas.requests import validate_request_payload
    from erp_web.facades import order_notification_facade as facade
    from types import SimpleNamespace
    body = validate_request_payload({'platform': 'ozon', 'automatic': True}, endpoint='/api/orders/sync')
    svc = service(store, {})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(facade, 'get_context', lambda: SimpleNamespace(order_notifications=svc))
        assert facade.command('sync', body)['operation_ids']
        assert facade.command('sync', body)['operation_ids'] == []
    assert validate_request_payload({'automatic': 'false'}, endpoint='/api/orders/sync')['automatic'] is False
    with pytest.raises(ValueError):
        validate_request_payload({'automatic': 'invalid'}, endpoint='/api/orders/sync')


def _yandex_window_filter(orders_by_id, body, today):
    """按 Yandex 官方 getBusinessOrders 规则过滤：缺 dates 时默认近 30 天创建窗口，含头不含尾且跨度 <= 30 天。"""
    from datetime import date, datetime, timedelta, timezone

    msk = timezone(timedelta(hours=3))
    dates = body.get("dates") or {}
    if dates:
        start = date.fromisoformat(dates["creationDateFrom"])
        end = date.fromisoformat(dates["creationDateTo"])
        assert 1 <= (end - start).days <= 30
    else:
        start = today - timedelta(days=30)
        end = today + timedelta(days=1)
    campaigns = set(body.get("campaignIds") or [])
    order_ids = set(body.get("orderIds") or [])
    matched = []
    for row in orders_by_id.values():
        if campaigns and row["campaignId"] not in campaigns:
            continue
        if order_ids and row["orderId"] not in order_ids:
            continue
        created = datetime.fromisoformat(row["creationDate"].replace("Z", "+00:00")).astimezone(msk).date()
        if start <= created < end:
            matched.append(deepcopy(row))
    return {"orders": matched}


def _seed_yandex_snapshot(store, snap, *, checked_at="2026-10-29T14:21:33+00:00", drop_created_at=False):
    from erp_web.schemas.orders import timestamp as to_ts

    raw = snap.model_dump()
    if drop_created_at:
        raw.pop("created_at", None)
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO orders VALUES (?,?,?,?,?,?,?)",
            (
                snap.identity,
                "yandex",
                snap.account_id,
                snap.state,
                json.dumps(raw, ensure_ascii=False),
                to_ts(snap.updated_at),
                checked_at,
            ),
        )
        conn.commit()


def test_yandex_sync_batches_known_old_orders_by_creation_window_and_limit(store, monkeypatch):
    from datetime import date

    today = date(2026, 12, 2)
    remote = {
        9001: {
            "orderId": 9001, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERY", "substatus": "DELIVERY_CUSTOMS_ARRIVED",
            "creationDate": "2026-11-29T12:00:00+03:00",
            "updateDate": "2026-11-30T21:14:36+03:00",
        },
        7001: {
            "orderId": 7001, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": "2026-08-10T10:00:00+03:00",
            "updateDate": "2026-09-05T10:00:00+03:00",
        },
    }
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="7001", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            created_at="2026-08-10T10:00:00+03:00",
            updated_at="2026-08-20T10:00:00+03:00",
        ),
    )
    for idx in range(52):
        oid = 8000 + idx
        campaign = 4 if idx % 2 == 0 else 6
        day = f"2026-10-{(idx % 9) + 4:02d}T09:00:00+03:00"
        remote[oid] = {
            "orderId": oid, "campaignId": campaign, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": day, "updateDate": "2026-11-05T10:00:00+03:00",
        }
        _seed_yandex_snapshot(
            store,
            OrderSnapshot(
                platform="yandex", account_id=str(campaign), order_id=str(oid), fulfillment="FBS",
                status="DELIVERY", state="shipped",
                created_at=day, updated_at="2026-10-28T10:00:00+03:00",
            ),
        )

    post_bodies = []

    def request(method, path, token, body=None, **kwargs):
        if method == "GET":
            return {"campaigns": [
                {"id": 4, "business": {"id": 5}, "domain": "经济店"},
                {"id": 6, "business": {"id": 5}, "domain": "快线店"},
            ]}
        post_bodies.append(deepcopy(body))
        return _yandex_window_filter(remote, body, today)

    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.request_yandex_json", request)
    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.enrich_yandex_handover", lambda rows, **kw: rows)

    svc = OrderNotificationService(
        store,
        lambda: deepcopy(CONFIG),
        config_store=get_context().config,
        adapters={
            "yandex": lambda cfg: YandexOrderAdapter(
                cfg,
                shops={row.account_id: row.name for row in svc.shops(cfg) if row.platform == "yandex"},
                on_shops=lambda names: svc.save_yandex_shops(cfg, names),
                today_provider=lambda: today,
            )
        },
        parser=parse_notification,
        start_worker=False,
    )
    svc.sync("yandex")
    assert svc.process_one("yandex")

    # 1 次全量默认窗口 + 1 次 8 月单 + 2 次 10 月合批（50 + 2），总共仅 4 次 POST。
    assert len(post_bodies) == 4
    assert post_bodies[0] == {"campaignIds": [4, 6]}
    batch_sizes = sorted(len(body["orderIds"]) for body in post_bodies[1:])
    assert batch_sizes == [1, 2, 50]
    assert all(body.get("dates") for body in post_bodies[1:])

    page = store.read(svc.accounts(), limit=100)
    assert page["counts"] == {"delivered": 53, "shipped": 1}
    assert page["notifications"][0]["status"] == "done"


def test_yandex_sync_legacy_snapshots_without_created_at_backfill_and_reconcile(store, monkeypatch):
    from datetime import date

    today = date(2026, 12, 2)
    remote = {
        64348262851: {
            "orderId": 64348262851, "campaignId": 6, "programType": "FBS",
            "status": "DELIVERY", "substatus": "DELIVERY_CUSTOMS_ARRIVED",
            "creationDate": "2026-11-20T10:00:00+03:00",
            "updateDate": "2026-11-30T21:14:36+03:00",
        },
        62668010304: {
            "orderId": 62668010304, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": "2026-10-04T18:22:50+03:00",
            "updateDate": "2026-11-08T08:03:01+03:00",
        },
        63000379456: {
            "orderId": 63000379456, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERY", "substatus": "DELIVERY_CUSTOMS_CLEARED",
            "creationDate": "2026-10-12T09:51:07+03:00",
            "updateDate": "2026-10-28T23:14:02+03:00",
        },
        61000000001: {
            "orderId": 61000000001, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": "2026-09-10T10:00:00+03:00",
            "updateDate": "2026-11-02T10:00:00+03:00",
        },
    }
    # 模拟升级前缺少 created_at 的旧快照。
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="62668010304", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            updated_at="2026-10-16T04:06:06+03:00", shipment_deadline="2026-10-13",
        ),
        drop_created_at=True,
    )
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="63000379456", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            updated_at="2026-10-28T23:14:02+03:00", shipment_deadline="2026-10-29",
        ),
        drop_created_at=True,
    )
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="61000000001", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            updated_at="2026-10-28T20:00:00+03:00", shipment_deadline="2026-10-28",
        ),
        drop_created_at=True,
    )

    post_bodies = []

    def request(method, path, token, body=None, **kwargs):
        if method == "GET":
            return {"campaigns": [
                {"id": 4, "business": {"id": 5}, "domain": "经济店"},
                {"id": 6, "business": {"id": 5}, "domain": "快线店"},
            ]}
        post_bodies.append(deepcopy(body))
        return _yandex_window_filter(remote, body, today)

    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.request_yandex_json", request)
    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.enrich_yandex_handover", lambda rows, **kw: rows)

    svc = OrderNotificationService(
        store,
        lambda: deepcopy(CONFIG),
        config_store=get_context().config,
        adapters={
            "yandex": lambda cfg: YandexOrderAdapter(
                cfg,
                shops={row.account_id: row.name for row in svc.shops(cfg) if row.platform == "yandex"},
                on_shops=lambda names: svc.save_yandex_shops(cfg, names),
                today_provider=lambda: today,
            )
        },
        parser=parse_notification,
        start_worker=False,
    )
    svc.sync("yandex")
    assert svc.process_one("yandex")

    # 1 次默认列表 + 1 次 10 月窗口（一次命中两笔 10 月单）+ 1 次 9 月窗口（命中 9 月单）。
    assert len(post_bodies) == 3
    assert set(post_bodies[1]["orderIds"]) == {62668010304, 63000379456, 61000000001}
    assert post_bodies[2]["orderIds"] == [61000000001]

    page = store.read(svc.accounts())
    assert page["counts"] == {"delivered": 2, "shipped": 2}
    assert page["notifications"][0]["status"] == "done"
    # 状态和 updateDate 均未变的在途老单 63000379456 也已补齐 created_at。
    still_shipped = store.find_order("yandex", "4", "63000379456")
    assert still_shipped is not None
    assert still_shipped.created_at == "2026-10-12T09:51:07+03:00"

    # 第二次同步不再需要旧单回溯，直接按已保存的 created_at 精准窗口 1 次查回。
    post_bodies.clear()
    svc.sync("yandex")
    assert svc.process_one("yandex")
    assert len(post_bodies) == 2
    assert post_bodies[1] == {
        "campaignIds": [4],
        "orderIds": [63000379456],
        "dates": {"creationDateFrom": "2026-10-11", "creationDateTo": "2026-10-14"},
    }


def test_yandex_sync_partial_missing_historical_orders_saves_found_and_reports_error(store, monkeypatch):
    from datetime import date

    today = date(2026, 12, 2)
    remote = {
        62668010304: {
            "orderId": 62668010304, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": "2026-10-04T18:22:50+03:00",
            "updateDate": "2026-11-08T08:03:01+03:00",
        },
    }
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="62668010304", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            updated_at="2026-10-16T04:06:06+03:00", shipment_deadline="2026-10-13",
        ),
        drop_created_at=True,
    )
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="50000000001", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            updated_at="2026-10-20T04:06:06+03:00", shipment_deadline="2026-10-20",
        ),
        drop_created_at=True,
    )

    lookback_calls = []

    def request(method, path, token, body=None, **kwargs):
        if method == "GET":
            return {"campaigns": [{"id": 4, "business": {"id": 5}, "domain": "经济店"}]}
        if body.get("orderIds"):
            lookback_calls.append(deepcopy(body))
        return _yandex_window_filter(remote, body, today)

    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.request_yandex_json", request)
    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.enrich_yandex_handover", lambda rows, **kw: rows)

    svc = OrderNotificationService(
        store,
        lambda: deepcopy(CONFIG),
        config_store=get_context().config,
        adapters={"yandex": lambda cfg: YandexOrderAdapter(cfg, today_provider=lambda: today)},
        parser=parse_notification,
        start_worker=False,
    )
    svc.sync("yandex")
    assert svc.process_one("yandex")

    # 缺失单达到 6 窗口回溯上限后停止，不无限循环；已查回单已保存，未查回单保持 shipped 不判取消。
    assert len(lookback_calls) == 6
    page = store.read({"yandex": "4"})
    assert page["counts"] == {"delivered": 1, "shipped": 1}
    assert store.find_order("yandex", "4", "62668010304").state == "delivered"
    assert store.find_order("yandex", "4", "50000000001").state == "shipped"
    assert page["notifications"][0]["status"] == "failed"
    assert "部分历史订单" in page["notifications"][0]["error"]


def test_yandex_webhook_reuses_local_created_at_and_legacy_lookback_for_old_orders(store, monkeypatch):
    from datetime import date

    today = date(2026, 12, 2)
    remote = {
        63000379456: {
            "orderId": 63000379456, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": "2026-10-12T09:51:07+03:00",
            "updateDate": "2026-11-01T13:50:54+03:00",
        },
        62668010304: {
            "orderId": 62668010304, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": "2026-10-04T18:22:50+03:00",
            "updateDate": "2026-11-08T08:03:01+03:00",
        },
        62888701827: {
            "orderId": 62888701827, "campaignId": 4, "programType": "FBS",
            "status": "DELIVERED", "substatus": "",
            "creationDate": "2026-10-09T14:00:00+03:00",
            "updateDate": "2026-11-07T10:00:00+03:00",
        },
    }
    # 1) 已有 created_at 的超 30 天订单。
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="63000379456", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            created_at="2026-10-12T09:51:07+03:00",
            updated_at="2026-10-28T23:14:02+03:00",
        ),
    )
    # 2) 无 created_at 的旧快照。
    _seed_yandex_snapshot(
        store,
        OrderSnapshot(
            platform="yandex", account_id="4", order_id="62668010304", fulfillment="FBS",
            status="DELIVERY", state="shipped",
            updated_at="2026-10-16T04:06:06+03:00", shipment_deadline="2026-10-13",
        ),
        drop_created_at=True,
    )

    calls = []

    def request(method, path, token, body=None, **kwargs):
        calls.append(deepcopy(body))
        return _yandex_window_filter(remote, body, today)

    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.request_yandex_json", request)
    monkeypatch.setattr("erp_web.runtime_units.orders_yandex.enrich_yandex_handover", lambda rows, **kw: rows)

    svc = OrderNotificationService(
        store,
        lambda: deepcopy(CONFIG),
        config_store=get_context().config,
        adapters={"yandex": lambda cfg: YandexOrderAdapter(cfg, today_provider=lambda: today)},
        parser=parse_notification,
        start_worker=False,
    )

    # 场景 1：已有 created_at，1 次精准日期请求直接命中。
    store.enqueue(OrderEvent(platform="yandex", account_id="4", topic="ORDER_STATUS_UPDATED", resource="63000379456"))
    assert svc.process_one("yandex")
    assert calls == [{
        "campaignIds": [4],
        "orderIds": [63000379456],
        "dates": {"creationDateFrom": "2026-10-11", "creationDateTo": "2026-10-14"},
    }]
    assert store.find_order("yandex", "4", "63000379456").state == "delivered"

    # 场景 2：无 created_at 旧快照，跳过无效默认 30 天窗口，直接按最早锚点命中并补齐 created_at。
    calls.clear()
    store.enqueue(OrderEvent(platform="yandex", account_id="4", topic="ORDER_UPDATED", resource="62668010304"))
    assert svc.process_one("yandex")
    assert len(calls) == 1
    assert calls[0]["dates"] == {"creationDateFrom": "2026-09-15", "creationDateTo": "2026-10-15"}
    updated = store.find_order("yandex", "4", "62668010304")
    assert updated.state == "delivered" and updated.created_at == "2026-10-04T18:22:50+03:00"

    # 场景 3：全新 ORDER_CREATED 未就绪时只查 1 次默认窗口，不浪费 6 次历史回溯。
    calls.clear()
    store.enqueue(OrderEvent(platform="yandex", account_id="4", topic="ORDER_CREATED", resource="999999999"))
    assert svc.process_one("yandex")
    assert calls == [{"campaignIds": [4], "orderIds": [999999999]}]
    assert store.read({"yandex": "4"})["notifications"][0]["status"] == "retry"

    # 场景 4：本地尚未入库的超 30 天老单收到 ORDER_STATUS_UPDATED，经回溯窗口查回并入库。
    calls.clear()
    store.enqueue(OrderEvent(platform="yandex", account_id="4", topic="ORDER_STATUS_UPDATED", resource="62888701827"))
    assert svc.process_one("yandex")
    assert len(calls) == 2
    assert "dates" not in calls[0]
    assert calls[1]["dates"] == {"creationDateFrom": "2026-10-04", "creationDateTo": "2026-11-03"}
    assert store.find_order("yandex", "4", "62888701827").state == "delivered"
