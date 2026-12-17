"""方案 B 完整回归：产品/包装双语义、采集分流、规则派生、上端点保守核价与判档、确认实测与离线迁移。"""
from __future__ import annotations

from copy import deepcopy
import json
import sqlite3

import pytest

from erp_web.facades import product_facade
from erp_web.product_model.attribute_matching import infer_source_attribute_matches, source_package_dimensions, source_product_dimensions
from erp_web.product_model.bundle_model import bundle_package_bounds
from erp_web.product_model.merge_model import normalize_product_model
from erp_web.product_model.package_facts import (
    derive_package_estimates,
    estimated_package_fields,
    package_endpoint_product,
    package_field_state,
    pricing_package_dimensions,
    resolve_packaging_profile,
    sku_missing_unresolvable_package,
    supplier_declared_package_estimates,
)
from erp_web.runtime_units.collect_helpers import finalize_collect_diagnostics, snapshot_field_flags
from erp_web.runtime_units.draft_pricing import price_draft
from erp_web.runtime_units.package_estimate_capabilities import (
    PackageEstimateScope,
    draft_package_estimates_preview,
    draft_package_estimates_propose,
)
from erp_web.runtime_units.sku_publish_projection import sku_quote_errors
from erp_web.runtime_units.source_collect_parsers import parse_1688_product
from erp_web.schemas.draft_pricing import DraftPricingRequest
from erp_web.schemas.package_estimates import PackageEstimatesProposeRequest, PackageFreightPreviewRequest
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.pricing_service import pricing_calculation_fingerprint
from scripts.migrate_sku_dimension_semantics import migrate, migrate_product_dimension_semantics
from tests.test_draft_edit_capabilities import seed_draft


def test_attribute_matching_separates_product_package_carton_and_weights():
    matches = infer_source_attribute_matches({
        "产品尺寸": "20*15*10cm",
        "包装尺寸": "22*17*12cm",
        "外箱尺寸": "60*50*40cm",
        "净重": "350g",
        "毛重": "480g",
    })
    assert matches["product_dimensions"]["scope"] == "product"
    assert matches["product_dimensions"]["normalized"] == {"length_cm": "20", "width_cm": "15", "height_cm": "10"}
    assert matches["package_dimensions"]["scope"] == "package"
    assert matches["package_dimensions"]["normalized"] == {"length_cm": "22", "width_cm": "17", "height_cm": "12"}
    assert matches["carton_dimensions"]["scope"] == "carton"
    assert matches["carton_dimensions"]["normalized"] == {"length_cm": "60", "width_cm": "50", "height_cm": "40"}
    assert matches["product_weight"]["weight_kg"] == "0.35"
    assert matches["package_weight"]["weight_kg"] == "0.48"

    # 仅有外箱尺寸时不得落入单件包装尺寸或产品尺寸。
    carton_only = infer_source_attribute_matches({"外箱箱规": "80*60*50cm"})
    assert "dimensions" not in carton_only
    assert "package_dimensions" not in carton_only
    assert carton_only["carton_dimensions"]["scope"] == "carton"
    assert source_package_dimensions({"attribute_matches": carton_only}) == {"length_cm": "", "width_cm": "", "height_cm": ""}
    assert source_product_dimensions({"attribute_matches": carton_only}) == {"length_cm": "", "width_cm": "", "height_cm": ""}


def test_single_sku_collection_routes_product_size_to_product_dimensions_and_derives_package():
    html = """
    <html>
      <head><title>不锈钢桌面收纳杯 - 阿里巴巴</title></head>
      <body>
        <div id="productAttributes">
          <table><tbody>
            <tr><th>产品尺寸</th><td>120*80*80mm</td><th>净重</th><td>200g</td></tr>
            <tr><th>外箱尺寸</th><td>50*40*30cm</td></tr>
          </tbody></table>
        </div>
      </body>
    </html>
    """
    product = parse_1688_product({"html": html, "text": "", "url": "https://detail.1688.com/offer/999001.html"})
    sku = product["sku_items"][0]
    assert sku["product_dimensions"] == {"length_cm": "12", "width_cm": "8", "height_cm": "8", "weight_kg": "0.2"}
    # 默认判定 carton：边长 +1/+2/+4 cm，毛重 +max(0.05,5%)/+max(0.1,10%)/+max(0.2,20%)
    assert sku["package_dimensions"] == {"length_cm": "14", "width_cm": "10", "height_cm": "10", "weight_kg": "0.3"}
    for field in ("length_cm", "width_cm", "height_cm", "weight_kg"):
        assert package_field_state(sku, field) == "derived"
    assert sku["package_estimates"]["length_cm"]["low"] == 13.0
    assert sku["package_estimates"]["length_cm"]["suggested"] == 14.0
    assert sku["package_estimates"]["length_cm"]["high"] == 16.0
    assert sku["package_estimates"]["weight_kg"]["low"] == 0.25
    assert sku["package_estimates"]["weight_kg"]["high"] == 0.4

    diag = finalize_collect_diagnostics({"success": True, "error_code": ""}, product["source"], "1688")
    assert diag["product_dimensions_found"] is True
    assert diag["package_dimensions_status"] == "derived"
    assert "按产品尺寸估算包装区间" in diag["next_action"]


