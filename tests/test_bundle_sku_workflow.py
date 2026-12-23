"""同商品组合 SKU 打包出售：模型校验、派生、级联失效与草稿原子保存回归。"""

from __future__ import annotations

import pytest

from erp_web.product_model.bundle_model import (
    build_bundle_basis,
    bundle_signature,
    is_bundle_sku,
)
from erp_web.product_model.sku_model import merge_collected_skus, normalize_product_skus
from tests.runtime_test_utils import temp_app_context


def _seed_product(app, *, with_second_draft: bool = False):
    product = {
        "product_id": "bundle-prod-1",
        "name": "测试套装商品",
        "source": {
            "title": "测试套装商品",
            "source_platform": "1688",
            "source_url": "https://detail.1688.com/offer/123456789.html",
            "currency": "CNY",
            "skus": [
                {"id": "1001", "offer_id": "123456789", "spec_id": "spec-red", "name": "红色", "price": "12.5", "stock": "10", "package_dimensions": {"length_cm": "10", "width_cm": "8", "height_cm": "2", "weight_kg": "0.2"}},
                {"id": "1002", "offer_id": "123456789", "spec_id": "spec-blue", "name": "蓝色", "price": "15", "stock": "7", "package_dimensions": {"length_cm": "12", "width_cm": "8", "height_cm": "3", "weight_kg": "0.35"}},
            ],
        },
        "sku_items": [
            {
                "id": "sku-red",
                "source_sku_id": "1001",
                "source_offer_id": "123456789",
                "source_spec_id": "spec-red",
                "name": "红色",
                "options": {"颜色": "红色"},
                "cost_cny": "12.5",
                "supplier_stock": "10",
                "barcode": "UPC-RED",
                "package_dimensions": {"length_cm": "10", "width_cm": "8", "height_cm": "2", "weight_kg": "0.2"},
                "battery": True,
                "liquid": False,
                "active": True,
            },
            {
                "id": "sku-blue",
                "source_sku_id": "1002",
                "source_offer_id": "123456789",
                "source_spec_id": "spec-blue",
                "name": "蓝色",
                "options": {"颜色": "蓝色"},
                "cost_cny": "15",
                "supplier_stock": "7",
                "barcode": "UPC-BLUE",
                "package_dimensions": {"length_cm": "12", "width_cm": "8", "height_cm": "3", "weight_kg": "0.35"},
                "battery": False,
                "liquid": True,
                "active": True,
            },
        ],
        "drafts": {
            "yandex": {
                "draft_id": "draft-yandex-1",
                "title": "原标题保留检查",
                "description": "原描述保留检查",
                "grouping": {"mode": "separate", "name": "组"},
                "sku_items": [
                    {"sku_id": "sku-red", "selected": True, "sku": "SELL-RED", "stock": "10"},
                    {"sku_id": "sku-blue", "selected": True, "sku": "SELL-BLUE", "stock": "7"},
                ],
                "target_sites": [{"platform": "yandex", "site": "global"}],
            },
        },
    }
    if with_second_draft:
        product["drafts"]["ozon"] = {
            "draft_id": "draft-ozon-1",
            "title": "Ozon 草稿",
            "grouping": {"mode": "separate", "name": "组"},
            "sku_items": [
                {"sku_id": "sku-red", "selected": True, "sku": "OZ-RED", "stock": "10"},
            ],
            "target_sites": [{"platform": "ozon", "site": "global"}],
        }
    saved = app.products.save_product(product)
    draft = app.db.load_draft_model("draft-yandex-1")
    return saved, draft


def test_normalize_bundle_sku_validation_and_derivation():
    rows = normalize_product_skus([
        {"id": "a", "name": "A", "cost_cny": "10.50", "supplier_stock": "9", "package_dimensions": {"weight_kg": "0.25"}, "battery": True, "active": True},
        {"id": "b", "name": "B", "cost_cny": "5", "supplier_stock": "4", "package_dimensions": {"weight_kg": "0.15"}, "liquid": True, "active": True},
        {
            "id": "bundle-ab",
            "name": "A×2 + B×1",
            "source_sku_id": "should-clear",
            "cost_cny": "999",
            "package_dimensions": {"length_cm": "20", "width_cm": "15", "height_cm": "8", "weight_kg": "9"},
            "bundle_components": [{"sku_id": "a", "quantity": 2}, {"sku_id": "b", "quantity": 1}],
        },
    ])
    bundle = rows[2]
    assert is_bundle_sku(bundle)
    assert not is_bundle_sku(rows[0])
    assert "bundle_components" not in rows[0]
    assert "weight_override" not in rows[0]
    assert bundle["source_sku_id"] == ""
    assert bundle["cost_cny"] == "26"
    assert bundle["package_dimensions"]["weight_kg"] == "0.65"
    assert bundle["supplier_stock"] == "4"  # min(9//2, 4//1) = 4
    assert bundle["battery"] is True
    assert bundle["liquid"] is True
    assert bundle_signature(bundle) == bundle_signature({
        "bundle_components": [{"sku_id": "b", "quantity": 1}, {"sku_id": "a", "quantity": 2}]
    })


def test_normalize_bundle_rejects_invalid_shapes():
    base = [
        {"id": "a", "name": "A", "cost_cny": "10", "package_dimensions": {"weight_kg": "0.2"}},
        {"id": "b", "name": "B", "cost_cny": "20", "package_dimensions": {"weight_kg": "0.3"}},
    ]
    # 总件数 < 2
    with pytest.raises(ValueError, match="至少为 2 件"):
        normalize_product_skus([*base, {"id": "x", "bundle_components": [{"sku_id": "a", "quantity": 1}]}])
    # 重复子 SKU
    with pytest.raises(ValueError, match="重复"):
        normalize_product_skus([*base, {"id": "x", "bundle_components": [{"sku_id": "a", "quantity": 1}, {"sku_id": "a", "quantity": 1}]}])
    # 自引用
    with pytest.raises(ValueError, match="自身"):
        normalize_product_skus([*base, {"id": "x", "bundle_components": [{"sku_id": "x", "quantity": 2}]}])
    # 嵌套组合
    with pytest.raises(ValueError, match="嵌套"):
        normalize_product_skus([
            *base,
            {"id": "x", "bundle_components": [{"sku_id": "a", "quantity": 2}]},
            {"id": "y", "bundle_components": [{"sku_id": "x", "quantity": 1}, {"sku_id": "b", "quantity": 1}]},
        ])
    # 布尔数量
    with pytest.raises(ValueError, match="整数"):
        normalize_product_skus([*base, {"id": "x", "bundle_components": [{"sku_id": "a", "quantity": True}, {"sku_id": "b", "quantity": 1}]}])


