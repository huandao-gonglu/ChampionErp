"""组合 SKU 终态 BOM 冻结、三平台 1688 合单采购、分摊保留与齐套进度回归。"""

from __future__ import annotations

from copy import deepcopy

from erp_web.runtime_units.order_source_bindings import bindings_from_publish_job
from erp_web.schemas.order_procurement import (
    ProcurementComponent,
    ProcurementSource,
    PurchaseItem,
    PurchaseRecord,
    SalesSkuBinding,
    order_line_key,
    summarize_bundle_source,
)
from erp_web.schemas.orders import OrderLine, OrderSnapshot
from erp_web.services.alibaba_api_client import ADDRESSES, CREATE, PREVIEW
from erp_web.services.order_center_query_service import _logistics
from erp_web.services.sku_procurement_service import SkuProcurementService
from tests.alibaba_test_provider import AlibabaFixtureProvider
from tests.test_alibaba_self_purchase import domain, preview_payload, setup_purchase  # noqa: F401


def _source(sku_id: str, spec_id: str, spec_name: str, offer: str = "12345") -> ProcurementSource:
    return ProcurementSource(
        supplier="优质工厂",
        source_platform="1688",
        product_url=f"https://detail.1688.com/offer/{offer}.html",
        source_sku_id=sku_id,
        source_offer_id=offer,
        source_spec_id=spec_id,
        specification=spec_name,
    )


def _mock_client_factory(spec_to_sku: dict[str, str], created_number: str = "99001122"):
    calls: list[tuple[str, dict]] = []

    class Client(AlibabaFixtureProvider):
        def call(self, api, params):
            calls.append((api, deepcopy(params)))
            if api == PREVIEW:
                group = deepcopy(preview_payload()["orderPreviewResuslt"][0])
                group["cargoList"] = [
                    {
                        "offerId": str(c["offerId"]),
                        "skuId": spec_to_sku[c["specId"]],
                        "specId": c["specId"],
                        "amount": c["quantity"],
                    }
                    for c in params["cargoParamList"]
                ]
                return {"success": True, "orderPreviewResuslt": [group]}
            if api == CREATE:
                return {"result": {"orderId": created_number}}
            if api == ADDRESSES:
                return {
                    "result": {
                        "receiveAddressItems": [
                            {
                                "id": 100,
                                "fullName": "张三",
                                "mobilePhone": "13800138000",
                                "addressCodeText": "浙江省 杭州市 余杭区",
                                "address": "仓前街道 88 号",
                                "isDefault": True,
                            }
                        ]
                    }
                }
            raise AssertionError(f"Unexpected API call: {api}")

    return (lambda _cfg: Client()), calls


def test_bindings_from_publish_job_freezes_bundle_components():
    job = {
        "job_id": "job-b1",
        "product": {
            "product_id": "prod-1",
            "source": {
                "source_platform": "1688",
                "source_url": "https://detail.1688.com/offer/555666.html",
                "skus": [
                    {"id": "101", "offer_id": "555666", "spec_id": "sp-red", "name": "红"},
                    {"id": "102", "offer_id": "555666", "spec_id": "sp-blue", "name": "蓝"},
                ],
            },
            "sku_items": [
                {
                    "id": "s-red",
                    "source_sku_id": "101",
                    "source_offer_id": "555666",
                    "source_spec_id": "sp-red",
                    "name": "红",
                    "options": {"颜色": "红"},
                    "active": True,
                    "source_snapshot": {"source_offer_id": "555666", "source_spec_id": "sp-red"},
                },
                {
                    "id": "s-blue",
                    "source_sku_id": "102",
                    "source_offer_id": "555666",
                    "source_spec_id": "sp-blue",
                    "name": "蓝",
                    "options": {"颜色": "蓝"},
                    "active": True,
                    "source_snapshot": {"source_offer_id": "555666", "source_spec_id": "sp-blue"},
                },
                {
                    "id": "s-bundle",
                    "name": "红蓝套装",
                    "active": True,
                    "bundle_components": [
                        {"sku_id": "s-red", "quantity": 1},
                        {"sku_id": "s-blue", "quantity": 2},
                    ],
                },
            ],
            "drafts": {
                "yandex": {
                    "sku_items": [{"sku_id": "s-bundle", "selected": True, "sku": "BND-RB"}],
                }
            },
        },
        "approved_publications": {"yandex": {"store_identity": "yandex:biz:abc"}},
        "platforms": {
            "yandex": {
                "draft_id": "draft-1",
                "result": {
                    "sku_results": [
                        {"sku_id": "s-bundle", "sku": "BND-RB", "offer_id": "BND-RB", "status": "published"},
                    ]
                },
            }
        },
    }
    bindings = bindings_from_publish_job(job)
    assert len(bindings) == 1
    b = bindings[0]
    assert b.seller_sku == "BND-RB"
    assert b.source.purchase_block_reason == ""
    assert "组合：" in b.source.specification
    assert len(b.bundle_components) == 2
    assert [(c.source.source_spec_id, c.quantity) for c in b.bundle_components] == [
        ("sp-red", 1),
        ("sp-blue", 2),
    ]