def test_multi_sku_color_only_vs_size_variant_allocation_and_piece_weight_scale_sanity():
    # 纯颜色变体：可继承产品级尺寸并派生；尺寸变体：不平铺。
    color_html = """
    <html><body>
      <div id="productAttributes"><table><tbody><tr><th>产品尺寸</th><td>20*10*5cm</td><th>净重</th><td>300g</td></tr></tbody></table></div>
      <script>
      window.context=(function(b,d){return d})("",{"result":{"data":{
        "gallery":{"fields":{"subject":"纯色棉布围巾","mainImage":[]}},
        "Root":{"fields":{"dataJson":{"offerBaseInfo":{"offerId":11},"skuModel":{
          "skuProps":[{"prop":"颜色","value":[{"name":"红"},{"name":"蓝"}]}],
          "skuInfoMap":{"红":{"skuId":1,"specAttrs":"红","price":"20"},"蓝":{"skuId":2,"specAttrs":"蓝","price":"20"}}
        }}}},
        "productPackInfo":{"fields":{"pieceWeightScale":{"pieceWeightScaleInfo":[
          {"skuId":1,"weight":400,"length":25,"width":15,"height":6},
          {"skuId":2,"weight":400,"length":10,"width":10,"height":10}
        ]}}}
      }}});
      </script>
    </body></html>
    """
    product = parse_1688_product({"html": color_html, "text": "", "url": "https://detail.1688.com/offer/11.html"})
    sku_red, sku_blue = product["sku_items"]
    # 红色 SKU 的件重尺合理 → supplier 申报
    assert package_field_state(sku_red, "length_cm") == "supplier"
    assert sku_red["package_estimates"]["length_cm"]["low"] == 25.0
    assert sku_red["package_estimates"]["length_cm"]["high"] == 29.0
    assert sku_red["package_estimates"]["weight_kg"]["high"] == 0.46
    # 蓝色 SKU 的件重尺为 10x10x10 占位值 → 被合理性检查拦截，继承纯颜色变体的本体尺寸，包材未指定时使用默认纸箱。
    assert sku_blue["product_dimensions"]["length_cm"] == "20"
    assert package_field_state(sku_blue, "length_cm") == "derived"
    assert resolve_packaging_profile(product, sku_blue)[0] == "carton"

    # 含“尺码”维度的多规格商品，产品级尺寸不得平铺到各 SKU
    size_html = color_html.replace('"prop":"颜色"', '"prop":"尺码"').replace('"红"', '"S"').replace('"蓝"', '"XL"').replace('pieceWeightScaleInfo":[', 'pieceWeightScaleInfo_disabled":[')
    size_product = parse_1688_product({"html": size_html, "text": "", "url": "https://detail.1688.com/offer/12.html"})
    assert all(not any(sku["product_dimensions"].values()) for sku in size_product["sku_items"])
    assert all(sku_missing_unresolvable_package(size_product, sku) for sku in size_product["sku_items"])