def test_save_draft_bundle_sku_atomic_and_preserves_other_draft_fields(tmp_path):
    with temp_app_context(tmp_path) as app:
        product, draft = _seed_product(app, with_second_draft=True)
        result, err, status = app.products.save_draft_bundle_sku({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": product["updated_at"],
            "expected_draft_updated_at": draft["updated_at"],
            "name": "红+蓝 2件套",
            "options": {"套装": "红+蓝"},
            "bundle_components": [
                {"sku_id": "sku-red", "quantity": 1},
                {"sku_id": "sku-blue", "quantity": 1},
            ],
            "package_dimensions": {"length_cm": 15, "width_cm": 10, "height_cm": 5},
        })
        assert status == 200 and err is None
        assert result["created"] is True
        assert result["cost_cny"] == "27.5"
        assert result["weight_kg"] == "0.55"
        assert result["total_units"] == 2
        assert result["selected"] is True
        bundle_id = result["sku_id"]

        reloaded_draft = app.db.load_draft_model(draft["draft_id"])
        assert reloaded_draft["title"] == "原标题保留检查"
        assert reloaded_draft["description"] == "原描述保留检查"
        assert any(row["sku_id"] == bundle_id and row["selected"] is True for row in reloaded_draft["sku_items"])

        # draft_product_context 含 updated_at
        ctx = app.products.draft_product_context(app.db.load_product_model(product["product_id"]))
        assert ctx["updated_at"] == result["product_updated_at"]
        assert ctx["published_sku_ids"] == []

        # 另一草稿通过 update_draft_sku_selection 可直接自动补入并勾选新组合 SKU
        sel_res, sel_err, sel_status = app.products.update_draft_sku_selection("draft-ozon-1", ["sku-red", bundle_id])
        assert sel_status == 200 and sel_err is None and sel_res["changed"] is True

        # 修改组合构成（未传新三边）自动清空旧长宽高
        upd_res, upd_err, upd_status = app.products.save_draft_bundle_sku({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": result["product_updated_at"],
            "expected_draft_updated_at": result["draft_updated_at"],
            "sku_id": bundle_id,
            "name": "红×2 + 蓝×1",
            "bundle_components": [
                {"sku_id": "sku-red", "quantity": 2},
                {"sku_id": "sku-blue", "quantity": 1},
            ],
            "weight_override": True,
            "weight_kg": 0.9,
        })
        assert upd_status == 200 and upd_err is None
        assert upd_res["dimensions_cleared"] is True
        assert upd_res["cost_cny"] == "40"
        assert upd_res["weight_kg"] == "0.9"
        prod_after = app.db.load_product_model(product["product_id"])
        bundle_fact = next(r for r in prod_after["sku_items"] if r["id"] == bundle_id)
        assert bundle_fact["package_dimensions"]["length_cm"] == ""
        assert bundle_fact["weight_override"] is True

        # 禁止通过 update_product_sku_facts 直接手改组合 SKU 成本
        with pytest.raises(ValueError, match="自动求和派生"):
            app.products.update_product_sku_facts({
                "product_id": product["product_id"],
                "expected_updated_at": prod_after["updated_at"],
                "changes": [{"sku_id": bundle_id, "cost_cny": 100.0}],
            })

        # 子 SKU 涨价自动重算组合成本并级联失效组合核价
        draft_now = app.db.load_draft_model(draft["draft_id"])
        for row in draft_now["sku_items"]:
            if row["sku_id"] == bundle_id:
                row["pricing"] = {"applied": True, "targets": {"yandex:global": {"ok": True}}}
        app.db.upsert_draft_model(product["product_id"], "yandex", draft_now)

        app.products.update_product_sku_facts({
            "product_id": product["product_id"],
            "expected_updated_at": prod_after["updated_at"],
            "changes": [{"sku_id": "sku-red", "cost_cny": 20.0}],
        })
        prod_repriced = app.db.load_product_model(product["product_id"])
        bundle_repriced = next(r for r in prod_repriced["sku_items"] if r["id"] == bundle_id)
        assert bundle_repriced["cost_cny"] == "55"  # 20*2 + 15
        assert bundle_repriced["package_dimensions"]["weight_kg"] == "0.9"  # 保留人工微调重量
        draft_invalidated = app.db.load_draft_model(draft["draft_id"])
        bundle_row = next(r for r in draft_invalidated["sku_items"] if r["sku_id"] == bundle_id)
        assert bundle_row["pricing"]["applied"] is False

        # 已发布的组合 SKU 锁定 bundle_components 不可改
        import json
        bundle_row["publications"] = {"yandex:global": {"status": "published", "offer_id": bundle_row["sku"]}}
        with app.db._connect() as conn:
            conn.execute(
                "UPDATE platform_drafts SET draft_json = ? WHERE draft_id = ?",
                (json.dumps(draft_invalidated, ensure_ascii=False), draft["draft_id"]),
            )
            conn.commit()
        locked_draft = app.db.load_draft_model(draft["draft_id"])
        assert bundle_id in app.db.published_sku_ids_for_product(product["product_id"])
        _, lock_err, lock_status = app.products.save_draft_bundle_sku({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": prod_repriced["updated_at"],
            "expected_draft_updated_at": locked_draft["updated_at"],
            "sku_id": bundle_id,
            "name": "试图改构成",
            "bundle_components": [{"sku_id": "sku-red", "quantity": 3}],
        })
        assert lock_status == 409
        assert lock_err["error_code"] == "BUNDLE_SKU_PUBLISHED_LOCKED"

        # 仍允许改名称而不改构成
        rename_res, rename_err, rename_status = app.products.save_draft_bundle_sku({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": prod_repriced["updated_at"],
            "expected_draft_updated_at": locked_draft["updated_at"],
            "sku_id": bundle_id,
            "name": "仅改名称",
            "bundle_components": [
                {"sku_id": "sku-blue", "quantity": 1},
                {"sku_id": "sku-red", "quantity": 2},
            ],
        })
        assert rename_status == 200 and rename_err is None
        assert rename_res["dimensions_cleared"] is False

        # build_bundle_basis 紧凑与完整输出
        basis = build_bundle_basis(prod_repriced, bundle_repriced, compact=True)
        assert basis["total_units"] == 3
        assert basis["derived_cost_cny"] == "55"
        assert basis["derived_weight_kg"] == "0.75"
        assert basis["weight_override"] is True


def test_merge_collected_skus_keeps_and_recomputes_bundle():
    source = {
        "source_url": "https://detail.1688.com/offer/999.html",
        "currency": "CNY",
        "skus": [
            {"id": "1", "name": "黑", "price": "10", "stock": "8", "package_dimensions": {"weight_kg": "0.5"}},
        ],
    }
    first = merge_collected_skus([], source)
    child_id = first[0]["id"]
    with_bundle = normalize_product_skus([
        *first,
        {"id": "b2", "name": "黑×2", "bundle_components": [{"sku_id": child_id, "quantity": 2}]},
    ])
    assert with_bundle[1]["cost_cny"] == "20"

    source_updated = {
        "source_url": "https://detail.1688.com/offer/999.html",
        "currency": "CNY",
        "skus": [
            {"id": "1", "name": "黑", "price": "14", "stock": "5", "package_dimensions": {"weight_kg": "0.6"}},
        ],
    }
    merged = merge_collected_skus(with_bundle, source_updated)
    bundle = next(r for r in merged if r["id"] == "b2")
    assert bundle["active"] is True
    assert bundle["cost_cny"] == "28"
    assert bundle["supplier_stock"] == "2"
    assert bundle["package_dimensions"]["weight_kg"] == "1.2"


def _make_bundle_quote(
    product: dict,
    bundle_fact: dict,
    *,
    platform: str,
    site: str,
    category_id: str,
    currency: str,
    currency_fingerprint: str,
    amount: str,
    extra_basis: dict | None = None,
    sites_to_sell: list[dict] | None = None,
) -> dict:
    from decimal import Decimal
    from erp_web.services.pricing_service import pricing_calculation_fingerprint

    dims = bundle_fact["package_dimensions"]
    fee_amount = str(Decimal(str(amount)) * Decimal("0.1"))
    basis = {
        "listing_currency": currency,
        "currency_fingerprint": currency_fingerprint,
        "cost_cny": bundle_fact["cost_cny"],
        "length_cm": dims["length_cm"],
        "width_cm": dims["width_cm"],
        "height_cm": dims["height_cm"],
        "weight_kg": dims["weight_kg"],
        "battery": bool(bundle_fact.get("battery")),
        "liquid": bool(bundle_fact.get("liquid")),
        "domestic_freight_cny": 0,
        "packaging_cost_cny": 0,
        "other_cost_cny": 0,
        "return_rate_percent": 0,
        "return_handling_cost_cny": 0,
        "return_disposition": "discard",
        "commission_percent": "10",
        "commission_evidence": {
            "source": "platform_api",
            "purpose": "prelisting",
            "endpoint": f"/mock/{platform}/prelisting",
            "category_id": category_id,
            "price": {"amount": amount, "currency": currency},
            "amount": fee_amount,
            "currency": currency,
            "quoted_at": "2026-12-06T00:00:00Z",
        },
        "bundle_basis": build_bundle_basis(product, bundle_fact, compact=True),
        **(extra_basis or {}),
    }
    if sites_to_sell is not None:
        basis["sites_to_sell"] = sites_to_sell
    fp = pricing_calculation_fingerprint(basis)
    quote: dict = {
        "ok": True,
        "listing_currency": currency,
        "currency_fingerprint": currency_fingerprint,
        "applied_price": {"amount": amount, "currency": currency},
        "calculation_basis": basis,
        "calculation_fingerprint": fp,
    }
    if sites_to_sell is not None:
        quote["sites_to_sell"] = sites_to_sell
        quote["destination_results"] = [
            {
                "site_id": item["site_id"],
                "logistic_type": item["logistic_type"],
                "pricing_model": item.get("pricing_model", "net_proceeds"),
                "net_proceeds": (
                    dict(item["net_proceeds"])
                    if isinstance(item["net_proceeds"], dict)
                    else {"amount": str(item["net_proceeds"]), "currency": currency}
                ),
                "calculation_fingerprint": fp,
            }
            for item in sites_to_sell
        ]
    return {
        "applied": True,
        "targets": {f"{platform}:{site}".lower(): quote},
    }