def test_yandex_bundle_merge_purchase_shared_child_sync_and_progress(setup_purchase):
    service, _old_client, _config, (order, single_key) = setup_purchase
    factory, calls = _mock_client_factory({"spec-one": "67890", "spec-two": "67891"}, "99001122001")
    service.client_factory = factory

    # 同单再加 1 条组合 SKU（红×1 + 蓝×2，其中红与单品共用 spec-one/67890）
    bundle_line = OrderLine(sku="BUNDLE-RB", remote_id="BUNDLE-RB", title="红蓝套装", quantity=1)
    order.items.append(bundle_line)
    bundle_key = order_line_key(bundle_line)
    with service.procurement.store.orders.connect() as conn:
        conn.execute("UPDATE orders SET snapshot=? WHERE id=?", (order.model_dump_json(), order.identity))
        conn.commit()
        orig = SalesSkuBinding.model_validate_json(
            conn.execute("SELECT binding_json FROM sales_sku_bindings LIMIT 1").fetchone()[0]
        )

    comp_red = ProcurementComponent(source=_source("67890", "spec-one", orig.source.specification), quantity=1)
    comp_blue = ProcurementComponent(source=_source("67891", "spec-two", "蓝色"), quantity=2)
    bundle_binding = SalesSkuBinding(
        platform=order.platform,
        store_identity=orig.store_identity,
        seller_sku="BUNDLE-RB",
        remote_id="BUNDLE-RB",
        product_id="p1",
        sku_id="sku-bundle",
        source=summarize_bundle_source([comp_red, comp_blue]),
        bundle_components=[comp_red, comp_blue],
        is_default=True,
    )
    service.procurement.store.add_bindings([bundle_binding])
    service.procurement.select_source({
        "order_id": order.identity,
        "line_key": bundle_key,
        "revision": 0,
        "candidate_id": bundle_binding.identity,
    })

    # batch_options 正确展开：1 条单品 + 2 条组合子件
    opts = service.batch_options(order.identity)
    assert opts["warehouse_required"] is True
    assert len(opts["lines"]) == 3
    bundle_sub_lines = [l for l in opts["lines"] if l["line_key"] == bundle_key]
    assert len(bundle_sub_lines) == 2

    # 1) 仅先验证：如果只采购了红×1（数量 1 >= 销售套数 1），绝不误判为 purchased
    partial_preview = service.batch_preview({
        "order_id": order.identity,
        "receiving_revision": opts["receiving_revision"],
        "items": [
            {
                "line_key": bundle_key,
                "component_key": comp_red.component_key,
                "candidate_id": bundle_sub_lines[0]["options"]["candidates"][0]["id"],
                "quantity": 1,
            },
        ],
    })
    assert len(partial_preview["records"]) == 1

    # 2) 改为整单合采（单品红 + 组合红×1 + 组合蓝×2）→ 同 line_key 占位不自撞、合并为 1 笔 1688 订单
    single_opt = next(l for l in opts["lines"] if l["line_key"] == single_key)
    single_qty = single_opt["options"]["remaining_quantity"]
    red_opt = next(l for l in bundle_sub_lines if l["component_key"] == comp_red.component_key)
    blue_opt = next(l for l in bundle_sub_lines if l["component_key"] == comp_blue.component_key)
    full_preview = service.batch_preview({
        "order_id": order.identity,
        "receiving_revision": opts["receiving_revision"],
        "items": [
            {"line_key": single_key, "candidate_id": single_opt["options"]["candidates"][0]["id"], "quantity": single_qty},
            {"line_key": bundle_key, "component_key": comp_red.component_key, "candidate_id": red_opt["options"]["candidates"][0]["id"], "quantity": 1},
            {"line_key": bundle_key, "component_key": comp_blue.component_key, "candidate_id": blue_opt["options"]["candidates"][0]["id"], "quantity": 2},
        ],
    })
    assert len(full_preview["records"]) == 1
    pid = full_preview["records"][0]["id"]
    created = service.create({"preview_id": pid, "pay_channel": "alipay"})
    assert created["record"]["state"] == "created"
    assert created["record"]["order_numbers"] == ["99001122001"]
    create_call = next(p for api, p in calls if api == CREATE)
    cargo_map = {c["specId"]: c["quantity"] for c in create_call["cargoParamList"]}
    assert cargo_map == {"spec-one": single_qty + 1, "spec-two": 2}

    # 3) 1688 同步回传合并后的 2 条 product（spec-one 数量为 single_qty+1，spec-two 为 2）
    #    必须完整保留 allocations，不清空归属！
    accounts = service.procurement.accounts_provider()
    rec = service.procurement.store.records(order.identity, accounts)[0]
    from erp_web.stores.purchase_progress_store import PurchaseProgressStore

    def _progress_payload(red_qty: int, blue_qty: int) -> dict:
        return {
            "state": "synced",
            "attempted_at": "2026-12-05T00:00:00Z",
            "message": "已同步",
            "error": "",
            "data": {
                "ok": True,
                "record_id": rec.id,
                "order_number": "99001122001",
                "checked_at": "2026-12-05T00:00:00Z",
                "logistics_warning": "",
                "order": {
                    "order_number": "99001122001",
                    "status": "waitsellersend",
                    "status_label": "等待卖家发货",
                },
                "products": [
                    {"item_id": "i1", "offer_id": "12345", "sku_id": "67890", "spec_id": "spec-one", "specification": "红", "name": "红", "quantity": red_qty, "image_url": ""},
                    {"item_id": "i2", "offer_id": "12345", "sku_id": "67891", "spec_id": "spec-two", "specification": "蓝", "name": "蓝", "quantity": blue_qty, "image_url": ""},
                ],
                "logistics": [],
            },
        }

    progress_store = PurchaseProgressStore(service.procurement.store)
    gen, _ = progress_store.begin(order.identity, rec.id, accounts)
    progress_store.finish(order.identity, rec.id, gen, accounts, _progress_payload(single_qty + 1, 2))
    detail = service.procurement.detail(order.identity)
    b_line = next(l for l in detail["lines"] if l["selection"]["line_key"] == bundle_key)
    s_line = next(l for l in detail["lines"] if l["selection"]["line_key"] == single_key)
    assert s_line["purchased_quantity"] == single_qty and s_line["remaining_quantity"] == 0
    assert b_line["is_bundle"] is True
    assert b_line["purchased_quantity"] == 1 and b_line["remaining_quantity"] == 0
    order_view = service.procurement.store.order(order.identity, accounts)
    comps_map = service.procurement.line_components_for_orders([order_view])
    assert service.procurement.store.progress_for_records(
        order_view, service.procurement.store.records(order.identity, accounts), line_components=comps_map.get(order_view.id)
    ) == "purchased"

    # 4) 若远端数量变成不一致（single_qty + 1 -> 1），保留 allocations 并转 pending_review，进度降为 partial
    gen2, _ = progress_store.begin(order.identity, rec.id, accounts)
    progress_store.finish(order.identity, rec.id, gen2, accounts, _progress_payload(1, 2))
    recs_after = service.procurement.store.records(order.identity, accounts)
    assert recs_after[0].progress["state"] == "pending_review"
    shared_item = next(it for it in recs_after[0].items if it.sku == "67890")
    assert shared_item.allocation_mismatch is True
    assert len(shared_item.allocations) == 2
    assert service.procurement.store.progress_for_records(
        order_view, recs_after, line_components=comps_map.get(order_view.id)
    ) == "partial"