def test_supplier_declared_sanity_rejects_bare_and_impossible_values():
    prod = {"length_cm": "20", "width_cm": "15", "height_cm": "10"}
    # 与本体偏差 ≤ 0.5cm → 判为裸尺寸拒收
    dims, est, reasons = supplier_declared_package_estimates(
        {"length_cm": "20.2", "width_cm": "15", "height_cm": "10", "weight_kg": "0.5"},
        prod,
    )
    assert dims["length_cm"] == ""
    assert "length_cm" not in est
    assert any("裸尺寸" in r for r in reasons)
    # 边长 ≤ 1cm 拒收
    dims2, est2, _ = supplier_declared_package_estimates({"length_cm": "1", "width_cm": "10", "height_cm": "10"})
    assert dims2["length_cm"] == "" and not est2
    # 密度 > 25 g/cm³ 拒收
    dims3, est3, reasons3 = supplier_declared_package_estimates(
        {"length_cm": "2", "width_cm": "2", "height_cm": "2", "weight_kg": "0.5"},
    )
    assert dims3 == {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": ""}
    assert any("密度" in r for r in reasons3)


def test_packaging_profiles_and_bundle_derivation_and_propose_lower_bound():
    product = normalize_product_model({
        "product_id": "p-bundle",
        "name": "陶瓷马克杯",
        "sku_items": [
            {
                "id": "c1",
                "name": "单杯",
                "packaging_profile": "fragile",
                "cost_cny": "10",
                "product_dimensions": {"length_cm": "10", "width_cm": "10", "height_cm": "10", "weight_kg": "0.3"},
                "package_dimensions": {},
            },
            {
                "id": "b1",
                "name": "双杯套装",
                "packaging_profile": "fragile",
                "bundle_components": [{"sku_id": "c1", "quantity": 2}],
                "package_dimensions": {},
            },
        ],
    })
    child, bundle = product["sku_items"]
    # 明确指定 fragile（+3/+5/+8 cm，毛重 max(0.1,15%)/max(0.2,25%)/max(0.4,40%)）
    assert resolve_packaging_profile(product, child)[0] == "fragile"
    assert child["package_dimensions"] == {"length_cm": "15", "width_cm": "15", "height_cm": "15", "weight_kg": "0.5"}
    # 组合 SKU：2 件 10x10x10 最小体积装法 20x10x10，加 fragile (+3/+5/+8) -> low 23x13x13, sug 25x15x15, high 28x18x18
    assert bundle["package_dimensions"]["length_cm"] == "25"
    assert bundle["package_dimensions"]["width_cm"] == "15"
    assert bundle["package_dimensions"]["height_cm"] == "15"
    assert package_field_state(bundle, "length_cm") == "derived"
    # 组合毛重按单包总净重 0.6kg + fragile (max(0.2, 0.15)=0.2) = 0.8kg，不叠加两套子件包材（0.5*2=1.0）
    assert bundle["package_dimensions"]["weight_kg"] == "0.8"
    assert package_field_state(bundle, "weight_kg") == "derived"

    bounds = bundle_package_bounds(product, bundle)
    assert bounds is not None
    assert bounds["min_edges_cm"] == [10.0, 10.0, 10.0]
    assert bounds["feasible_cm"] == [20.0, 10.0, 10.0]
    assert bounds["min_volume_cm3"] == 2000.0

    # 切换 manual 后清空派生值
    child["package_mode"] = "manual"
    derive_package_estimates(product)
    assert child["package_dimensions"] == {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": ""}

    # 人工设置实测值后，derive 不会覆盖实测值
    child["package_mode"] = "derived"
    child["packaging_profile"] = "carton"
    child["package_dimensions"] = {"length_cm": "14", "width_cm": "14", "height_cm": "14", "weight_kg": "0.45"}
    derive_package_estimates(product)
    assert package_field_state(child, "length_cm") == "measured"
    assert child["package_dimensions"]["length_cm"] == "14"


def test_bundle_bounds_use_child_facts_and_allow_alternative_layouts():
    app, draft_id = seed_draft()
    product = app.db.load_product_model(app.products.draft_record(draft_id)["product_id"])
    product["sku_items"].append({
        "id": "bundle-1", "name": "4件装，不可套叠", "active": True,
        "bundle_components": [{"sku_id": "sku-0", "quantity": 4}],
    })
    child = product["sku_items"][0]
    child["product_dimensions"] = dict(length_cm=10, width_cm=10, height_cm=10, weight_kg=0.3)
    saved = app.products.save_product(product)
    draft = app.products.draft_record(draft_id)
    draft["sku_items"].append({"sku_id": "bundle-1", "selected": True, "sku": "B-1", "stock": "5"})
    app.products.save_draft_content(draft)
    scope = PackageEstimateScope(products=app.products, load_tariff=lambda *a, **k: {})

    def propose(edges, basis):
        keys = ("length_cm", "width_cm", "height_cm")
        return draft_package_estimates_propose(PackageEstimatesProposeRequest(
            draft_id=draft_id, expected_product_updated_at=saved["updated_at"], require_full_coverage=False,
            estimates=[{
                "sku_id": "bundle-1", "allow_overwrite": True, "basis": basis,
                "dimensions": {k: dict(low=v, suggested=v, high=v + 2) for k, v in zip(keys, edges)},
                "overwrite_reasons": {k: "按子件核实外箱" for k in keys},
            }],
        ), scope)

    # 四只立方体可以两行摆放，不要求把四件叠成 40 cm 高。
    assert propose((22, 22, 12), "按两行并排").sku_count == 1
    for text in ("不可套叠", "开放桶可套叠", "不含配件"):
        with pytest.raises(BusinessCapabilityError) as exc:
            propose((15, 15, 12), text)
        assert exc.value.code == "PACKAGE_ESTIMATE_BUNDLE_TOO_SMALL"
    saved = app.products.update_product_sku_facts({
        "product_id": product["product_id"], "expected_updated_at": saved["updated_at"],
        "changes": [{"sku_id": "bundle-1", "package_mode": "independent"}],
    })
    assert propose((15, 15, 12), "按装箱图核对").sku_count == 1


def _fake_pricing_calculator(payload: dict):
    """根据包装最长边区分轻小件（≤20cm 售价 100 RUB）与普通件（>20cm 售价 150 RUB）。"""
    items = []
    for entry in payload["items"]:
        inp = entry["input"]
        longest = max(float(inp["length_cm"]), float(inp["width_cm"]), float(inp["height_cm"]))
        results = []
        for target in inp["targets"]:
            platform = target["platform"]
            t_key = target["target_key"]
            if platform == "mercadolibre":
                amount = 25.0 if longest > 20 else 20.0
                currency = "USD"
                route = "CBT"
                wh = ""
            else:
                amount = 150.0 if longest > 20 else 100.0
                currency = "RUB"
                route = "普通件" if longest > 20 else "轻小件"
                wh = "wh-normal" if longest > 20 else "wh-xs"
            basis = {
                "cost_cny": str(inp["cost_cny"]),
                "length_cm": str(inp["length_cm"]),
                "width_cm": str(inp["width_cm"]),
                "height_cm": str(inp["height_cm"]),
                "weight_kg": str(inp["weight_kg"]),
                "battery": bool(inp.get("battery")),
                "liquid": bool(inp.get("liquid")),
                "domestic_freight_cny": str(inp.get("domestic_freight_cny", 0)),
                "packaging_cost_cny": str(inp.get("packaging_cost_cny", 0)),
                "other_cost_cny": str(inp.get("other_cost_cny", 0)),
                "listing_currency": currency,
                "currency_fingerprint": "cur-fp",
                "pricing_mode": target.get("pricing_mode", "margin"),
                "shipping_quote_mode": target.get("shipping_quote_mode", "auto"),
                "shipping_currency": target.get("shipping_currency", "CNY"),
                "payment_fee_percent": target.get("payment_fee_percent", 0),
                "other_fee_percent": target.get("other_fee_percent", 0),
                "target_margin_percent": target.get("target_margin_percent", 30),
                "markup_percent": target.get("markup_percent", 30),
                "commission_percent": 10.0,
                "commission_evidence": {
                    "source": "platform_api",
                    "purpose": "prelisting",
                    "endpoint": "/v2/tariffs/calculate",
                    "quoted_at": "2026-12-14T00:00:00Z",
                    "category_id": target.get("category_id", ""),
                    "price": {"amount": amount, "currency": currency},
                    "amount": round(amount * 0.1, 2),
                    "currency": currency,
                    "platform": platform,
                    "length": float(inp["length_cm"]),
                    "width": float(inp["width_cm"]),
                    "height": float(inp["height_cm"]),
                    "weight": float(inp["weight_kg"]),
                },
                "shipping_amount": 12.0 if longest > 20 else 8.0,
                "shipping_currency": "CNY",
                "shipping_quote_mode": "auto",
                "shipping_evidence": {
                    "route": route,
                    "fulfillment_plan": {"publish_warehouse_id": wh, "route_id": route, "fingerprint": f"fp-{wh}"} if wh else {},
                },
            }
            if platform == "mercadolibre":
                dest_list = target.get("sites_to_sell") or [{"site_id": "MLM", "logistic_type": "remote"}]
                basis["destination_pricing_modes"] = [
                    {
                        "site_id": str(dest.get("site_id") or "MLM").upper(),
                        "logistic_type": str(dest.get("logistic_type") or "remote").lower(),
                        "pricing_model": "price",
                    }
                    for dest in dest_list
                ]
            fp = pricing_calculation_fingerprint(basis)
            quote_obj = {
                "ok": True,
                "platform": platform,
                "site": target["site"],
                "target_key": t_key,
                "listing_currency": currency,
                "currency_fingerprint": "cur-fp",
                "applied_price": {"amount": amount, "currency": currency},
                "suggested_price": {"amount": amount, "currency": currency},
                "shipping_cost_cny": 12.0 if longest > 20 else 8.0,
                "shipping_quote_mode": "auto",
                "is_loss": False,
                "errors": [],
                "calculation_basis": basis,
                "calculation_fingerprint": fp,
            }
            if platform == "mercadolibre":
                quote_obj["destination_results"] = [
                    {
                        "site_id": str(dest.get("site_id") or "MLM").upper(),
                        "logistic_type": str(dest.get("logistic_type") or "remote").lower(),
                        "pricing_model": "price",
                        "price": {"amount": amount, "currency": currency},
                        "calculation_fingerprint": fp,
                    }
                    for dest in (target.get("sites_to_sell") or [{"site_id": "MLM", "logistic_type": "remote"}])
                ]
            results.append(quote_obj)
        items.append({"sku_id": entry["sku_id"], "result": {"ok": True, "results": results, "exchange_rates": {}}})
    return {"ok": True, "items": items, "metrics": {"duration_ms": 1.0}}


def test_pricing_uses_high_endpoint_checks_tier_and_confirm_measured_invalidates(monkeypatch):
    app, ml_draft_id = seed_draft()
    product = app.db.load_product_model(app.products.draft_record(ml_draft_id)["product_id"])
    # sku-0：产品本体 18x12x8 cm / 0.2kg -> carton 派生 low=19, sug=20, high=22（跨过 20cm 门槛 -> 待核定）
    product["sku_items"][0]["cost_cny"] = "20"
    product["sku_items"][0]["product_dimensions"] = {"length_cm": "18", "width_cm": "12", "height_cm": "8", "weight_kg": "0.2"}
    product["sku_items"][0]["package_dimensions"] = {}
    # sku-1：产品本体 10x8x6 cm / 0.1kg -> carton 派生 low=11, sug=12, high=14（两端均 ≤20cm -> 档内锁定）
    product["sku_items"][1]["cost_cny"] = "15"
    product["sku_items"][1]["product_dimensions"] = {"length_cm": "10", "width_cm": "8", "height_cm": "6", "weight_kg": "0.1"}
    product["sku_items"][1]["package_dimensions"] = {}
    from erp_web.product_model.defaults import default_draft

    yd = default_draft("yandex")
    yd["draft_id"] = "yandex-pkg-draft"
    yd["sku_items"] = [
        {"sku_id": "sku-0", "selected": True, "stock": "9"},
        {"sku_id": "sku-1", "selected": True, "stock": "9"},
    ]
    product.setdefault("drafts", {})["yandex"] = yd
    saved_product = app.products.save_product(product)

    draft_id = "yandex-pkg-draft"
    draft = app.products.load_draft_content(draft_id)[0]["draft"]
    t_key = f"{draft['platform']}:{draft['site']}".lower()
    monkeypatch.setattr(app.yandex_logistics, "configuration_fingerprint", lambda: "yl-fp")
    monkeypatch.setattr(app.yandex_logistics, "plans", lambda: [
        {"publish_warehouse_id": "wh-normal", "route_id": "普通件", "fingerprint": "fp-wh-normal"},
        {"publish_warehouse_id": "wh-xs", "route_id": "轻小件", "fingerprint": "fp-wh-xs"},
    ])

    preview = price_draft(
        DraftPricingRequest(draft_id=draft_id),
        product_store=app.products,
        calculator=_fake_pricing_calculator,
        store_config_loader=lambda: {},
    )
    assert preview["errors"] == []
    sku0_quote = preview["sku_pricing"]["sku-0"]["targets"][t_key]
    sku1_quote = preview["sku_pricing"]["sku-1"]["targets"][t_key]

    # sku-0 按 high=22cm 核价得 150 RUB，下端点 19cm 得 100 RUB -> pending_review
    assert sku0_quote["applied_price"]["amount"] == 150.0
    assert sku0_quote["calculation_basis"]["length_cm"] == "22"
    assert sku0_quote["package_estimate_check"]["status"] == "pending_review"
    assert sku0_quote["package_estimate_check"]["low"]["applied_price"]["amount"] == 100.0
    assert sku0_quote["package_estimate_check"]["high"]["applied_price"]["amount"] == 150.0

    # sku-1 两端均为轻小件 100 RUB -> locked
    assert sku1_quote["applied_price"]["amount"] == 100.0
    assert sku1_quote["package_estimate_check"]["status"] == "locked"

    # 应用售价后，sku_quote_errors 使用同一 pricing_package_dimensions 口径，不误报报价过期！
    applied = price_draft(
        DraftPricingRequest(draft_id=draft_id, preview_id=preview["preview_id"]),
        product_store=app.products,
        apply=True,
        calculator=_fake_pricing_calculator,
        store_config_loader=lambda: {},
    )
    assert applied["applied"] is True
    saved_draft = applied["draft"]
    latest_product = app.db.load_product_model(saved_product["product_id"])
    assert sku_quote_errors(latest_product["sku_items"][0], saved_draft["sku_items"][0], saved_draft, t_key, product=latest_product) == []
    assert saved_draft["sku_items"][0]["pricing"]["targets"][t_key]["package_estimate_check"]["status"] == "pending_review"

    # 确认为实测后，移除估算标记，旧报价自动失效，再次核价回到实值 20cm -> 100 RUB 且不再有估算检查
    res, status = product_facade.confirm_sku_package_measured_payload({
        "product_id": latest_product["product_id"],
        "expected_updated_at": latest_product["updated_at"],
        "sku_ids": ["sku-0"],
    })
    assert status == 200 and res["ok"] is True and res["confirmed_field_count"] == 4
    confirmed_product = app.db.load_product_model(latest_product["product_id"])
    assert package_field_state(confirmed_product["sku_items"][0], "length_cm") == "measured"
    assert estimated_package_fields(confirmed_product, "sku-0") == ()
    assert app.products.draft_record(draft_id)["sku_items"][0]["pricing"]["applied"] is False

    repreview = price_draft(
        DraftPricingRequest(draft_id=draft_id),
        product_store=app.products,
        calculator=_fake_pricing_calculator,
        store_config_loader=lambda: {},
    )
    re_sku0 = repreview["sku_pricing"]["sku-0"]["targets"][t_key]
    assert re_sku0["applied_price"]["amount"] == 100.0
    assert re_sku0["calculation_basis"]["length_cm"] == "20"
    assert "package_estimate_check" not in re_sku0


def test_mercado_skips_low_run_and_marks_pending_review():
    app, draft_id = seed_draft()
    product = app.db.load_product_model(app.products.draft_record(draft_id)["product_id"])
    product["sku_items"][0]["cost_cny"] = "20"
    product["sku_items"][0]["product_dimensions"] = {"length_cm": "10", "width_cm": "8", "height_cm": "6", "weight_kg": "0.2"}
    product["sku_items"][0]["package_dimensions"] = {}
    app.products.save_product(product)

    draft = app.products.draft_record(draft_id)
    draft["platform"] = "mercadolibre"
    draft["site"] = "CBT"
    draft["target_sites"] = [{
        "platform": "mercadolibre",
        "site": "CBT",
        "language": "es",
        "category_id": "CBT1",
        "listing_currency": "USD",
        "currency_fingerprint": "cur-fp",
        "sites_to_sell": [{"site_id": "MLM", "logistic_type": "remote"}],
    }]
    for row in draft["sku_items"]:
        row["selected"] = row["sku_id"] == "sku-0"
    app.products.save_draft_content(draft)

    calls = []
    def counting_calc(payload):
        calls.append(payload)
        return _fake_pricing_calculator(payload)

    preview = price_draft(
        DraftPricingRequest(draft_id=draft_id),
        product_store=app.products,
        calculator=counting_calc,
        store_config_loader=lambda: {},
    )
    # 仅计算 1 次（high 端点），不重复请求 Mercado low 端点
    assert len(calls) == 1
    check = preview["sku_pricing"]["sku-0"]["targets"]["mercadolibre:cbt"]["package_estimate_check"]
    assert check["status"] == "pending_review"
    assert check["low"]["skipped_reason"]


def test_offline_migration_script_classifies_legacy_skus_and_preserves_measured(tmp_path):
    legacy_product = {
        "schema_version": 5,
        "product_id": "p-mig",
        "name": "桌面收纳架",
        "source": {
            "skus": [
                {"id": "1001", "package_dimensions": {"length_cm": "25", "width_cm": "15", "height_cm": "10", "weight_kg": "0.4"}},
            ],
        },
        "sku_items": [
            {
                "id": "sku-single",
                "source_sku_id": "single",
                "name": "单品",
                "package_dimensions": {"length_cm": "18", "width_cm": "12", "height_cm": "8", "weight_kg": "0.25"},
                "source_snapshot": {"package_dimensions": {"length_cm": "18", "width_cm": "12", "height_cm": "8", "weight_kg": "0.25"}},
            },
            {
                "id": "sku-supplier",
                "source_sku_id": "1001",
                "name": "件重尺规格",
                "package_dimensions": {"length_cm": "25", "width_cm": "15", "height_cm": "10", "weight_kg": "0.4"},
                "source_snapshot": {"package_dimensions": {"length_cm": "25", "width_cm": "15", "height_cm": "10", "weight_kg": "0.4"}},
            },
            {
                "id": "sku-user",
                "source_sku_id": "1002",
                "name": "用户改过",
                "package_dimensions": {"length_cm": "30", "width_cm": "20", "height_cm": "15", "weight_kg": "0.9"},
                "source_snapshot": {"package_dimensions": {"length_cm": "25", "width_cm": "15", "height_cm": "10", "weight_kg": "0.4"}},
            },
        ],
    }
    legacy_draft = {
        "draft_id": "d-mig",
        "product_id": "p-mig",
        "sku_items": [
            {"sku_id": "sku-single", "selected": True, "pricing": {"applied": True}},
            {"sku_id": "sku-supplier", "selected": True, "pricing": {"applied": True}},
            {"sku_id": "sku-user", "selected": True, "pricing": {"applied": True}},
        ],
    }
    updated, next_drafts, actions, affected = migrate_product_dimension_semantics(legacy_product, [legacy_draft])
    by_id = {row["id"]: row for row in updated["sku_items"]}
    assert by_id["sku-single"]["product_dimensions"] == {"length_cm": "18", "width_cm": "12", "height_cm": "8", "weight_kg": "0.25"}
    assert package_field_state(by_id["sku-single"], "length_cm") == "derived"
    assert package_field_state(by_id["sku-supplier"], "length_cm") == "supplier"
    assert package_field_state(by_id["sku-user"], "length_cm") == "measured"
    assert affected == ["d-mig"]
    assert next_drafts[0]["sku_items"][0]["pricing"]["applied"] is False
    assert next_drafts[0]["sku_items"][1]["pricing"]["applied"] is False
    assert next_drafts[0]["sku_items"][2]["pricing"]["applied"] is True

    # SQLite dry-run vs apply 验证
    db_path = tmp_path / "erp.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE products (product_id TEXT PRIMARY KEY, product_json TEXT, source_json TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE platform_drafts (draft_id TEXT PRIMARY KEY, product_id TEXT, draft_json TEXT, updated_at TEXT)")
    conn.execute(
        "INSERT INTO products VALUES (?, ?, ?, ?)",
        ("p-mig", json.dumps(legacy_product, ensure_ascii=False), json.dumps(legacy_product["source"], ensure_ascii=False), "2026-01-01T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO platform_drafts VALUES (?, ?, ?, ?)",
        ("d-mig", "p-mig", json.dumps(legacy_draft, ensure_ascii=False), "2026-01-01T00:00:00Z"),
    )
    conn.commit()
    dry = migrate(conn, apply=False)
    assert dry["affected_draft_ids"] == ["d-mig"]
    # dry-run 不修改数据库
    assert json.loads(conn.execute("SELECT product_json FROM products WHERE product_id='p-mig'").fetchone()[0]) == legacy_product
    applied_report = migrate(conn, apply=True)
    conn.commit()
    assert applied_report["counts"]["商品更新"] == 1
    persisted = json.loads(conn.execute("SELECT product_json FROM products WHERE product_id='p-mig'").fetchone()[0])
    assert package_field_state(persisted["sku_items"][0], "length_cm") == "derived"
    conn.close()


def test_sku_facts_update_returns_derived_packages_and_preview_supports_sku_ids_and_mixed(monkeypatch):
    """写入 product_dimensions 立即返回派生包装区间，且 preview 支持 sku_ids 单试与 estimates 混传。"""
    from erp_web.product_model.defaults import default_draft

    app, ml_draft_id = seed_draft()
    product = app.db.load_product_model(app.products.draft_record(ml_draft_id)["product_id"])
    product["sku_items"][0]["cost_cny"] = "20"
    product["sku_items"][0]["package_dimensions"] = {}
    product["sku_items"][1]["cost_cny"] = "15"
    product["sku_items"][1]["package_dimensions"] = {}
    yd = default_draft("yandex")
    yd["draft_id"] = "yandex-derived-preview"
    yd["sku_items"] = [
        {"sku_id": "sku-0", "selected": True, "stock": "9"},
        {"sku_id": "sku-1", "selected": True, "stock": "9"},
    ]
    product.setdefault("drafts", {})["yandex"] = yd
    saved = app.products.save_product(product)

    # sku-0 写入明确本体尺寸 + 净重 + 彩盒形态；sku-1 仅写入本体尺寸（缺净重，待 AI 补估算毛重）。
    update_res = app.products.update_product_sku_facts({
        "product_id": saved["product_id"],
        "expected_updated_at": saved["updated_at"],
        "changes": [
            {
                "sku_id": "sku-0",
                "product_dimensions": {"length_cm": 19.5, "width_cm": 12.0, "height_cm": 8.0, "weight_kg": 0.12},
                "product_dimension_basis": "原图参数标注 195×120×80mm、净重 120g",
                "packaging_profile": "retail_box",
            },
            {
                "sku_id": "sku-1",
                "product_dimensions": {"length_cm": 18.0, "width_cm": 12.0, "height_cm": 8.0},
                "product_dimension_basis": "原图参数标注 180×120×80mm，无净重",
                "packaging_profile": "carton",
            },
        ],
    })
    assert update_res["changed_count"] == 2
    assert set(update_res["derived_packages"].keys()) == {"sku-0", "sku-1"}
    sku0_derived = update_res["derived_packages"]["sku-0"]
    assert sku0_derived["packaging_profile"] == "retail_box"
    assert sku0_derived["dimensions"]["length_cm"] == {"low": 19.5, "suggested": 20.0, "high": 21.0}
    assert sku0_derived["dimensions"]["weight_kg"] == {"low": 0.13, "suggested": 0.15, "high": 0.2}
    # sku-1 仅派生三边，未派生 weight_kg
    assert set(update_res["derived_packages"]["sku-1"]["dimensions"].keys()) == {"length_cm", "width_cm", "height_cm"}

    def forbidden(*args, **kwargs):
        pytest.fail("包装预览不应进入核价、获取汇率或读取店铺物流方案")

    monkeypatch.setattr("erp_web.runtime_units.pricing_runtime.PricingSession.__init__", forbidden)
    monkeypatch.setattr(app.exchange_rates, "get_rates", forbidden)
    monkeypatch.setattr(app.yandex_logistics, "pricing_plans", forbidden)
    scope = PackageEstimateScope(app.products, lambda _platform: {
        "version": "local-yandex",
        "content": {
            "platform": "yandex",
            "policies": {"extra_small": {"max_edge_cm": "20", "max_sum_cm": "90", "max_g": "500"}},
            "rules": [
                {"id": "xs", "name": "轻小件", "group": "Extra Small", "step_g": "1", "fixed": "5", "per_g": "0.1"},
                {"id": "other", "name": "普通件", "group": "Other", "step_g": "1", "fixed": "60", "per_g": "0.1"},
            ],
        },
    })

    # 混传 sku_ids=[sku-0]（纯派生）+ estimates=[sku-1 固定毛重 0.3kg]：
    # 即使 sku-1 的 weight_kg low==high，也必须对 sku-0 与 sku-1 的派生边长分别试算 low/high（不得短路跳过 high）！
    mixed_preview = draft_package_estimates_preview(
        PackageFreightPreviewRequest.model_validate({
            "draft_id": "yandex-derived-preview",
            "expected_product_updated_at": update_res["updated_at"],
            "sku_ids": ["sku-0"],
            "estimates": [{
                "sku_id": "sku-1",
                "dimensions": {"weight_kg": {"low": 0.3, "suggested": 0.3, "high": 0.3}},
                "basis": "按同类材质估算毛重 0.3kg",
            }],
            "target_keys": ["yandex:global"],
        }),
        scope,
    )
    assert set(mixed_preview.yandex_extra_small_checks.keys()) == {"sku-0", "sku-1"}
    assert "跨过尺寸门槛" in mixed_preview.yandex_extra_small_checks["sku-0"]
    verdicts_by_sku = {v.sku_id: v for v in mixed_preview.tier_verdicts}
    # sku-0 派生长度 19.5~21.0 跨越本地运费表的 20cm 门槛 -> crosses
    assert verdicts_by_sku["sku-0"].verdict == "crosses"
    assert verdicts_by_sku["sku-0"].currency == "RUB"
    assert (verdicts_by_sku["sku-0"].low_amount, verdicts_by_sku["sku-0"].high_amount) == (18, 80)
    assert mixed_preview.tariff_versions == {"yandex": "local-yandex"}
    # sku-1 派生长度 19.0~22.0 跨越 20cm 门槛 -> 同样必须判为 crosses（证明未因 weight_kg low==high 短路）
    assert verdicts_by_sku["sku-1"].verdict == "crosses"

    # 再为 sku-1 补齐净重 0.1kg（派生完成后），支持仅传 sku_ids 试算全量已派生 SKU
    update_res2 = app.products.update_product_sku_facts({
        "product_id": saved["product_id"],
        "expected_updated_at": update_res["updated_at"],
        "changes": [{"sku_id": "sku-1", "product_dimensions": {"weight_kg": 0.1}}],
    })
    sku_ids_only_preview = draft_package_estimates_preview(
        PackageFreightPreviewRequest.model_validate({
            "draft_id": "yandex-derived-preview",
            "expected_product_updated_at": update_res2["updated_at"],
            "sku_ids": ["sku-0", "sku-1"],
            "target_keys": ["yandex:global"],
        }),
        scope,
    )
    assert len(sku_ids_only_preview.tier_verdicts) == 2
    assert all(v.verdict == "crosses" for v in sku_ids_only_preview.tier_verdicts)


def test_flat_pack_components_never_use_assembled_bounds():
    product = normalize_product_model({
        "product_id": "table-set", "name": "折叠桌",
        "sku_items": [
            {"id": "single", "name": "单桌", "cost_cny": "15", "packaging_profile": "flat_pack",
             "product_dimensions": {"length_cm": "70", "width_cm": "45", "height_cm": "80"}},
            {"id": "pair", "name": "双桌", "bundle_components": [{"sku_id": "single", "quantity": 2}]},
        ],
    })
    single, pair = product["sku_items"]
    assert (single["package_mode"], single["packaging_profile"]) == ("independent", "carton")
    assert bundle_package_bounds(product, pair) is None
    assert sku_missing_unresolvable_package(product, pair)
    single["package_dimensions"].update(length_cm="75", width_cm="50", height_cm="6")
    assert bundle_package_bounds(product, pair)["source_kind"] == "package"
    pair["package_mode"] = "independent"
    assert bundle_package_bounds(product, pair) is None
    derive_package_estimates(product)
    assert not pair["package_dimensions"]["height_cm"]


@pytest.mark.parametrize("variant", [
    "空礼盒单拍", "单卖塑料盖（不含玻璃杯）", "单卖木底座", "单卖硅胶吸管", "单卖杯刷", "适配 2L 玻璃壶",
])
def test_packaging_defaults_ignore_title_material_variant_and_basis(variant):
    product = normalize_product_model({
        "product_id": "glass", "name": "2L 玻璃壶", "materials": ["玻璃"],
        "source": {"attributes": {"材质": "玻璃", "发货方式": "拆装发货"}},
        "sku_items": [{
            "id": "lid", "name": variant, "options": {"款式": variant},
            "product_dimension_basis": "适配玻璃壶，按盖子实物尺寸外扩",
            "product_dimensions": dict(length_cm=9, width_cm=9, height_cm=2, weight_kg=0.03),
        }],
    })
    sku = product["sku_items"][0]
    assert resolve_packaging_profile(product, sku)[0] == "carton"
    assert sku["package_dimensions"] == dict(length_cm="11", width_cm="11", height_cm="4", weight_kg="0.13")
    assert resolve_packaging_profile(product, {**sku, "packaging_profile": "fragile"})[0] == "fragile"


def test_legacy_packaging_modes_are_migrated_and_preserved_on_recollection():
    from erp_web.product_model.sku_model import collected_skus, merge_collected_skus

    source = {"title": "灯", "skus": [{"id": "a"}, {"id": "b"}]}
    old = collected_skus(source)
    for row, profile in zip(old, ("flat_pack", "manual")):
        row.pop("package_mode")
        row["source_snapshot"].pop("package_mode")
        row["packaging_profile"] = profile
        row["product_dimensions"] = dict(length_cm="135", width_cm="40", height_cm="30", weight_kg="2")
    product = normalize_product_model({"product_id": "lamp", "sku_items": merge_collected_skus(old, source)})
    first, second = product["sku_items"]
    assert first["package_mode"] == "independent" and first["packaging_profile"] == "carton"
    assert first["package_dimensions"] == dict(length_cm="", width_cm="", height_cm="", weight_kg="2.2")
    assert second["package_mode"] == "manual" and not any(second["package_dimensions"].values())
    assert normalize_product_model(product)["sku_items"] == product["sku_items"]


def test_offline_migration_preserves_flat_pack_shipping_measurements():
    package = dict(length_cm="50", width_cm="35", height_cm="15", weight_kg="2.3")
    old = {"schema_version": 5, "product_id": "lamp", "sku_items": [{
        "id": "s", "source_sku_id": "single", "packaging_profile": "flat_pack",
        "product_dimensions": dict(length_cm="135", width_cm="40", height_cm="30"),
        "package_dimensions": package, "source_snapshot": {"package_dimensions": package},
    }]}
    migrated, *_ = migrate_product_dimension_semantics(old, [])
    row, = migrated["sku_items"]
    assert row["package_mode"] == "independent" and row["packaging_profile"] == "carton"
    assert row["package_dimensions"] == package and row["product_dimensions"]["length_cm"] == "135"
    assert migrate_product_dimension_semantics(migrated, [])[0]["sku_items"] == [row]


def test_recollection_checks_new_supplier_edges_in_saved_packing_mode():
    from erp_web.product_model.sku_model import collected_skus, merge_collected_skus

    source = {"title": "台灯", "skus": [{
        "id": "s", "product_dimensions": dict(length_cm=80, width_cm=30, height_cm=15),
    }]}
    rows = collected_skus(source)
    rows[0].update(package_mode="independent", packaging_profile="fragile")
    source["skus"][0].update(
        package_dimensions_origin="supplier", package_dimensions=dict(length_cm=40, width_cm=25, height_cm=8),
    )
    row, = merge_collected_skus(rows, source)
    assert (row["package_mode"], row["packaging_profile"]) == ("independent", "fragile")
    assert row["package_dimensions"]["height_cm"] == "8"
    assert package_field_state(row, "height_cm") == "supplier"


def test_mode_switch_preserves_non_derived_edges_and_uses_the_selected_weight_template():
    product = normalize_product_model({"product_id": "p", "sku_items": [{
        "id": "s", "packaging_profile": "fragile",
        "product_dimensions": dict(length_cm=135, width_cm=40, height_cm=30, weight_kg=2),
        "package_dimensions": dict(length_cm=50, width_cm=35, height_cm=15),
        "package_estimates": {
            "width_cm": dict(low=33, suggested=35, high=37, origin="ai", basis="装箱图"),
            "height_cm": dict(low=15, suggested=15, high=19, origin="supplier", basis="件重尺"),
        },
    }]})
    row = product["sku_items"][0]
    for mode, weight in (("independent", "2.5"), ("manual", ""), ("derived", "2.5")):
        row["package_mode"] = mode
        derive_package_estimates(product)
        assert row["package_dimensions"] == dict(length_cm="50", width_cm="35", height_cm="15", weight_kg=weight)
        assert [package_field_state(row, k) for k in ("length_cm", "width_cm", "height_cm")] == [
            "measured", "ai", "supplier",
        ]