def test_bundle_only_publish_yandex_manual_and_ai_flows(tmp_path, monkeypatch):
    """仅勾选组合 SKU（未勾选单品子 SKU 且子 SKU 缺少三边尺寸与核价）时，手动与 AI 预检、payload 构造与入队均正常通过。"""
    from copy import deepcopy
    from datetime import datetime, timezone

    from erp_web.services.listing_currency_service import (
        store_identity_for_platform,
        store_listing_currency_from_auth,
    )
    from erp_web.runtime_units import (
        publish_capabilities,
        publish_context as publish_context_mod,
        publish_workflows,
    )
    from erp_web.runtime_units.order_source_bindings import bindings_from_publish_job
    from erp_web.runtime_units.publish_adapter import YandexPublishingAdapter
    from erp_web.runtime_units.sku_publish_adapter import SkuGroupPublishingAdapter
    from erp_web.schemas.category_definition import CategoryAttributeDefinition, CategoryDefinition
    from erp_web.schemas.publish_capabilities import (
        ProductPublishCapabilityRequest,
        ProductPublishRequest,
        ProductPublishValidateBatchRequest,
        ProductPublishValidateRequest,
        PublishRequestConfirmation,
    )
    from tests.yandex_logistics_support import PLAN, install_logistics

    class _CaptureBus:
        def __init__(self):
            self.calls: list[dict] = []

        def close(self):
            return None

        def recover_publish_job(self, **_facts):
            return None

        def enqueue(self, product, platforms, **facts):
            job_id = f"job-{len(self.calls) + 1}"
            self.calls.append({"job_id": job_id, "product": deepcopy(product), "platforms": list(platforms), **deepcopy(facts)})
            return {"job_id": job_id, "status": "queued"}

    definition = CategoryDefinition(
        platform="yandex",
        category_id="75790086",
        required=(
            CategoryAttributeDefinition(id="14871214", name="Название цвета", required=True, variation_role="variant"),
        ),
        optional=(
            CategoryAttributeDefinition(id="14805583", name="Единиц в упаковке", variation_role="variant", value_type="decimal", default_unit="шт"),
            CategoryAttributeDefinition(id="200", name="Объединить на одной карточке"),
        ),
    )

    with temp_app_context(tmp_path) as app:
        install_logistics(monkeypatch)
        yandex_store = {
            "api_token": "tok-yandex",
            "campaign_id": "111",
            "business_id": "222",
            "placement_type": "FBS",
            "stock_update_mode": "business",
            "auth_status": "测试成功",
            "listing_currency": "CNY",
            "currency_mode": "locked",
            "currency_status": "ready",
            "currency_source": "manual",
            "verified_store_identity": "yandex:222:111",
        }
        store_cfg = app.config.load_store_config()
        store_cfg["yandex"] = yandex_store
        app.config.save_store_config(store_cfg)
        currency_state = store_listing_currency_from_auth(
            "yandex", store_identity_for_platform("yandex", yandex_store), yandex_store
        )
        currency_fp = currency_state["currency_fingerprint"]

        raw_skus = normalize_product_skus([
            {
                "id": "single-black",
                "source_sku_id": "1001",
                "source_offer_id": "1099521226779",
                "source_spec_id": "spec-black",
                "name": "黑色单支",
                "options": {"颜色": "黑色"},
                "cost_cny": "7.50",
                "supplier_stock": "45",
                "image_asset_id": "img-child-missing",
                "package_dimensions": {"length_cm": "0.0", "width_cm": "0.0", "height_cm": "0.0", "weight_kg": "0.007"},
                "active": True,
                "source_snapshot": {"source_offer_id": "1099521226779", "source_spec_id": "spec-black"},
            },
            {
                "id": "single-white",
                "source_sku_id": "1002",
                "source_offer_id": "1099521226779",
                "source_spec_id": "spec-white",
                "name": "白色单支",
                "options": {"颜色": "白色"},
                "cost_cny": "7.50",
                "supplier_stock": "30",
                "image_asset_id": "img-child-missing",
                "package_dimensions": {"length_cm": "0.0", "width_cm": "0.0", "height_cm": "0.0", "weight_kg": "0.007"},
                "active": True,
                "source_snapshot": {"source_offer_id": "1099521226779", "source_spec_id": "spec-white"},
            },
            {
                "id": "bundle-mix-2",
                "name": "黑白 2 支装",
                "package_dimensions": {"length_cm": "10", "width_cm": "6", "height_cm": "2.5", "weight_kg": ""},
                "bundle_components": [
                    {"sku_id": "single-black", "quantity": 1},
                    {"sku_id": "single-white", "quantity": 1},
                ],
                "active": True,
            },
            {
                "id": "bundle-mix-4",
                "name": "黑白 4 支装",
                "package_dimensions": {"length_cm": "12", "width_cm": "7", "height_cm": "3.5", "weight_kg": "0.05"},
                "weight_override": True,
                "bundle_components": [
                    {"sku_id": "single-black", "quantity": 2},
                    {"sku_id": "single-white", "quantity": 2},
                ],
                "active": True,
            },
        ])
        tmp_product = {"sku_items": raw_skus}
        b2 = next(s for s in raw_skus if s["id"] == "bundle-mix-2")
        b4 = next(s for s in raw_skus if s["id"] == "bundle-mix-4")
        extra_basis = {
            "shipping_evidence": {"fulfillment_plan": deepcopy(PLAN)},
            "shipping_selection": {},
        }
        product = {
            "product_id": "prod-bundle-only-ydx",
            "name": "电动牙刷头",
            "brand": "OralCompat",
            "model": "iO-Series",
            "source": {
                "title": "电动牙刷头",
                "source_platform": "1688",
                "source_url": "https://detail.1688.com/offer/1099521226779.html",
                "currency": "CNY",
                "skus": [
                    {"id": "1001", "offer_id": "1099521226779", "spec_id": "spec-black", "name": "黑色单支"},
                    {"id": "1002", "offer_id": "1099521226779", "spec_id": "spec-white", "name": "白色单支"},
                ],
                "image_pool": [
                    {"id": "img-common", "url": "https://cdn.example.com/common.jpg", "origin": "source", "selected": True, "is_main": True},
                    {"id": "img-b2", "url": "https://cdn.example.com/b2.jpg", "origin": "ai_generated", "selected": False},
                    {"id": "img-b4", "url": "https://cdn.example.com/b4.jpg", "origin": "ai_generated", "selected": False},
                ],
            },
            "sku_items": raw_skus,
            "drafts": {
                "yandex": {
                    "draft_id": "draft-bundle-only-ydx",
                    "platform": "yandex",
                    "site": "global",
                    "language": "ru-RU",
                    "title": "Насадки Oral-B iO, комплекты",
                    "description": "Комплекты сменных насадок.",
                    "category_id": "75790086",
                    "grouping": {"mode": "combined", "name": "Насадки Oral-B iO"},
                    "images": [{"asset_id": "img-common", "role": "main", "order": 0}],
                    "target_sites": [{"platform": "yandex", "site": "global", "language": "ru-RU", "category_id": "75790086"}],
                    "sku_items": [
                        {"sku_id": "single-black", "selected": True, "sku": "YDX-BLK", "stock": "45"},
                        {"sku_id": "single-white", "selected": True, "sku": "YDX-WHT", "stock": "30"},
                        {
                            "sku_id": "bundle-mix-2",
                            "selected": True,
                            "sku": "YDX-B2",
                            "title": "Насадки Oral-B iO, набор 2 шт.",
                            "stock": "30",
                            "overrides": {"image_asset_id": "img-b2"},
                            "attributes_by_target": {"yandex:global": {"14871214": "набор 2 шт", "14805583": {"value": "2", "unit": "шт"}}},
                            "pricing": _make_bundle_quote(
                                tmp_product, b2, platform="yandex", site="global", category_id="75790086",
                                currency="CNY", currency_fingerprint=currency_fp, amount="88.5", extra_basis=extra_basis,
                            ),
                        },
                        {
                            "sku_id": "bundle-mix-4",
                            "selected": True,
                            "sku": "YDX-B4",
                            "title": "Насадки Oral-B iO, набор 4 шт.",
                            "stock": "15",
                            "overrides": {"image_asset_id": "img-b4"},
                            "attributes_by_target": {"yandex:global": {"14871214": "набор 4 шт", "14805583": {"value": "4", "unit": "шт"}}},
                            "pricing": _make_bundle_quote(
                                tmp_product, b4, platform="yandex", site="global", category_id="75790086",
                                currency="CNY", currency_fingerprint=currency_fp, amount="149.0", extra_basis=extra_basis,
                            ),
                        },
                    ],
                },
            },
        }
        app.products.save_product(product)

        # AI 勾选工具仅选中 2 个组合 SKU，取消全部单品 SKU。
        sel_res, sel_err, sel_status = app.products.update_draft_sku_selection(
            "draft-bundle-only-ydx", ["bundle-mix-2", "bundle-mix-4"]
        )
        assert sel_status == 200 and sel_err is None and sel_res["changed"] is True

        class _FakeCatalog:
            def attribute_definitions(self, _platform, _category_id, *, site="", timeout_seconds=None):
                del site, timeout_seconds
                return definition

            def cached_category_ancestor_ids(self, _platform, _category_id, *, site=""):
                del site
                return ["75790086"]

        from erp_web.runtime_units import category_catalog as category_catalog_mod
        monkeypatch.setattr(category_catalog_mod, "get_category_catalog", lambda: _FakeCatalog())

        bus = _CaptureBus()
        monkeypatch.setattr(app, "_publishing_bus", bus, raising=False)
        monkeypatch.setattr(publish_workflows, "get_publishing_bus", lambda: bus)

        # 1) AI 单条与批量只读预检
        val_req = ProductPublishValidateRequest(draft_id="draft-bundle-only-ydx", platform="yandex", site="global")
        ai_val = publish_capabilities.validate_product_publish(val_req, context=app)
        assert ai_val.passed is True, ai_val.errors
        assert ai_val.validation_digest
        assert [item.sku_id for item in ai_val.summary.sku_items] == ["bundle-mix-2", "bundle-mix-4"]
        assert [(item.title, item.title_source) for item in ai_val.summary.sku_items] == [
            ("Насадки Oral-B iO, набор 2 шт.", "sku_title"),
            ("Насадки Oral-B iO, набор 4 шт.", "sku_title"),
        ]

        batch_val = publish_capabilities.validate_products_publish_batch(
            ProductPublishValidateBatchRequest(draft_ids=["draft-bundle-only-ydx"], platform="yandex", site="global"),
            context=app,
        )
        assert batch_val.passed_count == 1 and batch_val.items[0].sku_count == 2

        # 2) AI 审批快照与提交入队
        cap_scope = publish_capabilities.PublishCapabilityScope(context=app, publishing_bus=bus)
        snapshot = publish_capabilities._publish_request_approval_snapshot(
            ProductPublishCapabilityRequest(draft_id="draft-bundle-only-ydx", platform="yandex", site="global"),
            cap_scope,
        )
        assert snapshot.canonical_payload["validation_digest"] == ai_val.validation_digest
        assert len(snapshot.canonical_payload["sku_items"]) == 2

        ai_pub = publish_capabilities.request_product_publish(
            ProductPublishRequest(
                draft_id="draft-bundle-only-ydx",
                platform="yandex",
                site="global",
                idempotency_key="ai:bundle-only-1",
                confirmation=PublishRequestConfirmation(
                    conversation_id="conv-1",
                    tool_call_id="call-1",
                    validation_digest=ai_val.validation_digest,
                    confirmed_at=datetime.now(timezone.utc),
                ),
            ),
            publishing_bus=bus,
            context=app,
        )
        assert ai_pub.status == "queued"

        # 3) 手动页面预检与手动入队
        manual_res, manual_status = publish_workflows.precheck_publish_payload(
            {"draft_id": "draft-bundle-only-ydx", "platform": "yandex", "site": "global"}
        )
        assert manual_status == 200
        assert manual_res["platforms"]["yandex"]["ok"] is True, manual_res["platforms"]["yandex"]["errors"]
        assert manual_res["status"] == "ready"
        assert manual_res["validation_digest"] == ai_val.validation_digest
        assert [item["sku_id"] for item in manual_res["payload"]["items"]] == ["bundle-mix-2", "bundle-mix-4"]

        b2_offer = manual_res["payload"]["items"][0]["payload"]["catalog"]["offer"]
        b4_offer = manual_res["payload"]["items"][1]["payload"]["catalog"]["offer"]
        assert b2_offer["pictures"][0] == "https://cdn.example.com/b2.jpg"
        assert b2_offer["weightDimensions"]["weight"] == pytest.approx(0.014)
        assert b4_offer["pictures"][0] == "https://cdn.example.com/b4.jpg"
        assert b4_offer["weightDimensions"]["weight"] == pytest.approx(0.05)  # 保留 weight_override

        enq_res, enq_status = publish_workflows.enqueue_publish_job({
            "draft_id": "draft-bundle-only-ydx",
            "platform": "yandex",
            "site": "global",
            "confirm": True,
            "validation_digest": manual_res["validation_digest"],
        })
        assert enq_status == 200 and enq_res["ok"] is True

        # 4) 冻结任务快照仍保留未勾选子 SKU，发布后可正确冻结 1688 组合子件采购身份
        enqueued = bus.calls[-1]
        job_state = {
            "job_id": enqueued["job_id"],
            "product": enqueued["product"],
            "approved_publications": enqueued["approved_publications"],
            "platforms": {
                "yandex": {
                    "draft_id": "draft-bundle-only-ydx",
                    "result": {
                        "sku_results": [
                            {"sku_id": "bundle-mix-2", "sku": "YDX-B2", "offer_id": "YDX-B2", "status": "published"},
                        ],
                    },
                },
            },
        }
        bindings = bindings_from_publish_job(job_state)
        assert len(bindings) == 1
        assert bindings[0].seller_sku == "YDX-B2"
        assert bindings[0].source.purchase_block_reason == ""
        assert [(c.source.source_spec_id, c.quantity) for c in bindings[0].bundle_components] == [
            ("spec-black", 1),
            ("spec-white", 1),
        ]

        # 5) 叶子适配器 required_attributes_missing 与无 validation_session 的校验同样支持组合 SKU
        ctx = publish_context_mod.prepare_publish_context(enqueued["product"], "yandex")
        group_adapter = SkuGroupPublishingAdapter(YandexPublishingAdapter())
        assert group_adapter.required_attributes_missing(ctx, app.config.load_store_config()) == []