def test_ozon_and_mercadolibre_batch_bundle_purchase(setup_purchase):
    service, _old_client, _config, _ = setup_purchase
    factory, _calls = _mock_client_factory({"sp-a": "7001", "sp-b": "7002"}, "99001122002")
    service.client_factory = factory
    service.procurement.accounts_provider = lambda: {"ozon": "oz-1", "mercadolibre": "ml-1"}
    service.procurement.identity_provider = lambda p, a="": f"{p}:acc:{a}"
    service.procurement.identities_provider = lambda p, a="": (f"{p}:acc:{a}",)

    for platform, acc_id, use_saved_addr in (("ozon", "oz-1", True), ("mercadolibre", "ml-1", False)):
        line = OrderLine(sku="KIT-AB", remote_id="R1", title="AB套装", quantity=2)
        snap = OrderSnapshot(
            platform=platform,
            account_id=acc_id,
            fulfillment="FBS",
            order_id=f"ORD-{platform}-1",
            status="awaiting_packaging",
            state="pending_shipment",
            items=[line],
        )
        with service.procurement.store.orders.connect() as conn:
            conn.execute(
                "INSERT INTO orders (id, platform, account_id, state, snapshot, remote_time, checked_at) VALUES (?,?,?,?,?,?,?)",
                (snap.identity, platform, acc_id, "pending_shipment", snap.model_dump_json(), 1.0, "2026-12-01T00:00:00Z"),
            )
            conn.commit()
        lkey = order_line_key(line)
        c_a = ProcurementComponent(source=_source("7001", "sp-a", "A款"), quantity=1)
        c_b = ProcurementComponent(source=_source("7002", "sp-b", "B款"), quantity=1)
        binding = SalesSkuBinding(
            platform=platform,
            store_identity=f"{platform}:acc:{acc_id}",
            seller_sku="KIT-AB",
            source=summarize_bundle_source([c_a, c_b]),
            bundle_components=[c_a, c_b],
            is_default=True,
        )
        service.procurement.store.add_bindings([binding])
        service.procurement.select_source({
            "order_id": snap.identity,
            "line_key": lkey,
            "revision": 0,
            "candidate_id": binding.identity,
        })

        opts = service.batch_options(snap.identity)
        assert opts["warehouse_required"] is False
        assert len(opts["lines"]) == 2
        assert all(l["options"]["remaining_quantity"] == 2 for l in opts["lines"])

        if use_saved_addr:
            addrs = service.addresses(snap.identity)
            addr_payload = {"address_id": addrs["items"][0]["id"]}
        else:
            parsed = service.parse_address({"order_id": snap.identity, "text": "李四 13900139000 广东省深圳市南山区科技园1号"})
            addr_payload = {"address": parsed["address"], "address_confirmed": True}

        preview_res = service.batch_preview({
            "order_id": snap.identity,
            **addr_payload,
            "items": [
                {
                    "line_key": l["line_key"],
                    "component_key": l["component_key"],
                    "candidate_id": l["options"]["candidates"][0]["id"],
                    "quantity": 2,
                }
                for l in opts["lines"]
            ],
        })
        assert len(preview_res["records"]) == 1
        created = service.create({"preview_id": preview_res["records"][0]["id"], "pay_channel": "alipay"})
        assert created["record"]["state"] == "created"


