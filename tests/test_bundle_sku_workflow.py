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