def test_bundle_only_publish_ozon_and_mercadolibre_and_bad_component_guards(tmp_path):
    """Ozon 与 MercadoLibre CBT 仅选组合 SKU 均可通过真实预检与 payload 构造；停用/缺失子件仍报 BUNDLE_COMPONENT_INACTIVE。"""
    from erp_web.services.listing_currency_service import (
        store_identity_for_platform,
        store_listing_currency_from_auth,
    )
    from erp_web.runtime_units.publish_adapter import (
        MercadoLibrePublishingAdapter,
        OzonPublishingAdapter,
    )
    from erp_web.runtime_units.publish_context import PreparedPublishContext
    from erp_web.runtime_units.sku_publish_adapter import SkuGroupPublishingAdapter
    from erp_web.schemas.category_definition import CategoryAttributeDefinition, CategoryDefinition

    with temp_app_context(tmp_path) as app:
        ozon_store = {
            "client_id": "12345",
            "api_key": "oz-key",
            "auth_status": "测试成功",
            "listing_currency": "CNY",
            "currency_mode": "locked",
            "currency_status": "ready",
            "currency_source": "manual",
            "verified_store_identity": "ozon:12345",
        }
        ml_store = {
            "site_id": "CBT",
            "account_site_id": "CBT",
            "user_id": "999",
            "access_token": "ml-tok",
            "refresh_token": "ml-ref",
            "client_id": "ml-app",
            "client_secret": "ml-sec",
            "auth_status": "测试成功",
            "listing_model": "user_products",
            "user_product_seller": True,
            "listing_currency": "USD",
            "currency_mode": "locked",
            "currency_status": "ready",
            "currency_source": "manual",
            "verified_store_identity": "mercadolibre:999",
            "marketplace_bindings": [
                {"site_id": "MLM", "logistic_type": "remote", "seller_id": "888", "pricing_model": "net_proceeds", "user_products": True},
            ],
        }
        store_cfg = app.config.load_store_config()
        store_cfg["ozon"] = ozon_store
        store_cfg["mercadolibre"] = ml_store
        app.config.save_store_config(store_cfg)

        ozon_fp = store_listing_currency_from_auth(
            "ozon", store_identity_for_platform("ozon", ozon_store), ozon_store
        )["currency_fingerprint"]
        ml_fp = store_listing_currency_from_auth(
            "mercadolibre", store_identity_for_platform("mercadolibre", ml_store), ml_store
        )["currency_fingerprint"]

        skus = normalize_product_skus([
            {
                "id": "child-a",
                "name": "单品 A",
                "cost_cny": "10",
                "supplier_stock": "20",
                "package_dimensions": {"length_cm": "0.0", "width_cm": "0.0", "height_cm": "0.0", "weight_kg": "0.1"},
                "active": True,
            },
            {
                "id": "child-b",
                "name": "单品 B",
                "cost_cny": "15",
                "supplier_stock": "12",
                "package_dimensions": {"length_cm": "0.0", "width_cm": "0.0", "height_cm": "0.0", "weight_kg": "0.2"},
                "active": True,
            },
            {
                "id": "bundle-ab",
                "name": "A+B 套装",
                "package_dimensions": {"length_cm": "15", "width_cm": "10", "height_cm": "5", "weight_kg": ""},
                "bundle_components": [{"sku_id": "child-a", "quantity": 1}, {"sku_id": "child-b", "quantity": 1}],
                "active": True,
            },
        ])
        bundle_fact = skus[2]

        # Ozon：草稿 sku_items 甚至完全不含单品子 SKU 行，仅保留组合 SKU
        ozon_product = {
            "product_id": "prod-oz-bundle",
            "name": "A+B Set",
            "brand": "BrandX",
            "model": "ModelX",
            "source": {
                "title": "A+B Set",
                "image_pool": [{"id": "img-1", "url": "https://cdn.example.com/oz.jpg", "origin": "source", "selected": True, "is_main": True}],
            },
            "sku_items": skus,
            "drafts": {
                "ozon": {
                    "draft_id": "draft-oz-bundle",
                    "platform": "ozon",
                    "site": "global",
                    "title": "Набор A+B",
                    "description": "Описание набора A+B",
                    "category_id": "91565",
                    "description_category_id": "17028922",
                    "grouping": {"mode": "separate", "name": "Набор A+B"},
                    "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
                    "target_sites": [{"platform": "ozon", "site": "global", "category_id": "91565", "description_category_id": "17028922"}],
                    "sku_items": [
                        {
                            "sku_id": "bundle-ab",
                            "selected": True,
                            "sku": "OZ-BUNDLE-1",
                            "stock": "10",
                            "pricing": _make_bundle_quote(
                                {"sku_items": skus}, bundle_fact, platform="ozon", site="global", category_id="91565",
                                currency="CNY", currency_fingerprint=ozon_fp, amount="99",
                                extra_basis={"shipping_evidence": {"source": "ogl_tariff"}, "electronic_service": True},
                            ),
                        },
                    ],
                },
            },
        }
        oz_def = CategoryDefinition(
            platform="ozon",
            category_id="91565",
            required=(),
            optional=(CategoryAttributeDefinition(id="4191", name="Аннотация"),),
        )
        oz_adapter = SkuGroupPublishingAdapter(OzonPublishingAdapter())
        oz_ctx = PreparedPublishContext(
            product=ozon_product,
            draft=ozon_product["drafts"]["ozon"],
            target=ozon_product["drafts"]["ozon"]["target_sites"][0],
            category_definition=oz_def,
            platform="ozon",
        )
        assert oz_adapter.required_attributes_missing(oz_ctx, store_cfg) == []
        oz_check = oz_adapter.validate_draft(oz_ctx, store_cfg)
        assert oz_check["ok"] is True, oz_check["errors"]
        oz_payload = oz_adapter.build_payload(oz_ctx, store_cfg)
        assert [item["sku_id"] for item in oz_payload["items"]] == ["bundle-ab"]
        assert oz_payload["items"][0]["payload"]["items"][0]["weight"] == 300

        # Ozon：停用子 SKU 仍报 BUNDLE_COMPONENT_INACTIVE，不崩溃为 SKU_PUBLISH_INVALID
        inactive_skus = [
            {**skus[0], "active": False},
            skus[1],
            skus[2],
        ]
        inactive_product = {**ozon_product, "sku_items": inactive_skus}
        inactive_ctx = oz_ctx.with_product(inactive_product)
        inactive_check = oz_adapter.validate_draft(inactive_ctx, store_cfg)
        assert inactive_check["ok"] is False
        assert any(err["code"] == "BUNDLE_COMPONENT_INACTIVE" for err in inactive_check["errors"])
        assert not any(err["code"] == "SKU_PUBLISH_INVALID" for err in inactive_check["errors"])

        # Ozon：未规范化脏数据缺失子 SKU 时也稳定报 BUNDLE_COMPONENT_INACTIVE
        missing_child_product = {**ozon_product, "sku_items": [skus[1], skus[2]]}
        missing_ctx = oz_ctx.with_product(missing_child_product)
        missing_check = oz_adapter.validate_draft(missing_ctx, store_cfg)
        assert missing_check["ok"] is False
        assert any(err["code"] == "BUNDLE_COMPONENT_INACTIVE" for err in missing_check["errors"])
        assert not any(err["code"] == "SKU_PUBLISH_INVALID" for err in missing_check["errors"])

        # MercadoLibre CBT：仅选组合 SKU
        sites_to_sell = [
            {"site_id": "MLM", "logistic_type": "remote", "pricing_model": "net_proceeds", "net_proceeds": "18.5"},
        ]
        ml_product = {
            "product_id": "prod-ml-bundle",
            "name": "Set A+B",
            "brand": "BrandX",
            "model": "ModelX",
            "source": {
                "title": "Set A+B",
                "image_pool": [{"id": "img-ml", "url": "https://cdn.example.com/ml.jpg", "origin": "source", "selected": True, "is_main": True}],
            },
            "sku_items": skus,
            "drafts": {
                "mercadolibre": {
                    "draft_id": "draft-ml-bundle",
                    "platform": "mercadolibre",
                    "site": "CBT",
                    "language": "es-MX",
                    "title": "Set A y B 2 piezas",
                    "global_title": "Set A y B 2 piezas",
                    "description": "Incluye pieza A y pieza B.",
                    "category_id": "CBT1234",
                    "grouping": {"mode": "separate", "name": "Set A y B"},
                    "images": [{"asset_id": "img-ml", "role": "main", "order": 0}],
                    "sites_to_sell": sites_to_sell,
                    "sale_terms": [
                        {"id": "WARRANTY_TYPE", "value_id": "6150835", "value_name": "Sin garantía"},
                    ],
                    "target_sites": [
                        {"platform": "mercadolibre", "site": "CBT", "language": "es-MX", "category_id": "CBT1234", "sites_to_sell": sites_to_sell},
                    ],
                    "sku_items": [
                        {"sku_id": "child-a", "selected": False, "sku": "ML-A", "stock": "20"},
                        {"sku_id": "child-b", "selected": False, "sku": "ML-B", "stock": "12"},
                        {
                            "sku_id": "bundle-ab",
                            "selected": True,
                            "sku": "ML-BUNDLE-1",
                            "stock": "10",
                            "pricing": _make_bundle_quote(
                                {"sku_items": skus}, bundle_fact, platform="mercadolibre", site="CBT", category_id="CBT1234",
                                currency="USD", currency_fingerprint=ml_fp, amount="18.5",
                                extra_basis={"destination_pricing_modes": [{"site_id": "MLM", "logistic_type": "remote", "pricing_model": "net_proceeds"}]},
                                sites_to_sell=sites_to_sell,
                            ),
                        },
                    ],
                },
            },
        }
        ml_def = CategoryDefinition(
            platform="mercadolibre",
            category_id="CBT1234",
            required=(
                CategoryAttributeDefinition(id="BRAND", name="Marca", required=True),
                CategoryAttributeDefinition(id="MODEL", name="Modelo", required=True),
            ),
            optional=(),
        )
        ml_adapter = SkuGroupPublishingAdapter(MercadoLibrePublishingAdapter())
        ml_ctx = PreparedPublishContext(
            product=ml_product,
            draft=ml_product["drafts"]["mercadolibre"],
            target=ml_product["drafts"]["mercadolibre"]["target_sites"][0],
            category_definition=ml_def,
            platform="mercadolibre",
        )
        assert ml_adapter.required_attributes_missing(ml_ctx, store_cfg) == []
        ml_check = ml_adapter.validate_draft(ml_ctx, store_cfg)
        assert ml_check["ok"] is True, ml_check["errors"]
        ml_payload = ml_adapter.build_payload(ml_ctx, store_cfg)
        assert [item["sku_id"] for item in ml_payload["items"]] == ["bundle-ab"]