def test_bind_bundle_source_for_legacy_sku_and_master_projection(setup_purchase):
    service, _old_client, config, (order, key) = setup_purchase
    sku_service = SkuProcurementService(
        service.procurement,
        config_provider=lambda: config,
        read_identities_provider=lambda p, a="": service.procurement.identities_for(p, a),
        write_identity_provider=lambda p, a="": service.procurement.identities_for(p, a)[0],
        owner_scope_provider=lambda: "test-owner",
    )
    # 注入一条解析缓存模拟 resolve_1688 返回
    import time
    from erp_web.services import sku_procurement_service as mod

    scope_key = sku_service._scope_key()
    mod._RESOLVE_CACHE[(scope_key, "res-test-1")] = {
        "expires_at": time.time() + 600,
        "offer_id": "88888",
        "product_url": "https://detail.1688.com/offer/88888.html",
        "supplier": "老店工厂",
        "image_url": "https://img.test/m.jpg",
        "skus": {
            "8001": {"source_sku_id": "8001", "source_offer_id": "88888", "source_spec_id": "sp-1", "specification": "白色", "image_url": "", "can_auto_purchase": True, "block_reason": ""},
            "8002": {"source_sku_id": "8002", "source_offer_id": "88888", "source_spec_id": "sp-2", "specification": "黑色", "image_url": "", "can_auto_purchase": True, "block_reason": ""},
        },
    }
    res = sku_service.bind_bundle_source({
        "platform": order.platform,
        "account_id": order.account_id,
        "seller_sku": order.items[0].sku,
        "resolve_id": "res-test-1",
        "items": [
            {"source_sku_id": "8001", "quantity": 1},
            {"source_sku_id": "8002", "quantity": 2},
        ],
        "set_default": True,
        "shared_across_platforms": True,
        "order_id": order.identity,
        "line_key": key,
    })
    assert res["ok"] is True
    assert len(res["binding"]["bundle_components"]) == 2
    assert res["binding"]["scope"] == "master"
    assert res["order_detail"]["lines"][0]["is_bundle"] is True
    assert len(res["order_detail"]["lines"][0]["components"]) == 2


