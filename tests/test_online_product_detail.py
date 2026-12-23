"""在线 SKU 自动详情与主动刷新共用真实服务，验证内容新鲜度和请求次数。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Lock
from uuid import uuid4

import pytest

from erp_web.context import get_context
from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.schemas.ai_tools import AiToolCommand
from erp_web.services.ai_tool_runtime import AiToolRuntime
from erp_web.services.online_product_service import OnlineProductService
from tests.approval_support import _execution
from tests.test_online_products import RemoteFixture, listing, price_request


@pytest.fixture
def details(monkeypatch):
    app = get_context()
    config = {"mercadolibre": {"user_id": "seller"}}
    monkeypatch.setattr(app.config, "load_store_config", lambda: config)
    remote = RemoteFixture()
    service = OnlineProductService(app, adapter_factories={"mercadolibre": lambda _: remote}, start_worker=False)
    app._online_products = service
    service.store.save(remote.rows["CBT1"])
    reads = []
    original = remote.read

    def read(remote_id):
        reads.append(remote_id)
        return original(remote_id)

    monkeypatch.setattr(remote, "read", read)
    execution = replace(_execution(), permissions=frozenset({"online_product.read", "online_product.sync"}), allow_write=True)
    runtime = AiToolRuntime(toolset=build_global_chat_toolset(app), execution_context=execution)
    yield service, remote, reads, config, runtime, execution
    service.close()


def call(runtime, tool="online_products_read", **arguments):
    result = runtime.execute(AiToolCommand(call_id=uuid4().hex, tool_name=tool, tool_version="1", arguments=arguments, round=1))
    assert result.ok, result.to_dict()
    return result.to_dict()["output"]


@pytest.mark.parametrize("refresh_first", [True, False])
def test_auto_detail_and_refresh_share_success_in_either_order(details, refresh_first):
    service, remote, reads, _, runtime, _ = details
    remote.rows["CBT1"].content.update(description="平台最新描述", attributes=[{"id": "color", "value_name": "红色"}])
    remote.rows["CBT1"].title = "平台最新标题"
    before = service.store.get("CBT1")
    if refresh_first:
        result = call(runtime, "online_products_refresh_detail", listing_id="CBT1")
    else:
        result = call(runtime, id="CBT1")
    assert result["item"]["title"] == "平台最新标题"
    assert result["item"]["content"]["description"] == "平台最新描述"
    assert result["item"]["version"] != before.version
    fields = call(runtime, id="CBT1", fields=["content.description", "content.attributes"])
    assert fields["records"][0]["values"] == {
        "content.description": "平台最新描述", "content.attributes": [{"id": "color", "value_name": "红色"}]}
    assert fields["item"] is None
    refreshed = call(runtime, "online_products_refresh_detail", listing_id="CBT1")
    assert refreshed["item"] == result["item"]
    assert reads == ["CBT1"] and not remote.writes


def test_new_ai_execution_fetches_changed_remote_content(details):
    _, remote, reads, _, runtime, execution = details
    first = call(runtime, id="CBT1")
    remote.rows["CBT1"].content["description"] = "下一轮平台新内容"
    assert call(runtime, id="CBT1")["item"] == first["item"]
    new_runtime = AiToolRuntime(toolset=runtime.toolset, execution_context=replace(execution, task_run_id="next-run"))
    result = call(new_runtime, id="CBT1", fields=["content.description"])
    assert result["records"][0]["values"]["content.description"] == "下一轮平台新内容"
    assert reads == ["CBT1", "CBT1"]


def test_snapshot_change_invalidates_same_round_read(details):
    service, remote, reads, _, runtime, _ = details
    call(runtime, id="CBT1")
    current = service.store.get("CBT1")
    current.content["description"] = "并发保存的本地内容"
    service.store.save(current)
    remote.rows["CBT1"].content["description"] = "平台当前内容"
    result = call(runtime, id="CBT1")
    assert result["item"]["content"]["description"] == "平台当前内容"
    assert reads == ["CBT1", "CBT1"]


def test_submission_invalidates_read_and_keeps_independent_prewrite_check(details):
    service, remote, reads, _, runtime, _ = details
    call(runtime, id="CBT1")
    job = service.change(price_request(service))["job"]
    assert service.run_once()
    assert service.store.job(job["id"])["status"] == "confirmed"
    result = call(runtime, id="CBT1", fields=["prices"])
    assert result["records"][0]["values"]["prices"][0]["amount"] == "15.25"
    # 首次取数、后台写前核验、修改后重新读取各一次。
    assert reads == ["CBT1", "CBT1", "CBT1"] and len(remote.writes) == 1


def test_parallel_refresh_and_auto_read_join_one_remote_query(details, monkeypatch):
    service, remote, reads, _, runtime, _ = details
    second_entered, lock = Event(), Lock()
    count = 0
    original_check = service.store.assert_status_refreshable
    original_read = remote.read

    def check(row):
        nonlocal count
        original_check(row)
        with lock:
            count += 1
            if count == 2:
                second_entered.set()

    def read(remote_id):
        assert second_entered.wait(5), "第二个读取应在第一次网络查询结束前到达"
        return original_read(remote_id)

    monkeypatch.setattr(service.store, "assert_status_refreshable", check)
    monkeypatch.setattr(remote, "read", read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        automatic = pool.submit(call, runtime, id="CBT1")
        explicit = pool.submit(call, runtime, "online_products_refresh_detail", listing_id="CBT1")
        assert automatic.result(timeout=10)["item"] == explicit.result(timeout=10)["item"]
    assert reads == ["CBT1"]


def test_failed_read_keeps_snapshot_and_can_be_explicitly_attempted_again(details):
    service, remote, reads, _, runtime, _ = details
    before = service.store.get("CBT1").model_dump()
    remote.read_error = TimeoutError("本次详情查询超时")
    result = runtime.execute(AiToolCommand(call_id="failed-read", tool_name="online_products_read", tool_version="1",
                                         arguments={"id": "CBT1"}, round=1))
    assert not result.ok and result.error["code"] == "ONLINE_PLATFORM_ERROR"
    assert service.store.get("CBT1").model_dump() == before
    assert reads == ["CBT1"]
    remote.read_error = None
    call(runtime, "online_products_refresh_detail", listing_id="CBT1")
    call(runtime, id="CBT1")
    assert reads == ["CBT1", "CBT1"]


def test_cached_read_still_checks_current_account(details):
    _, _, reads, config, runtime, _ = details
    call(runtime, id="CBT1")
    config["mercadolibre"]["user_id"] = "another-store"
    result = runtime.execute(AiToolCommand(call_id="changed-account", tool_name="online_products_read", tool_version="1",
                                         arguments={"id": "CBT1"}, round=1))
    assert not result.ok and result.error["code"] == "ONLINE_CONFLICT"
    assert reads == ["CBT1"]


def test_list_read_stays_local_and_sku_queries_keep_separate_results(details):
    service, remote, reads, _, runtime, _ = details
    remote.rows["CBT2"] = listing("CBT2")
    service.store.save(remote.rows["CBT2"])
    call(runtime, platform="mercadolibre", view="listings", fields=["content.title"])
    assert reads == []
    for remote_id in ("CBT1", "CBT2"):
        remote.rows[remote_id].content["description"] = "当前内容-" + remote_id
        result = call(runtime, id=remote_id, fields=["content.description"])
        assert result["records"][0]["values"]["content.description"] == "当前内容-" + remote_id
    call(runtime, "online_products_refresh_detail", listing_id="CBT1")
    assert reads == ["CBT1", "CBT2"]


def _yandex_listing(sku: str, *, account_id: str = "biz1:camp1"):
    from erp_web.schemas.online_products import OnlineListing, Capability, PriceScope, StockScope, listing_identity
    lid = listing_identity("yandex", account_id, sku)
    return OnlineListing(
        id=lid,
        platform="yandex",
        account_id=account_id,
        remote_id=sku,
        seller_sku=sku,
        model="business_offer",
        title=f"旧标题-{sku}",
        raw_status="PUBLISHED",
        sale_state="active",
        details_state="unloaded",
        prices=[PriceScope(id="business", label="基础价", amount="100", currency="RUR", writable=True)],
        stocks=[StockScope(id="101", label="仓1", quantity=5, writable=True)],
        content={"title": f"旧标题-{sku}", "description": f"旧描述-{sku}"},
        capabilities={op: Capability(enabled=True, fields=["title", "description"]) for op in ("price", "stock", "content", "sale_state")},
    )


def _setup_yandex_four_warehouse_http(monkeypatch, sku_count: int):
    """构造 1 店铺 4 仓 Yandex 内存 HTTP 夹具，统计每次真实平台请求。"""
    from erp_web.marketplaces import yandex_http as api

    warehouses = [
        {"id": 101 + i, "name": f"仓{i + 1}", "models": [{"placementType": "FBS", "campaignId": 201 + i}]}
        for i in range(4)
    ]
    skus = [f"SKU{i:03d}" for i in range(sku_count)]
    requests_log: list[tuple[str, str]] = []
    log_lock = Lock()

    def record(kind: str, path: str):
        with log_lock:
            requests_log.append((kind, path))

    def fake_warehouses(token, business_id):
        record("warehouses", f"/v2/businesses/{business_id}/warehouses")
        return [dict(w) for w in warehouses]

    def fake_settings(token, business_id):
        record("settings", f"/v2/businesses/{business_id}/settings")
        return {"onlyPartnerMediaContent": False, "currency": "RUR"}

    def fake_request(method, path, token, body=None, *, query=None):
        record(method, path)
        if path.endswith("/offer-mappings"):
            wanted = (body or {}).get("offerIds") or skus
            return {
                "status": "OK",
                "result": {
                    "offerMappings": [
                        {
                            "offer": {
                                "offerId": sku,
                                "name": f"新标题-{sku}",
                                "description": f"新描述-{sku}",
                                "basicPrice": {"value": 199, "currencyId": "RUR"},
                                "pictures": [],
                            },
                            "mapping": {"marketCategoryId": 90401},
                        }
                        for sku in wanted if sku in skus
                    ]
                },
            }
        if path.endswith("/offer-cards"):
            wanted = (body or {}).get("offerIds") or []
            return {
                "status": "OK",
                "result": {
                    "offerCards": [
                        {"offerId": sku, "cardStatus": "HAS_CARD_CAN_UPDATE", "parameterValues": []}
                        for sku in wanted
                    ]
                },
            }
        if path.endswith("/offers"):
            wanted = (body or {}).get("offerIds") or []
            return {
                "status": "OK",
                "result": {
                    "offers": [
                        {"offerId": sku, "status": "PUBLISHED", "basicPrice": {"value": 199, "currencyId": "RUR"}}
                        for sku in wanted
                    ]
                },
            }
        if path.endswith("/hidden-offers"):
            return {"status": "OK", "result": {"hiddenOffers": []}}
        if path.endswith("/offers/stocks"):
            wid = (body or {}).get("partnerWarehouseId")
            wanted = (body or {}).get("offerIds") or []
            return {
                "status": "OK",
                "result": {
                    "partnerWarehouseId": wid,
                    "offers": [
                        {"offerId": sku, "stocks": [{"type": "AVAILABLE", "count": 7}]}
                        for sku in wanted
                    ],
                },
            }
        if path.endswith("/offer-prices"):
            wanted = (body or {}).get("offerIds") or []
            return {
                "status": "OK",
                "result": {
                    "offers": [
                        {"offerId": sku, "price": {"value": 199, "currencyId": "RUR"}}
                        for sku in wanted
                    ]
                },
            }
        raise AssertionError(f"unexpected yandex path: {method} {path}")

    monkeypatch.setattr(api, "fetch_yandex_partner_warehouses", fake_warehouses)
    monkeypatch.setattr(api, "fetch_yandex_business_settings", fake_settings)
    monkeypatch.setattr(api, "request_yandex_json", fake_request)
    return skus, requests_log


@pytest.mark.parametrize("sku_count", [8, 22, 100])
def test_yandex_batch_detail_read_uses_bounded_requests_and_caches_metadata(monkeypatch, sku_count):
    """8/22/100 SKU 在 1 店铺 4 仓下合批请求数固定 ~17 次，二次读取复用 warehouses/settings 降为 15 次。"""
    from erp_web.runtime_units.online_yandex import YandexOnlineAdapter

    app = get_context()
    config = {
        "yandex": {
            "api_token": "tok-yandex-batch",
            "business_id": "biz1",
            "campaign_id": "201",
            "stock_update_mode": "business",
        }
    }
    monkeypatch.setattr(app.config, "load_store_config", lambda: config)
    skus, requests_log = _setup_yandex_four_warehouse_http(monkeypatch, sku_count)
    service = OnlineProductService(app, adapter_factories={"yandex": YandexOnlineAdapter}, start_worker=False)
    app._online_products = service
    try:
        listing_ids = []
        for sku in skus:
            row = _yandex_listing(sku, account_id="biz1:201")
            service.store.save(row)
            listing_ids.append(row.id)
        execution = replace(_execution(), permissions=frozenset({"online_product.read"}), allow_write=False)
        runtime = AiToolRuntime(toolset=build_global_chat_toolset(app), execution_context=execution)

        first = call(runtime, ids=listing_ids, platform="yandex", fields=["content.title"])
        assert first["ok"] is True
        assert first["requested_count"] == sku_count
        assert first["succeeded_count"] == sku_count
        assert first["failed_count"] == 0
        assert first["unattempted_ids"] == []
        assert [r["values"]["content.title"] for r in first["records"][:3]] == ["新标题-SKU000", "新标题-SKU001", "新标题-SKU002"]
        # 1 offer-mappings + 1 warehouses + 4 hidden-offers + 1 offer-cards + 4 campaign/offers + 4 stocks + 1 offer-prices + 1 settings = 17
        assert len(requests_log) == 17, requests_log

        # 同轮再次调用完全命中 _reads 缓存，零额外平台请求。
        cached = call(runtime, ids=listing_ids, platform="yandex", fields=["content.title"])
        assert cached["succeeded_count"] == sku_count
        assert len(requests_log) == 17

        # 新一轮读取应复用已缓存的 warehouses 和 settings，仅 15 次请求。
        requests_log.clear()
        next_runtime = AiToolRuntime(
            toolset=runtime.toolset,
            execution_context=replace(execution, task_run_id="next-run-warm"),
        )
        second = call(next_runtime, ids=listing_ids, platform="yandex", fields=["content.title"])
        assert second["succeeded_count"] == sku_count
        assert len(requests_log) == 15, requests_log
        assert not any(kind in {"warehouses", "settings"} for kind, _ in requests_log)
    finally:
        service.close()


def test_yandex_batch_metadata_singleflight_coalesces_concurrent_cold_reads(monkeypatch):
    """并发冷启动读取共享同一份 warehouses 与 settings 单飞请求。"""
    from erp_web.runtime_units.online_yandex import YandexOnlineAdapter
    from erp_web.marketplaces import yandex_http as api

    app = get_context()
    config = {
        "yandex": {
            "api_token": "tok-yandex-sf",
            "business_id": "biz1",
            "campaign_id": "201",
            "stock_update_mode": "business",
        }
    }
    monkeypatch.setattr(app.config, "load_store_config", lambda: config)
    skus, requests_log = _setup_yandex_four_warehouse_http(monkeypatch, 4)
    wh_started = Event()
    orig_wh = api.fetch_yandex_partner_warehouses

    def slow_warehouses(token, business_id):
        wh_started.set()
        import time as _t
        _t.sleep(0.05)
        return orig_wh(token, business_id)

    monkeypatch.setattr(api, "fetch_yandex_partner_warehouses", slow_warehouses)
    service = OnlineProductService(app, adapter_factories={"yandex": YandexOnlineAdapter}, start_worker=False)
    app._online_products = service
    try:
        lids = []
        for sku in skus:
            row = _yandex_listing(sku, account_id="biz1:201")
            service.store.save(row)
            lids.append(row.id)
        execution = replace(_execution(), permissions=frozenset({"online_product.read"}), allow_write=False)
        runtime = AiToolRuntime(toolset=build_global_chat_toolset(app), execution_context=execution)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(call, runtime, ids=lids[:2], platform="yandex", fields=["content.title"])
            f2 = pool.submit(call, runtime, ids=lids[2:], platform="yandex", fields=["content.title"])
            r1 = f1.result(timeout=10)
            r2 = f2.result(timeout=10)
        assert r1["succeeded_count"] == 2 and r2["succeeded_count"] == 2
        assert sum(1 for kind, _ in requests_log if kind == "warehouses") == 1
        assert sum(1 for kind, _ in requests_log if kind == "settings") == 1
    finally:
        service.close()


def test_overlapping_batch_singleflight_ab_and_bc_is_deadlock_free(monkeypatch):
    """并发 [A,B] 与 [B,C] 共享 B 的在途查询，且先结算 owner 再等 waiter，绝不互等死锁。"""
    from erp_web.schemas.online_products import OnlineSyncBatch

    app = get_context()
    config = {"yandex": {"business_id": "biz1", "campaign_id": "camp1"}}
    monkeypatch.setattr(app.config, "load_store_config", lambda: config)

    rows = {sku: _yandex_listing(sku) for sku in ("A", "B", "C")}
    remote_calls: list[list[str]] = []
    call_lock = Lock()
    first_entered = Event()
    release_first = Event()
    second_done = Event()

    class OverlappingBatchAdapter:
        platform = "yandex"
        account_id = "biz1:camp1"

        def read(self, remote_id):
            raise AssertionError("批量读取不得隐式回退逐 SKU read()")

        def read_many(self, remote_ids):
            with call_lock:
                remote_calls.append(list(remote_ids))
                idx = len(remote_calls)
            if idx == 1:
                first_entered.set()
                assert release_first.wait(5), "等待第二个并发批次进入失败"
            else:
                release_first.set()
                second_done.set()
            listings = []
            for sku in remote_ids:
                updated = rows[sku].model_copy(deep=True)
                updated.title = f"最新-{sku}"
                updated.content["title"] = f"最新-{sku}"
                updated.details_state = "ready"
                listings.append(updated)
            return OnlineSyncBatch("details", listings=listings)

    service = OnlineProductService(app, adapter_factories={"yandex": lambda _: OverlappingBatchAdapter()}, start_worker=False)
    app._online_products = service
    try:
        for row in rows.values():
            service.store.save(row)
        execution = replace(_execution(), permissions=frozenset({"online_product.read"}), allow_write=False)
        runtime = AiToolRuntime(toolset=build_global_chat_toolset(app), execution_context=execution)
        lid_a, lid_b, lid_c = rows["A"].id, rows["B"].id, rows["C"].id

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(call, runtime, ids=[lid_a, lid_b], platform="yandex", fields=["content.title"])
            assert first_entered.wait(5)
            f2 = pool.submit(call, runtime, ids=[lid_b, lid_c], platform="yandex", fields=["content.title"])
            res1 = f1.result(timeout=10)
            res2 = f2.result(timeout=10)

        assert res1["ok"] is True and [r["id"] for r in res1["records"]] == [lid_a, lid_b]
        assert res2["ok"] is True and [r["id"] for r in res2["records"]] == [lid_b, lid_c]
        assert [r["values"]["content.title"] for r in res1["records"]] == ["最新-A", "最新-B"]
        assert [r["values"]["content.title"] for r in res2["records"]] == ["最新-B", "最新-C"]
        # B 仅被请求一次：第一批请求 [A, B]，第二批仅请求 [C] 并等待 B。
        assert sorted(len(batch) for batch in remote_calls) == [1, 2]
        assert sum(batch.count("B") for batch in remote_calls) == 1
    finally:
        service.close()


def test_batch_detail_partial_failure_no_fallback_and_incomplete_not_ready(monkeypatch):
    """部分失败、缺失 ID 与不完整详情保留原快照且不标 ready；失败绝不回退逐 SKU read。"""
    from erp_web.schemas.online_products import OnlineSyncBatch

    app = get_context()
    config = {"yandex": {"business_id": "biz1", "campaign_id": "camp1"}}
    monkeypatch.setattr(app.config, "load_store_config", lambda: config)
    ok_row = _yandex_listing("OK1")
    incomplete_row = _yandex_listing("INC1")
    missing_remote = _yandex_listing("MISS1")
    single_reads = []

    class PartialAdapter:
        platform = "yandex"
        account_id = "biz1:camp1"

        def read(self, remote_id):
            single_reads.append(remote_id)
            raise AssertionError("批量失败不得回退逐件 read")

        def read_many(self, remote_ids):
            good = ok_row.model_copy(deep=True)
            good.title = "完整新标题"
            good.content["title"] = "完整新标题"
            good.details_state = "ready"
            bad = incomplete_row.model_copy(deep=True)
            bad.title = "半成品标题"
            bad.errors = ["库存读取失败"]
            bad.details_state = "ready"
            return OnlineSyncBatch(
                "details",
                listings=[good, bad],
                errors={"MISS1": "Yandex 未返回该 SKU"},
            )

    service = OnlineProductService(app, adapter_factories={"yandex": lambda _: PartialAdapter()}, start_worker=False)
    app._online_products = service
    try:
        for row in (ok_row, incomplete_row, missing_remote):
            service.store.save(row)
        execution = replace(_execution(), permissions=frozenset({"online_product.read"}), allow_write=False)
        runtime = AiToolRuntime(toolset=build_global_chat_toolset(app), execution_context=execution)

        res = call(runtime, ids=[ok_row.id, incomplete_row.id, missing_remote.id, "not-in-store"], platform="yandex", fields=["content.title"])
        assert res["ok"] is False
        assert res["requested_count"] == 4
        assert res["succeeded_count"] == 1
        assert res["failed_count"] == 3
        assert res["unattempted_ids"] == []
        assert res["records"][0]["id"] == ok_row.id
        assert res["records"][0]["values"]["content.title"] == "完整新标题"
        failure_map = {item["id"]: item for item in res["failures"]}
        assert failure_map["not-in-store"]["code"] == "ONLINE_NOT_FOUND"
        assert "不完整" in failure_map[incomplete_row.id]["message"]
        assert "未返回" in failure_map[missing_remote.id]["message"]
        # 不完整详情不得覆盖旧快照或被标为 ready。
        stored_inc = service.store.get(incomplete_row.id)
        assert stored_inc.details_state == "unloaded" and stored_inc.title == "旧标题-INC1"
        assert single_reads == []
    finally:
        service.close()


def test_batch_detail_account_switch_timeout_budget_and_output_truncation(monkeypatch):
    """覆盖切号释放 Future、超时、预算耗尽保留缓存命中与超字节截断续读。"""
    from erp_web.schemas.external_requests import ExternalRequestBlocked, RequestFailure
    from erp_web.schemas.online_products import OnlineSyncBatch

    app = get_context()
    config = {"yandex": {"business_id": "biz1", "campaign_id": "camp1"}}
    monkeypatch.setattr(app.config, "load_store_config", lambda: config)
    rows = {sku: _yandex_listing(sku) for sku in ("S1", "S2", "S3")}
    mode = {"behavior": "ok"}

    class BehaviorAdapter:
        platform = "yandex"
        account_id = "biz1:camp1"

        def read_many(self, remote_ids):
            if mode["behavior"] == "switch_account":
                config["yandex"]["campaign_id"] = "camp2"
            elif mode["behavior"] == "budget":
                raise ExternalRequestBlocked(
                    RequestFailure(
                        code="AI_EXTERNAL_REQUEST_BUDGET",
                        message="本轮 AI 任务对平台外部请求已达上限（100 次）",
                        scope="operation",
                        retryable=False,
                        details={
                            "bucket": "online_products",
                            "used": 100,
                            "limit": 100,
                            "remaining": 0,
                            "recovery": "new_task_budget",
                        },
                    )
                )
            listings = []
            for sku in remote_ids:
                item = rows[sku].model_copy(deep=True)
                item.content["title"] = f"新标题-{sku}"
                item.content["description"] = f"长描述-{sku}-" + ("A" * 400)
                item.details_state = "ready"
                listings.append(item)
            return OnlineSyncBatch("details", listings=listings)

    service = OnlineProductService(app, adapter_factories={"yandex": lambda _: BehaviorAdapter()}, start_worker=False)
    app._online_products = service
    try:
        for row in rows.values():
            service.store.save(row)
        execution = replace(_execution(), permissions=frozenset({"online_product.read"}), allow_write=False)
        runtime = AiToolRuntime(toolset=build_global_chat_toolset(app), execution_context=execution)
        s1, s2, s3 = rows["S1"].id, rows["S2"].id, rows["S3"].id

        # 1. 先读 S1 进入同轮缓存，再对 [S1, S2] 触发预算耗尽：保留 S1，S2 落入 unattempted_ids。
        first = call(runtime, ids=[s1], platform="yandex", fields=["content.title"])
        assert first["ok"] is True
        mode["behavior"] = "budget"
        budget_res = call(runtime, ids=[s1, s2], platform="yandex", fields=["content.title"])
        assert budget_res["ok"] is False
        assert budget_res["succeeded_count"] == 1 and budget_res["records"][0]["id"] == s1
        assert budget_res["unattempted_ids"] == [s2]
        assert budget_res["truncated"] is True
        assert budget_res["error_code"] == "AI_EXTERNAL_REQUEST_BUDGET"
        assert budget_res["error_details"]["recovery"] == "new_task_budget"
        assert budget_res["error_details"]["used"] == 100

        # 2. 超时边界（expires_at 已过）不发网络请求，直接返回 unattempted_ids。
        mode["behavior"] = "ok"
        timeout_res = service.details([s2, s3], fields=["content.title"], read_scope=("t", "a", "r", "1"), expires_at=1.0)
        assert timeout_res["ok"] is False and timeout_res["unattempted_ids"] == [s2, s3] and timeout_res["truncated"] is True

        # 3. 响应体超限时按记录截断并把剩余 ID 放入 unattempted_ids；续读同轮复用缓存不重查。
        trunc_res = service.details(
            [s1, s2, s3],
            fields=["content.description"],
            read_scope=("t", "a", "trunc", "1"),
            expires_at=9999999999.0,
            max_output_bytes=1200,
        )
        assert trunc_res["ok"] is False and trunc_res["truncated"] is True
        assert trunc_res["succeeded_count"] >= 1 and len(trunc_res["unattempted_ids"]) >= 1
        assert trunc_res["succeeded_count"] + len(trunc_res["unattempted_ids"]) == 3

        # 4. 读取期间切号抛出 ONLINE_CONFLICT，不落盘，且清理 _pending。
        mode["behavior"] = "switch_account"
        switch_runtime = AiToolRuntime(
            toolset=runtime.toolset,
            execution_context=replace(execution, task_run_id="switch-run"),
        )
        switched = switch_runtime.execute(
            AiToolCommand(
                call_id="switch",
                tool_name="online_products_read",
                tool_version="1",
                arguments={"ids": [s2], "platform": "yandex", "fields": ["content.title"]},
                round=1,
            )
        )
        assert not switched.ok and switched.error["code"] == "ONLINE_CONFLICT"
        assert service.detail_reader._pending == {}
    finally:
        service.close()