def test_yandex_ozon_per_sku_titles_freeze_group_name_and_exclude_copy_warnings(tmp_path, monkeypatch):
    """Yandex/Ozon 逐 SKU 标题生效且合卡组名保持公共一致，copy_warnings 永不进入发布报文。"""
    from copy import deepcopy

    from erp_web.services.listing_currency_service import (
        store_identity_for_platform,
        store_listing_currency_from_auth,
    )
    from erp_web.runtime_units.publish_adapter import (
        OzonPublishingAdapter,
        YandexPublishingAdapter,
    )
    from erp_web.runtime_units.publish_context import PreparedPublishContext
    from erp_web.runtime_units.sku_publish_adapter import SkuGroupPublishingAdapter
    from erp_web.schemas.category_definition import CategoryAttributeDefinition, CategoryDefinition
    from tests.yandex_logistics_support import PLAN, install_logistics

    with temp_app_context(tmp_path) as app:
        install_logistics(monkeypatch)
        yandex_store = {
            "api_token": "ydx-tok",
            "campaign_id": "111",
            "business_id": "222",
            "placement_type": "FBS",
            "stock_update_mode": "business",
            "auth_status": "测试成功",
            "listing_currency": "CNY",
            "currency_mode": "locked",
            "currency_status": "ready",
            "currency_source": "manual",
            "verified_store_identity": "yandex:222:111",
        }
        ozon_store = {
            "client_id": "12345",
            "api_key": "ozon-key",
            "auth_status": "测试成功",
            "listing_currency": "CNY",
            "currency_mode": "locked",
            "currency_status": "ready",
            "currency_source": "manual",
            "verified_store_identity": "ozon:12345",
        }
        store_cfg = app.config.load_store_config()
        store_cfg["yandex"] = yandex_store
        store_cfg["ozon"] = ozon_store
        app.config.save_store_config(store_cfg)

        ydx_fp = store_listing_currency_from_auth(
            "yandex", store_identity_for_platform("yandex", yandex_store), yandex_store
        )["currency_fingerprint"]
        oz_fp = store_listing_currency_from_auth(
            "ozon", store_identity_for_platform("ozon", ozon_store), ozon_store
        )["currency_fingerprint"]

        skus = normalize_product_skus([
            {
                "id": "s-25",
                "name": "2.5L",
                "cost_cny": "20",
                "supplier_stock": "50",
                "package_dimensions": {"length_cm": "15", "width_cm": "10", "height_cm": "10", "weight_kg": "0.2"},
                "active": True,
            },
            {
                "id": "b-2",
                "name": "2.5L×2",
                "package_dimensions": {"length_cm": "20", "width_cm": "15", "height_cm": "10", "weight_kg": ""},
                "bundle_components": [{"sku_id": "s-25", "quantity": 2}],
                "active": True,
            },
            {
                "id": "b-3",
                "name": "2.5L×3",
                "package_dimensions": {"length_cm": "25", "width_cm": "15", "height_cm": "10", "weight_kg": ""},
                "bundle_components": [{"sku_id": "s-25", "quantity": 3}],
                "active": True,
            },
        ])
        b2, b3 = skus[1], skus[2]
        tmp_prod = {"sku_items": skus}

        # 1. Yandex 合卡（grouping.name 故意留空，兜底使用公共 draft.title）
        ydx_common_title = "Набор контейнеров для сыпучих продуктов, пластиковые, 2,5 л"
        ydx_title_b2 = "Набор контейнеров для сыпучих продуктов, пластиковые, 2,5 л, 2 шт."
        ydx_title_b3 = "Набор контейнеров для сыпучих продуктов, пластиковые, 2,5 л, 3 шт."
        ydx_extra = {"shipping_evidence": {"fulfillment_plan": deepcopy(PLAN)}, "shipping_selection": {}}
        ydx_product = {
            "product_id": "prod-sku-title-ydx",
            "name": "储粮桶",
            "brand": "HomeStore",
            "model": "GrainBox",
            "source": {
                "title": "储粮桶",
                "image_pool": [{"id": "img-1", "url": "https://cdn.example.com/1.jpg", "origin": "source", "selected": True, "is_main": True}],
            },
            "sku_items": skus,
            "drafts": {
                "yandex": {
                    "draft_id": "draft-sku-title-ydx",
                    "platform": "yandex",
                    "site": "global",
                    "language": "ru-RU",
                    "title": ydx_common_title,
                    "description": "Пластиковые контейнеры для сыпучих продуктов.",
                    "copy_warnings": ["内部运营告警：请核对量杯配件"],
                    "category_id": "75790086",
                    "grouping": {"mode": "combined", "name": ""},
                    "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
                    "target_sites": [{"platform": "yandex", "site": "global", "language": "ru-RU", "category_id": "75790086"}],
                    "sku_items": [
                        {
                            "sku_id": "b-2",
                            "selected": True,
                            "sku": "YDX-G2",
                            "title": ydx_title_b2,
                            "stock": "20",
                            "attributes_by_target": {"yandex:global": {"14805583": {"value": "2", "unit": "шт"}}},
                            "pricing": _make_bundle_quote(
                                tmp_prod, b2, platform="yandex", site="global", category_id="75790086",
                                currency="CNY", currency_fingerprint=ydx_fp, amount="99", extra_basis=ydx_extra,
                            ),
                        },
                        {
                            "sku_id": "b-3",
                            "selected": True,
                            "sku": "YDX-G3",
                            "title": ydx_title_b3,
                            "stock": "15",
                            "attributes_by_target": {"yandex:global": {"14805583": {"value": "3", "unit": "шт"}}},
                            "pricing": _make_bundle_quote(
                                tmp_prod, b3, platform="yandex", site="global", category_id="75790086",
                                currency="CNY", currency_fingerprint=ydx_fp, amount="139", extra_basis=ydx_extra,
                            ),
                        },
                    ],
                },
            },
        }
        ydx_def = CategoryDefinition(
            platform="yandex",
            category_id="75790086",
            required=(),
            optional=(
                CategoryAttributeDefinition(id="200", name="Объединить на одной карточке"),
                CategoryAttributeDefinition(id="14805583", name="Единиц в упаковке", variation_role="variant", value_type="decimal", default_unit="шт"),
            ),
        )
        ydx_adapter = SkuGroupPublishingAdapter(YandexPublishingAdapter())
        ydx_ctx = PreparedPublishContext(
            product=ydx_product,
            draft=ydx_product["drafts"]["yandex"],
            target=ydx_product["drafts"]["yandex"]["target_sites"][0],
            category_definition=ydx_def,
            platform="yandex",
        )
        ydx_check = ydx_adapter.validate_draft(ydx_ctx, store_cfg)
        assert ydx_check["ok"] is True, ydx_check["errors"]
        ydx_payload = ydx_adapter.build_payload(ydx_ctx, store_cfg)
        ydx_offers = [item["payload"]["catalog"]["offer"] for item in ydx_payload["items"]]
        assert [offer["name"] for offer in ydx_offers] == [ydx_title_b2, ydx_title_b3]
        for offer in ydx_offers:
            group_params = [p for p in offer["parameterValues"] if p["parameterId"] == 200]
            assert group_params == [{"parameterId": 200, "value": ydx_common_title}]
        assert "内部运营告警" not in str(ydx_payload)

        # Yandex 单 SKU 标题超 120 字时预检拦截并定位到对应 sku_id
        ydx_overlong = deepcopy(ydx_product)
        ydx_overlong["drafts"]["yandex"]["sku_items"][1]["title"] = "я" * 121
        ydx_overlong_ctx = PreparedPublishContext(
            product=ydx_overlong,
            draft=ydx_overlong["drafts"]["yandex"],
            target=ydx_overlong["drafts"]["yandex"]["target_sites"][0],
            category_definition=ydx_def,
            platform="yandex",
        )
        overlong_check = ydx_adapter.validate_draft(ydx_overlong_ctx, store_cfg)
        assert overlong_check["ok"] is False
        title_errs = [e for e in overlong_check["errors"] if e["code"] == "TITLE_TOO_LONG"]
        assert len(title_errs) == 1
        assert title_errs[0]["affected_sku_ids"] == ["b-3"]

        # 2. Ozon 合卡（grouping.name 留空；关键验证：单 SKU 标题不会污染合卡属性导致拆卡）
        oz_common_title = "Набор контейнеров для сыпучих продуктов, пластиковые, 2,5 л"
        oz_title_b2 = "Набор контейнеров для сыпучих продуктов, пластиковые, 2,5 л, 2 шт."
        oz_title_b3 = "Набор контейнеров для сыпучих продуктов, пластиковые, 2,5 л, 3 шт."
        oz_product = {
            "product_id": "prod-sku-title-oz",
            "name": "储粮桶",
            "brand": "HomeStore",
            "model": "GrainBox",
            "source": {
                "title": "储粮桶",
                "image_pool": [{"id": "img-1", "url": "https://cdn.example.com/1.jpg", "origin": "source", "selected": True, "is_main": True}],
            },
            "sku_items": skus,
            "drafts": {
                "ozon": {
                    "draft_id": "draft-sku-title-oz",
                    "platform": "ozon",
                    "site": "global",
                    "language": "ru-RU",
                    "title": oz_common_title,
                    "description": "Пластиковые контейнеры для сыпучих продуктов.",
                    "copy_warnings": ["内部运营告警：请核对盖子颜色"],
                    "category_id": "91565",
                    "description_category_id": "17028922",
                    "grouping": {"mode": "combined", "name": ""},
                    "images": [{"asset_id": "img-1", "role": "main", "order": 0}],
                    "target_sites": [{"platform": "ozon", "site": "global", "category_id": "91565", "description_category_id": "17028922"}],
                    "sku_items": [
                        {
                            "sku_id": "b-2",
                            "selected": True,
                            "sku": "OZ-G2",
                            "title": oz_title_b2,
                            "stock": "20",
                            "attributes_by_target": {"ozon:global": {"4383": "2"}},
                            "pricing": _make_bundle_quote(
                                tmp_prod, b2, platform="ozon", site="global", category_id="91565",
                                currency="CNY", currency_fingerprint=oz_fp, amount="99",
                                extra_basis={"shipping_evidence": {"source": "ogl_tariff"}, "electronic_service": True},
                            ),
                        },
                        {
                            "sku_id": "b-3",
                            "selected": True,
                            "sku": "OZ-G3",
                            "title": oz_title_b3,
                            "stock": "15",
                            "attributes_by_target": {"ozon:global": {"4383": "3"}},
                            "pricing": _make_bundle_quote(
                                tmp_prod, b3, platform="ozon", site="global", category_id="91565",
                                currency="CNY", currency_fingerprint=oz_fp, amount="139",
                                extra_basis={"shipping_evidence": {"source": "ogl_tariff"}, "electronic_service": True},
                            ),
                        },
                    ],
                },
            },
        }
        oz_def = CategoryDefinition(
            platform="ozon",
            category_id="91565",
            required=(),
            optional=(
                CategoryAttributeDefinition(id="9048", name="Объединить на одной карточке", variation_role="parent"),
                CategoryAttributeDefinition(id="4383", name="Количество в упаковке", variation_role="variant"),
                CategoryAttributeDefinition(id="4191", name="Аннотация"),
            ),
        )
        oz_adapter = SkuGroupPublishingAdapter(OzonPublishingAdapter())
        oz_ctx = PreparedPublishContext(
            product=oz_product,
            draft=oz_product["drafts"]["ozon"],
            target=oz_product["drafts"]["ozon"]["target_sites"][0],
            category_definition=oz_def,
            platform="ozon",
        )
        oz_check = oz_adapter.validate_draft(oz_ctx, store_cfg)
        assert oz_check["ok"] is True, oz_check["errors"]
        oz_payload = oz_adapter.build_payload(oz_ctx, store_cfg)
        oz_items = [item["payload"]["items"][0] for item in oz_payload["items"]]
        assert [item["name"] for item in oz_items] == [oz_title_b2, oz_title_b3]
        for oz_item in oz_items:
            group_attrs = [a for a in oz_item["attributes"] if a["id"] == 9048]
            assert group_attrs == [{"complex_id": 0, "id": 9048, "values": [{"value": oz_common_title}]}]
        assert "内部运营告警" not in str(oz_payload)

        # Ozon 单 SKU 标题超 120 字时预检拦截
        oz_overlong = deepcopy(oz_product)
        oz_overlong["drafts"]["ozon"]["sku_items"][0]["title"] = "я" * 121
        oz_overlong_ctx = PreparedPublishContext(
            product=oz_overlong,
            draft=oz_overlong["drafts"]["ozon"],
            target=oz_overlong["drafts"]["ozon"]["target_sites"][0],
            category_definition=oz_def,
            platform="ozon",
        )
        oz_overlong_check = oz_adapter.validate_draft(oz_overlong_ctx, store_cfg)
        assert oz_overlong_check["ok"] is False
        oz_title_errs = [e for e in oz_overlong_check["errors"] if e["code"] == "TITLE_TOO_LONG"]
        assert len(oz_title_errs) == 1
        assert oz_title_errs[0]["affected_sku_ids"] == ["b-2"]