def test_partial_bundle_procurement_and_signed_logistics_guards():
    c1 = ProcurementComponent(source=_source("1", "s1", "A"), quantity=1)
    c2 = ProcurementComponent(source=_source("2", "s2", "B"), quantity=2)
    line = OrderLine(sku="KIT", title="套装", quantity=1)
    snap = OrderSnapshot(platform="yandex", account_id="1", fulfillment="FBS", order_id="O1", status="PROCESSING", state="pending_shipment", items=[line])
    lkey = order_line_key(line)
    from erp_web.stores.order_procurement_store import OrderProcurementStore, line_signature

    rec_only_a = PurchaseRecord(
        id="r1", request_id="req1", source_platform="1688", purchase_order_number="P1",
        created_at="2026-12-01T00:00:00Z",
        items=[PurchaseItem(id="i1", line_key=lkey, component_key=c1.component_key, line_signature=line_signature(line), quantity=1)],
    )
    assert OrderProcurementStore.progress_for_records(snap, [rec_only_a], line_components={lkey: [c1, c2]}) == "partial"

    rec_b_unshipped = PurchaseRecord(
        id="r2", request_id="req2", source_platform="1688", purchase_order_number="P2",
        created_at="2026-12-01T00:00:00Z",
        items=[PurchaseItem(id="i2", line_key=lkey, component_key=c2.component_key, line_signature=line_signature(line), quantity=2)],
    )
    tracking_only_p1 = {
        "packages": [
            {"tracking_number": "YT001", "order_numbers": ["P1"], "status": "SIGN"},
        ]
    }
    # P1 已签收但 P2 未出运单 → 不得判为 signed
    _, _, _, _, states = _logistics([rec_only_a, rec_b_unshipped], {}, tracking_only_p1, procurement_status="purchased")
    assert "signed" not in states
    # P1 已签收但 procurement_status=partial → 不得判为 signed
    _, _, _, _, states_partial = _logistics([rec_only_a], {}, tracking_only_p1, procurement_status="partial")
    assert "signed" not in states_partial
    # 全部采齐且全部采购单均出运单并 SIGN → 判为 signed
    tracking_all = {
        "packages": [
            {"tracking_number": "YT001", "order_numbers": ["P1"], "status": "SIGN"},
            {"tracking_number": "YT002", "order_numbers": ["P2"], "status": "SIGN"},
        ]
    }
    _, _, _, _, states_ok = _logistics([rec_only_a, rec_b_unshipped], {}, tracking_all, procurement_status="purchased")
    assert "signed" in states_ok