def test_save_draft_bundle_skus_batch_atomic_image_and_capability(tmp_path):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from pydantic_ai.tools import ToolDefinition

    from erp_web.ai_capability_composition import APPLICATION_CAPABILITY_CATALOG
    from erp_web.runtime_units.product_write_capabilities import (
        ProductWriteCapabilityScope,
        draft_bundle_sku_save_batch,
    )
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.schemas.product_facts import DraftBundleSkuBatchSaveRequest
    from erp_web.services.ai_tool_discovery import match_tool_queries

    with temp_app_context(tmp_path) as app:
        product, draft = _seed_product(app, with_second_draft=False)
        # 为商品添加图片池资产以验证可选 image_asset_id 绑定与校验
        product["source"]["image_pool"] = [
            {
                "id": "img-red-1",
                "url": "https://example.test/red.jpg",
                "origin": "source",
                "usage": "main",
                "selected": True,
                "is_main": True,
                "width": 800,
                "height": 800,
            }
        ]
        product = app.products.save_product(product)
        draft = app.db.load_draft_model(draft["draft_id"])

        # 1. 非法图片资产 ID 整批拒绝，不发生部分写入
        _, err, status = app.products.save_draft_bundle_skus({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": product["updated_at"],
            "expected_draft_updated_at": draft["updated_at"],
            "items": [
                {
                    "name": "红2件",
                    "options": {"颜色": "红色", "套装": "2件"},
                    "bundle_components": [{"sku_id": "sku-red", "quantity": 2}],
                    "image_asset_id": "img-red-1",
                },
                {
                    "name": "蓝2件",
                    "options": {"颜色": "蓝色", "套装": "2件"},
                    "bundle_components": [{"sku_id": "sku-blue", "quantity": 2}],
                    "image_asset_id": "img-missing",
                },
            ],
        })
        assert status == 400 and err is not None and err["error_code"] == "BUNDLE_SKU_INVALID"
        assert len(app.db.load_product_model(product["product_id"], include_drafts=False)["sku_items"]) == 2

        # 2. 通过 AI Capability draft_bundle_sku_save_batch 一次原子新建多条组合 SKU
        req = DraftBundleSkuBatchSaveRequest.model_validate({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": product["updated_at"],
            "expected_draft_updated_at": draft["updated_at"],
            "items": [
                {
                    "name": "红2件",
                    "options": {"颜色": "红色", "套装": "2件"},
                    "bundle_components": [{"sku_id": "sku-red", "quantity": 2}],
                    "image_asset_id": "img-red-1",
                },
                {
                    "name": "蓝2件",
                    "options": {"颜色": "蓝色", "套装": "2件"},
                    "bundle_components": [{"sku_id": "sku-blue", "quantity": 2}],
                },
                {
                    "name": "红+蓝",
                    "options": {"颜色": "红蓝", "套装": "2件"},
                    "bundle_components": [
                        {"sku_id": "sku-red", "quantity": 1},
                        {"sku_id": "sku-blue", "quantity": 1},
                    ],
                },
            ],
        })
        res = draft_bundle_sku_save_batch(
            req,
            scope=ProductWriteCapabilityScope(products=app.products),
            execution=AiExecutionContext(
                task_run_id="run-1",
                attempt_id="att-1",
                deadline_at=datetime.now(timezone.utc) + timedelta(minutes=2),
                budget_profile="default",
            ),
        )
        assert res.saved_count == 3
        assert res.created_count == 3
        assert res.updated_count == 0
        assert [item.cost_cny for item in res.items] == ["25", "30", "27.5"]
        assert [item.weight_kg for item in res.items] == ["0.4", "0.7", "0.55"]

        saved_product = app.db.load_product_model(product["product_id"], include_drafts=False)
        by_id = {row["id"]: row for row in saved_product["sku_items"]}
        # 显式传入 image_asset_id 时绑定；未传时默认留空，保留套装待补图流程
        assert by_id[res.items[0].sku_id]["image_asset_id"] == "img-red-1"
        assert by_id[res.items[1].sku_id]["image_asset_id"] == ""

        # 3. 同一批次禁止重复编辑同一组合 SKU
        _, dup_err, dup_status = app.products.save_draft_bundle_skus({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": res.product_updated_at,
            "expected_draft_updated_at": res.draft_updated_at,
            "items": [
                {"sku_id": res.items[0].sku_id, "name": "红2件A", "bundle_components": [{"sku_id": "sku-red", "quantity": 2}]},
                {"sku_id": res.items[0].sku_id, "name": "红2件B", "bundle_components": [{"sku_id": "sku-red", "quantity": 2}]},
            ],
        })
        assert dup_status == 400 and dup_err is not None and "重复修改" in dup_err["error"]

        # 4. 混合编辑与新增，并确认编辑未传 image_asset_id 时保留原图
        mix_res, mix_err, mix_status = app.products.save_draft_bundle_skus({
            "draft_id": draft["draft_id"],
            "expected_product_updated_at": res.product_updated_at,
            "expected_draft_updated_at": res.draft_updated_at,
            "items": [
                {
                    "sku_id": res.items[0].sku_id,
                    "name": "红3件",
                    "options": {"颜色": "红色", "套装": "3件"},
                    "bundle_components": [{"sku_id": "sku-red", "quantity": 3}],
                },
                {
                    "name": "蓝3件",
                    "options": {"颜色": "蓝色", "套装": "3件"},
                    "bundle_components": [{"sku_id": "sku-blue", "quantity": 3}],
                },
            ],
        })
        assert mix_status == 200 and mix_err is None
        assert mix_res["created_count"] == 1 and mix_res["updated_count"] == 1
        reloaded = {
            row["id"]: row
            for row in app.db.load_product_model(product["product_id"], include_drafts=False)["sku_items"]
        }
        assert reloaded[res.items[0].sku_id]["image_asset_id"] == "img-red-1"
        assert reloaded[res.items[0].sku_id]["cost_cny"] == "37.5"

        # 5. 工具发现可同时检索到单条与批量组合 SKU 工具
        tool_defs = [
            ToolDefinition(name=name, description=str(binding.definition.description or ""))
            for name, binding in APPLICATION_CAPABILITY_CATALOG.tools.items()
        ]
        matched = match_tool_queries(
            SimpleNamespace(discovered_tool_names=()),
            ["组合 SKU 批量添加 bundle"],
            tool_defs,
        )
        assert "draft_bundle_sku_save_batch" in matched
        assert "draft_bundle_sku_save" in matched


def test_enrich_image_pool_skips_disk_read_when_width_height_present(monkeypatch):
    from erp_web.runtime_units import image_pool_core

    def _fail_disk_read(_path):
        raise AssertionError("已有 width/height 时不应重复打开本地图片文件")

    monkeypatch.setattr(image_pool_core, "_read_image_dimensions_from_path", _fail_disk_read)
    item = {
        "id": "src_1",
        "path": "data/images/sample.jpg",
        "width": 800,
        "height": 800,
        "size_label": "800x800",
    }
    enriched = image_pool_core.enrich_image_pool_item_dimensions(item)
    assert enriched["width_px"] == 800
    assert enriched["height_px"] == 800
    assert enriched["size_label"] == "800x800"


def test_compact_persisted_exchange_rates_and_legacy_draft_cleanup(tmp_path):
    from erp_web.product_model.sku_model import compact_persisted_exchange_rates

    bloated_rates = {
        "ok": True,
        "source": "https://open.er-api.com/v6/latest/USD",
        "fetched_at": "2026-12-07T00:00:00Z",
        "cached": False,
        "manual_overrides": {"usd_cny_rate": 7.1},
        "rates": {
            "usd_cny_rate": 7.1,
            "mxn_usd_rate": 18.2,
            "rub_usd_rate": 85.0,
            "rub_cny_rate": 11.97,
            "currency_usd_rates": {
                "USD": 1.0,
                "CNY": 7.1,
                "MXN": 18.2,
                "RUB": 85.0,
                "CLP": 940.0,
                **{f"C{i:02d}": float(i + 1) for i in range(150)},
            },
        },
        "raw": {
            "base_code": "USD",
            "documentation": "https://example.com/docs",
            "rates": {f"C{i:02d}": float(i + 1) for i in range(150)},
        },
    }
    targets = {
        "mercadolibre:mlc": {
            "listing_currency": "CLP",
            "applied_price": {"amount": "19900", "currency": "CLP"},
        }
    }
    compacted = compact_persisted_exchange_rates(bloated_rates, targets)
    assert "raw" not in compacted
    assert compacted["source"] == bloated_rates["source"]
    assert compacted["fetched_at"] == bloated_rates["fetched_at"]
    assert compacted["manual_overrides"] == {"usd_cny_rate": 7.1}
    assert set(compacted["rates"]["currency_usd_rates"]) == {"USD", "CNY", "MXN", "RUB", "CLP"}

    # 保存含旧版膨胀汇率表的草稿时，落库自动裁剪，不再写入 raw 与无关币种
    with temp_app_context(tmp_path) as app:
        product, draft = _seed_product(app)
        draft["sku_items"][0]["pricing"] = {
            "applied": True,
            "common": {"cost_cny": "12.5"},
            "exchange_rates": bloated_rates,
            "targets": {
                "yandex:global": {
                    "platform": "yandex",
                    "site": "global",
                    "listing_currency": "RUB",
                    "applied_price": {"amount": "999", "currency": "RUB"},
                    "calculation_basis": {"mode": "test"},
                    "calculation_fingerprint": "fp-1",
                }
            },
        }
        saved_res, err, status = app.products.save_draft_content(draft, include_product_drafts=False)
        assert status == 200 and err is None
        saved_rates = saved_res["draft"]["sku_items"][0]["pricing"]["exchange_rates"]
        assert "raw" not in saved_rates
        assert set(saved_rates["rates"]["currency_usd_rates"]) == {"USD", "CNY", "MXN", "RUB"}
        assert saved_rates["manual_overrides"] == {"usd_cny_rate": 7.1}


def test_bundle_unit_count_mismatch_respects_multi_unit_child_skus(tmp_path):
    """子件本身是多只/多片装（如 100 只/盒）时，组合 ×2 填写 200 只不应误报 BUNDLE_UNIT_COUNT_MISMATCH，漏乘或单件子件错填仍报错。"""
    from erp_web.runtime_units.publish_context import PreparedPublishContext
    from erp_web.runtime_units.sku_publish_adapter import SkuGroupPublishingAdapter

    class _NoopItemAdapter:
        platform = "yandex"

        def validate_draft(self, ctx, config):
            del ctx, config
            return {"ok": True, "errors": [], "warnings": []}

    def _check_warnings(child_attr_val, bundle_attr_val, *, mixed=False):
        product = {
            "product_id": "p-gloves",
            "name": "丁腈手套",
            "source": {"image_pool": [{"id": "img-1", "url": "https://cdn.example.com/g.jpg"}]},
            "sku_items": [
                {
                    "id": "child-100",
                    "name": "黑色【100只】/ S",
                    "active": True,
                    "cost_cny": "10",
                    "image_asset_id": "img-1",
                    "package_dimensions": {"length_cm": "26", "width_cm": "13", "height_cm": "8", "weight_kg": "0.5"},
                },
                {
                    "id": "bundle-200",
                    "name": "黑色【200只（100只×2）】/ S",
                    "active": True,
                    "cost_cny": "20",
                    "image_asset_id": "img-1",
                    "bundle_components": [{"sku_id": "child-100", "quantity": 2}],
                    "package_dimensions": {"length_cm": "26", "width_cm": "13", "height_cm": "16", "weight_kg": "1.05"},
                },
            ],
        }
        draft = {
            "draft_id": "d-gloves",
            "platform": "yandex",
            "site": "global",
            "category_id": "12943742",
            "attributes": {},
            "target_sites": [{"platform": "yandex", "site": "global", "category_id": "12943742", "attributes": {}}],
            "sku_items": [
                {
                    "sku_id": "child-100",
                    "sku": "GLV-100",
                    "selected": False,
                    "stock": "100",
                    "attributes_by_target": {"yandex:global": ({"14805583": child_attr_val} if child_attr_val is not None else {})},
                },
                {
                    "sku_id": "bundle-200",
                    "sku": "GLV-200",
                    "selected": True,
                    "stock": "50",
                    "attributes_by_target": {"yandex:global": {"14805583": bundle_attr_val}},
                },
            ],
        }
        if mixed:
            draft["target_sites"][0]["attributes"]["14805583"] = {"unit": "шт", "value": 50}
            product["sku_items"].append({**product["sku_items"][0], "id": "child-50"})
            product["sku_items"][1]["bundle_components"] = [
                {"sku_id": "child-100", "quantity": 1}, {"sku_id": "child-50", "quantity": 1},
            ]
            draft["sku_items"].append({"sku_id": "child-50", "sku": "GLV-50", "selected": False})
        product["drafts"] = {"yandex": draft}
        ctx = PreparedPublishContext(
            product=product,
            draft=draft,
            target=draft["target_sites"][0],
            category_definition=None,
            platform="yandex",
        )
        res = SkuGroupPublishingAdapter(_NoopItemAdapter()).validate_draft(ctx, {})
        return [w for w in res.get("warnings", []) if w.get("code") == "BUNDLE_UNIT_COUNT_MISMATCH"]

    # 1) 子件为 100 只，组合 ×2 填 200 只：不误报。
    assert _check_warnings({"unit": "шт", "value": 100}, {"unit": "шт", "value": 200}) == []
    # 2) 子件为 100 只，组合 ×2 填 2（按盒数计）：同样允许。
    assert _check_warnings({"unit": "шт", "value": 100}, {"unit": "шт", "value": 2}) == []
    # 3) 子件为 100 只，组合 ×2 漏乘仍填 100 只：必须告警并提示子件合计 200。
    missed = _check_warnings({"unit": "шт", "value": 100}, {"unit": "шт", "value": 100})
    assert len(missed) == 1 and "200" in missed[0]["message"]
    # 4) 普通单件子件组合 ×2 错填 1：仍触发告警。
    single_bad = _check_warnings(None, {"unit": "шт", "value": 1})
    assert len(single_bad) == 1 and "组合总件数（2）" in single_bad[0]["message"]
    # A 覆盖为 100，B 继承公共 50，按两盒或合计 150 只均有效。
    assert _check_warnings(100, 150, mixed=True) == []
    assert _check_warnings(100, 2, mixed=True) == []
    assert "150" in _check_warnings(100, 101, mixed=True)[0]["message"]


def test_bundle_save_receipt_reports_copy_invalidation_on_component_quantity_change(tmp_path) -> None:
    from erp_web.product_model.merge_model import apply_copy_payload_to_draft
    from erp_web.runtime_units.product_write_capabilities import (
        ProductWriteCapabilityScope,
        draft_read,
    )
    from erp_web.schemas.product_write_capabilities import DraftReadRequest

    with temp_app_context(tmp_path) as app:
        product = app.products.save_product(
            {
                "product_id": "prod-bundle-copy-inv",
                "name": "棉签",
                "sku_items": [
                    {"id": "a1", "name": "单盒100支", "options": {"规格": "100支"}, "cost_cny": "5", "active": True},
                    {
                        "id": "b1",
                        "name": "2盒装",
                        "options": {"规格": "2盒"},
                        "bundle_components": [{"sku_id": "a1", "quantity": 2}],
                        "active": True,
                    },
                ],
                "drafts": {
                    "yandex": {
                        "draft_id": "draft-bundle-copy-inv",
                        "platform": "yandex",
                        "site": "global",
                        "language": "ru-RU",
                        "sku_items": [
                            {"sku_id": "a1", "selected": False, "sku": "A1"},
                            {"sku_id": "b1", "selected": True, "sku": "B1"},
                        ],
                    }
                },
            }
        )
        draft = app.db.load_draft_model("draft-bundle-copy-inv")
        apply_copy_payload_to_draft(
            draft,
            "yandex",
            {"title": "Ватные палочки, набор 2 шт.", "description": "Набор из 2 коробок."},
            product=product,
        )
        _, err, _ = app.products.save_draft_content(draft)
        assert err is None

        # 同 ID 组合 b1 从 2 件改成 8 件 -> 保存回执显式返回 copy_invalidated 与 invalidated_items=["copy", ...]
        latest_product = app.products.find_indexed_product("prod-bundle-copy-inv", include_drafts=False)
        latest_draft = app.db.load_draft_model("draft-bundle-copy-inv")
        res, save_err, status = app.products.save_draft_bundle_sku(
            {
                "draft_id": "draft-bundle-copy-inv",
                "expected_product_updated_at": latest_product["updated_at"],
                "expected_draft_updated_at": latest_draft["updated_at"],
                "sku_id": "b1",
                "name": "8盒装",
                "options": {"规格": "8盒"},
                "bundle_components": [{"sku_id": "a1", "quantity": 8}],
            }
        )
        assert status == 200 and save_err is None
        assert res["copy_invalidated"] is True
        assert "copy" in res["invalidated_items"]

        # draft_read 同步返回 copy_coverage 指出 changed_fact_sku_ids=["b1"]
        read_res = draft_read(
            DraftReadRequest(draft_id="draft-bundle-copy-inv"),
            scope=ProductWriteCapabilityScope(products=app.products),
        )
        assert read_res.draft.copy_coverage["blocking"] is True
        assert read_res.draft.copy_coverage["changed_fact_sku_ids"] == ["b1"]
        assert "COPY_SKU_FACTS_CHANGED" in read_res.draft.copy_coverage["error_codes"]
