"""SKU 原图、同款推断与包装逐项复核的回归用例。"""
import asyncio
from copy import deepcopy
from decimal import Decimal
import json

import pytest
from pydantic_ai.models.function import FunctionModel

from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.product_model.dimension_checks import package_warnings
from erp_web.product_model.package_facts import (
    can_allocate_product_dimensions_to_skus, dimension_group_key, supplier_declared_package_estimates,
)
from erp_web.runtime_units.image_capabilities import ImageCapabilityScope, product_image_read
from erp_web.runtime_units.package_estimate_capabilities import (
    CONFIRM, PackageEstimateScope, _prepare_review, draft_package_estimates_confirm,
    draft_package_estimates_preview, draft_package_estimates_propose,
)
from erp_web.runtime_units.product_write_capabilities import ProductWriteCapabilityScope, product_sku_facts_update
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.image_capabilities import ProductImageReadRequest
from erp_web.schemas.package_estimates import (
    PackageEstimatesConfirmRequest, PackageEstimatesProposeRequest, PackageFreightPreviewRequest,
)
from erp_web.schemas.product_facts import ProductSkuFactsUpdateRequest
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.tool_approval import approval_binding_digest
from tests.ai_code_mode_helpers import business_returns, discovering_tools, python_call
from tests.test_draft_edit_capabilities import seed_draft
from tests.test_native_agent_integration import body, service


def _row(name):
    return {"name": name, "options": {"颜色": name}}


def _setup():
    app, draft_id = seed_draft()
    product = app.db.load_product_model(app.products.draft_record(draft_id)["product_id"])
    for index, color in enumerate(("绿色", "深红", "蓝色", "橙色", "白色")):
        row = product["sku_items"][index]
        name = ("6寸树纹碗" if index < 4 else "6寸直身碗") + "-" + color
        row.update(_row(name), image_asset_id=f"img_{index}", package_mode="manual")
    base = product["source"]["image_pool"][0]
    product["source"]["image_pool"] = [
        {**base, "id": f"img_{i}", "url": f"https://example.com/{i}.jpg"} for i in range(5)
    ]
    return app, draft_id, app.products.save_product(product)


def _change(n, dims, ref=None):
    origin = {"kind": "image", "asset_id": f"img_{n}"} if ref is None else {"kind": "group", "source_sku_id": f"sku-{ref}"}
    return dict(sku_id=f"sku-{n}", product_dimensions=dims, dimension_source=origin,
                product_dimension_basis="本款规格图" if ref is None else "同尺寸不同花色，引用代表图")


def _payload(product, *changes):
    return dict(product_id=product["product_id"], expected_updated_at=product["updated_at"], changes=list(changes))


def test_color_option_is_not_an_unconditional_dimension_group():
    green, red = _row("6寸树纹碗-绿色"), _row("6寸树纹碗-深红")
    assert can_allocate_product_dimensions_to_skus([green, red])
    for name in ("6寸直身碗-绿色", "4.8寸树纹碗-绿色", "6寸树纹碗两件套-深红"):
        assert not can_allocate_product_dimensions_to_skus([green, _row(name)])
    assert dimension_group_key(green) != dimension_group_key({**red, "options": {"颜色": "深红", "件数": "2"}})
    assert dimension_group_key({"bundle_components": [{"sku_id": "sku-0", "quantity": 2}]}) is None


def test_measurement_from_bound_photo_preserves_variant_identity():
    """同款近似色名不改变实际 SKU，写入的只有原图可证实的尺寸。"""
    app, _, product = _setup()
    before = product["sku_items"][1]
    change = _change(1, {"length_cm": 16})
    change["product_dimension_basis"] = "红色树纹碗原图标注 16 cm"
    app.products.update_product_sku_facts(
        _payload(product, change), image_readings={"img_1": {"length_cm": {Decimal("16")}}},
    )
    rows = app.db.load_product_model(product["product_id"])["sku_items"]
    assert float(rows[1]["product_dimensions"]["length_cm"]) == 16
    for key in ("name", "options", "image_asset_id"):
        assert rows[1][key] == before[key]
    assert rows[0]["product_dimensions"] == product["sku_items"][0]["product_dimensions"]


def test_body_details_preserve_photo_provenance_without_changing_shipping():
    app, _, product = _setup()
    dims = {"diameter_cm": 16, "depth_cm": 7.5, "thickness_cm": 0.3}
    app.products.update_product_sku_facts(
        _payload(product, _change(0, dims), _change(1, dims, 0)),
        image_readings={"img_0": {key: {Decimal(str(v))} for key, v in dims.items()}},
    )
    saved = app.db.load_product_model(product["product_id"])
    for index, origin in enumerate(("image", "group")):
        row = saved["sku_items"][index]
        assert row["package_dimensions"] == product["sku_items"][index]["package_dimensions"]
        for key, value in dims.items():
            assert float(row["product_dimensions"][key]) == value
            assert row["product_dimension_sources"][key]["kind"] == origin


def test_direct_and_grouped_evidence_roundtrip_and_partial_edit():
    app, _, product = _setup()
    dims = {"length_cm": 16, "height_cm": 7.5}
    app.products.update_product_sku_facts(
        _payload(product, _change(1, dims, 0), _change(0, dims)),
        image_readings={"img_0": {"length_cm": {Decimal("16")}, "height_cm": {Decimal("7.5")}}},
    )
    old = app.db.load_product_model(product["product_id"])
    green, red = old["sku_items"][:2]
    assert green["product_dimension_sources"]["length_cm"]["kind"] == "image"
    assert red["product_dimension_sources"]["length_cm"] == {
        "kind": "group", "asset_id": "img_0", "source_sku_id": "sku-0", "value": 16,
        "basis": "同尺寸不同花色，引用代表图",
    }
    with pytest.raises(ValueError, match="不能转引"):
        app.products.update_product_sku_facts(_payload(old, _change(2, dims, 1)))
    with pytest.raises(ValueError, match="不能按同一规格"):
        app.products.update_product_sku_facts(_payload(old, _change(4, dims, 0)))
    with pytest.raises(ValueError, match="关联不符"):
        app.products.update_product_sku_facts(_payload(old, {**_change(2, dims), "sku_id": "sku-1"}))
    app.products.update_product_sku_facts(
        _payload(old, _change(1, {"weight_kg": 0.26})), image_readings={"img_1": {"weight_kg": {Decimal("0.26")}}},
    )
    current = app.db.load_product_model(product["product_id"])
    red = current["sku_items"][1]
    assert red["product_dimension_sources"]["weight_kg"]["kind"] == "image"
    red["product_dimensions"]["height_cm"] = "8"
    red.pop("product_dimension_sources")
    app.products.save_product_profile(current)
    saved = app.db.load_product_model(product["product_id"])["sku_items"][1]
    assert set(saved["product_dimension_sources"]) == {"length_cm", "weight_kg"}


def test_group_conflicts_are_atomic_and_field_specific():
    app, _, product = _setup()
    green = _change(0, {"length_cm": 16, "weight_kg": 0.5})
    red = _change(1, {"length_cm": 16, "weight_kg": 0.26})
    blue = _change(2, {"weight_kg": 0.5}, 0)
    readings = {
        "img_0": {"length_cm": {Decimal("16")}, "weight_kg": {Decimal("0.5")}},
        "img_1": {"length_cm": {Decimal("16")}, "weight_kg": {Decimal("0.26")}},
    }
    with pytest.raises(ValueError, match="weight_kg.*冲突"):
        app.products.update_product_sku_facts(_payload(product, blue, green, red), image_readings=readings)
    assert app.db.load_product_model(product["product_id"])["updated_at"] == product["updated_at"]
    app.products.update_product_sku_facts(_payload(product, green, red, _change(2, {"length_cm": 16}, 0)), image_readings=readings)
    current = app.db.load_product_model(product["product_id"])
    assert not current["sku_items"][2]["product_dimensions"]["weight_kg"]
    with pytest.raises(ValueError, match="weight_kg.*冲突"):
        app.products.update_product_sku_facts(_payload(current, blue))


def test_only_successful_single_image_reads_are_evidence(monkeypatch):
    app, _, product = _setup()
    pid = product["product_id"]
    config = {"ai_models": [{"id": "vision", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "vision"}}}
    images = ImageCapabilityScope(context=app, chat_config=config)
    writes = ProductWriteCapabilityScope(products=app.products, sku_readings=images.sku_readings)
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "one"})
    other = AiExecutionContext.create(budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "two"})
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._read_pool_image_bytes", lambda *a, **kw: (b"sku", "image/png"))
    answers = iter(['净重500g\nSKU_BODY={"weight_kg":0.5}', '净重260g\nSKU_BODY={"weight_kg":0.26}'])
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model", lambda **kw: next(answers))
    product_image_read(ProductImageReadRequest(product_id=pid), images, run)
    change = _change(0, {"weight_kg": 0.5})
    request = ProductSkuFactsUpdateRequest.model_validate(_payload(product, change))
    with pytest.raises(BusinessCapabilityError, match="尚未"):
        product_sku_facts_update(request, writes, run)
    for index in (0, 1):
        product_image_read(ProductImageReadRequest(product_id=pid, asset_id=f"img_{index}", question="本体净重"), images, run)
    assert not images.sku_readings.snapshot(other, pid)
    assert images.sku_readings.snapshot(run, pid)["img_1"]["weight_kg"] == {Decimal("0.26")}
    grouped = _change(2, {"weight_kg": 0.5}, 0)
    with pytest.raises(BusinessCapabilityError, match="冲突"):
        product_sku_facts_update(ProductSkuFactsUpdateRequest.model_validate(_payload(product, change, grouped)), writes, run)
    with pytest.raises(BusinessCapabilityError, match="冲突"):
        product_sku_facts_update(ProductSkuFactsUpdateRequest.model_validate(_payload(product, _change(1, {"weight_kg": 0.5}))), writes, run)
    with pytest.raises(BusinessCapabilityError, match="未返回明确"):
        product_sku_facts_update(ProductSkuFactsUpdateRequest.model_validate(_payload(product, _change(1, {"length_cm": 16}))), writes, run)
    with pytest.raises(BusinessCapabilityError, match="dimension_source"):
        product_sku_facts_update(ProductSkuFactsUpdateRequest.model_validate(_payload(product, {
            "sku_id": "sku-0", "product_dimensions": {"weight_kg": 0.5},
        })), writes, run)
    assert product_sku_facts_update(request, writes, run).changed_count == 1


def test_code_mode_shares_the_single_image_receipt_with_sku_write(tmp_path, monkeypatch):
    app, draft_id, product = _setup()
    config = {"ai_models": [{"id": "vision", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "vision"}}}
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._read_pool_image_bytes", lambda *a, **kw: (b"sku", "image/png"))
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model",
                        lambda **kw: '净重 500 克\nSKU_BODY={"weight_kg":0.5}')
    image_args = dict(product_id=product["product_id"], asset_id="img_0", question="本款净重")
    dims = {"weight_kg": 0.5}
    write_args = _payload(product, _change(1, dims, 0), _change(0, dims))
    calls = []

    @discovering_tools("product_image_read", "product_sku_facts_update")
    async def model(messages, info):
        calls[:] = business_returns(messages)
        if not calls:
            yield {0: python_call(name="product_image_read", json_args=json.dumps(image_args), tool_call_id="read-0")}
        elif len(calls) == 1:
            yield {0: python_call(name="product_sku_facts_update", json_args=json.dumps(write_args), tool_call_id="write-0")}
        else:
            yield "已核对本款标注和同组推断。"

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app, chat_config=config))
    asyncio.run(ui.prepare_run(body("核对 SKU 原图并写入本体净重", target_draft_ids=[draft_id])).stream(lambda _: None))
    assert len(calls) == 2 and calls[-1].content.get("changed_count") == 2, calls
    saved = app.db.load_product_model(product["product_id"])
    assert saved["sku_items"][1]["product_dimension_sources"]["weight_kg"]["kind"] == "group"


def _package_setup():
    app, draft_id, product = _setup()
    row = product["sku_items"][0]
    row["product_dimensions"] = {"length_cm": "12.5", "width_cm": "12.5", "height_cm": "6", "weight_kg": "0.3"}
    dims, estimates, _ = supplier_declared_package_estimates(
        {"length_cm": 11, "width_cm": 11, "height_cm": 7, "weight_kg": 0.6},
    )
    row.update(package_dimensions=dims, package_estimates=estimates)
    row["source_snapshot"] = deepcopy({"package_dimensions": dims, "package_estimates": estimates})
    saved = app.products.save_product(product)
    scope = PackageEstimateScope(app.products, app.tariffs.load, proposals=app.pricing_cache.package_proposals)
    args = {"draft_id": draft_id, "expected_product_updated_at": saved["updated_at"]}
    return app, saved, scope, args


def test_rotation_folding_and_gross_weight_are_checked_independently():
    row = {"product_dimensions": dict(length_cm=12, width_cm=6, height_cm=8, weight_kg=0.3),
           "package_dimensions": dict(length_cm=8, width_cm=12, height_cm=6, weight_kg=0.3)}
    assert package_warnings({}, row) == []
    row.update(packaging_profile="soft_bag")
    row["package_dimensions"].update(height_cm=4, weight_kg=0.2)
    warnings = package_warnings({}, row)
    assert len(warnings) == 2 and "压缩" in warnings[1] and "小于商品净重" in warnings[0]
    dims, estimates, _ = supplier_declared_package_estimates(
        dict(length_cm=15, width_cm=11, height_cm=9, weight_kg=0.2), row["product_dimensions"],
    )
    assert not dims["weight_kg"] and set(estimates) == {"length_cm", "width_cm", "height_cm"}


def test_package_comparison_is_conditional_on_shipping_assembled():
    row = {"product_dimensions": dict(length_cm=40, width_cm=28, height_cm=35),
           "package_dimensions": dict(length_cm=45, width_cm=38, height_cm=8)}
    warning, = package_warnings({}, row)
    assert "若按本体原形整装发货" in warning and "8 cm" in warning and "28 cm" in warning
    assert package_warnings({"source": {"attributes": {"装箱方式": "散件发货"}}}, row) == [warning]
    assert not package_warnings({}, {**row, "package_mode": "independent"})


def test_package_warnings_reach_preview_review_and_do_not_change_original():
    app, product, scope, args = _package_setup()
    original = app.db.load_product_model(product["product_id"])
    warnings = draft_package_estimates_preview(PackageFreightPreviewRequest(**args, sku_ids=["sku-0"]), scope).package_warnings
    assert len(warnings["sku-0"]) == 2
    item = {"sku_id": "sku-0", "basis": "使用泡沫盒", "allow_overwrite": True, "dimensions": {
        "length_cm": {"low": 15, "suggested": 16.5, "high": 17},
        "weight_kg": {"low": 0.34, "suggested": 0.42, "high": 0.56},
    }}
    trial = draft_package_estimates_preview(PackageFreightPreviewRequest(**args, estimates=[item]), scope)
    assert trial.tier_verdicts and {v.sku_id for v in trial.tier_verdicts} == {"sku-0"}
    assert app.db.load_product_model(product["product_id"]) == original
    with pytest.raises(BusinessCapabilityError, match="替换依据"):
        draft_package_estimates_propose(PackageEstimatesProposeRequest(**args, require_full_coverage=False, estimates=[item]), scope)
    item["overwrite_reasons"] = {"length_cm": "原申报长小于碗直径", "weight_kg": "净重300g加泡沫盒及外箱约120g"}
    preview = draft_package_estimates_preview(PackageFreightPreviewRequest(**args, estimates=[item]), scope)
    proposal = draft_package_estimates_propose(PackageEstimatesProposeRequest(**args, require_full_coverage=False, estimates=[item]), scope)
    assert preview.package_warnings == proposal.package_warnings
    warnings = proposal.package_warnings["sku-0"]
    assert any("申报毛重 0.6 kg" in msg for msg in warnings)
    assert any("申报长 11 cm" in msg for msg in warnings)
    assert any("包装宽" in msg for msg in warnings)
    review = _prepare_review(PackageEstimatesConfirmRequest(proposal_id=proposal.proposal_id), scope)
    group = review.canonical_payload["review"]["groups"][0]
    assert group["items"][0]["package_warnings"] == warnings
    assert group["overwrite_reasons"] == item["overwrite_reasons"]
    assert app.db.load_product_model(product["product_id"]) == original
    execution = AiExecutionContext.create(
        timeout_seconds=60, budget_profile="test", approval_revision=1,
        approval_digest=approval_binding_digest(
            snapshot=review, capability_name=CONFIRM, capability_version="2",
            tool_call_id="confirm", operation_key="update", approval_revision=1,
        ),
        business_scope={"tool_call_id": "confirm"}, idempotency_context={"operation_key": "update"},
    )
    receipt = draft_package_estimates_confirm(PackageEstimatesConfirmRequest(proposal_id=proposal.proposal_id), scope, execution)
    assert receipt.package_warnings == proposal.package_warnings
    saved = app.db.load_product_model(product["product_id"])["sku_items"][0]
    assert saved["package_dimensions"]["width_cm"] == "11"
    assert saved["package_estimates"]["width_cm"]["origin"] == "supplier"
    assert "泡沫盒及外箱" in saved["package_estimates"]["weight_kg"]["basis"]
    assert "碗直径" not in saved["package_estimates"]["weight_kg"]["basis"]
    assert "碗直径" in saved["package_estimates"]["length_cm"]["basis"]
    assert saved["source_snapshot"] == original["sku_items"][0]["source_snapshot"]


def test_shared_estimate_cannot_mask_known_net_weight_conflict():
    app, draft_id, product = _setup()
    for index, weight in enumerate(("0.5", "0.26")):
        product["sku_items"][index]["product_dimensions"] = {"length_cm": "16", "weight_kg": weight}
    saved = app.products.save_product(product)
    group = dict(label="同款碗", sku_ids=["sku-0", "sku-1"], basis="同款泡沫盒",
                 dimensions={"weight_kg": {"low": 0.55, "suggested": 0.6, "high": 0.7}})
    scope = PackageEstimateScope(app.products, app.tariffs.load)
    args = dict(draft_id=draft_id, expected_product_updated_at=saved["updated_at"], require_full_coverage=False)
    with pytest.raises(BusinessCapabilityError, match="weight_kg"):
        draft_package_estimates_propose(PackageEstimatesProposeRequest(**args, groups=[group]), scope)
    group["dimensions"] = {"length_cm": {"low": 18, "suggested": 19, "high": 20}}
    result = draft_package_estimates_propose(PackageEstimatesProposeRequest(**args, groups=[group]), scope)
    assert result.sku_count == 2


def test_underweight_rejected_without_blocking_unrelated_repairs():
    app, product, scope, args = _package_setup()
    item = {"sku_id": "sku-0", "basis": "含包材", "allow_overwrite": True,
            "dimensions": {"weight_kg": {"low": 0.2, "suggested": 0.4, "high": 0.5}}}
    with pytest.raises(BusinessCapabilityError, match="小于商品净重"):
        draft_package_estimates_preview(PackageFreightPreviewRequest(**args, estimates=[item]), scope)
    with pytest.raises(BusinessCapabilityError, match="小于商品净重"):
        draft_package_estimates_propose(PackageEstimatesProposeRequest(**args, require_full_coverage=False, estimates=[item]), scope)
    item["dimensions"]["weight_kg"]["low"] = 0.3
    with pytest.raises(BusinessCapabilityError, match="计入包材"):
        draft_package_estimates_preview(PackageFreightPreviewRequest(**args, estimates=[item]), scope)
    with pytest.raises(BusinessCapabilityError, match="计入包材"):
        draft_package_estimates_propose(PackageEstimatesProposeRequest(**args, require_full_coverage=False, estimates=[item]), scope)
    with pytest.raises(ValueError, match="小于商品净重"):
        app.products.update_product_sku_facts(_payload(product, {"sku_id": "sku-0", "package_dimensions": {"weight_kg": 0.2}}))
    result = app.products.update_product_sku_facts(_payload(product, {"sku_id": "sku-0", "product_dimensions": {"weight_kg": 0.7}}))
    assert any("小于商品净重" in msg for msg in result["package_warnings"]["sku-0"])
    with pytest.raises(ValueError, match="小于商品净重"):
        app.products.confirm_sku_package_measured({**args, "product_id": product["product_id"], "sku_ids": ["sku-0"],
                                                   "expected_updated_at": result["updated_at"], "fields": ["weight_kg"]})
    current = app.db.load_product_model(product["product_id"])
    app.products.update_product_sku_facts(_payload(current, {"sku_id": "sku-0", "package_dimensions": {"width_cm": 16}}))
    updated = app.db.load_product_model(product["product_id"])["sku_items"][0]
    assert updated["package_dimensions"]["weight_kg"] == "0.6"
    assert updated["package_estimates"]["weight_kg"]["origin"] == "supplier"


def test_spec_sheet_reading_is_a_checked_reference_and_keeps_the_bound_image(monkeypatch):
    app, _, product = _setup()
    pid = product["product_id"]
    for row in product["sku_items"]:
        color = row["name"].split("-")[-1]
        row.update(_row("落地灯-" + color), product_dimensions={}, package_dimensions={}, package_mode="derived")
    original = product["source"]["image_pool"][0]
    product["source"]["image_pool"].append({
        **original, "id": "spec", "usage": "detail", "origin": "source", "url": "https://example.com/spec.jpg",
    })
    saved = app.products.save_product(product)
    generation = {"reasoning": {"mode": "enabled", "effort": "xhigh"}}
    config = {"ai_models": [{"id": "vision", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "vision", "generation": generation}}}
    scope = ImageCapabilityScope(context=app, chat_config=config)
    writes = ProductWriteCapabilityScope(products=app.products, sku_readings=scope.sku_readings)
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "spec"})
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._read_pool_image_bytes", lambda *a, **kw: (b"sku", "image/png"))

    def read(**kwargs):
        assert "SKU_BODY" in kwargs["instructions"]
        assert kwargs["generation_settings"]["reasoning"]["effort"] == "low"
        assert "PACKING=" not in kwargs["instructions"] and "装箱布局" in kwargs["instructions"]
        return '灯杆分段平放入盒\n组装尺寸 40×30×135cm\nSKU_BODY={"length_cm":40,"width_cm":30,"height_cm":135}'

    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model", read)
    change = {
        **_change(0, dict(length_cm=40, width_cm=30, height_cm=135)),
        "dimension_source": {"kind": "image", "asset_id": "spec"},
        "product_dimension_basis": "落地灯组装外形，灯杆分段发货", "package_mode": "independent",
    }

    def write(item):
        return product_sku_facts_update(ProductSkuFactsUpdateRequest.model_validate(_payload(saved, item)), writes, run)

    with pytest.raises(BusinessCapabilityError, match="尚未"):
        write(change)
    product_image_read(ProductImageReadRequest(product_id=pid, asset_id="spec"), scope, run)
    assert generation["reasoning"]["effort"] == "xhigh"
    with pytest.raises(BusinessCapabilityError, match="冲突"):
        write({**change, "product_dimensions": {"height_cm": 13.5}})
    with pytest.raises(BusinessCapabilityError, match="未返回明确"):
        write({**change, "product_dimensions": {"weight_kg": 2}})
    # 读图只提供依据。计算方式由主对话显式提交。
    assembled = {k: v for k, v in change.items() if k != "package_mode"}
    auto = write(assembled)
    assert auto.derived_packages["sku-0"].package_mode == "derived"
    saved = app.db.load_product_model(pid)
    result = write(change)
    assert not result.derived_packages and "独立估算" in result.package_warnings["sku-0"][0]
    row = app.db.load_product_model(pid)["sku_items"][0]
    assert row["image_asset_id"] == "img_0"
    assert row["package_mode"] == "independent"
    assert float(row["product_dimensions"]["height_cm"]) == 135
    assert not row["package_dimensions"]["height_cm"]
    assert all(v["kind"] == "reference" and v["asset_id"] == "spec" for v in row["product_dimension_sources"].values())


def test_shared_spec_sheet_rejects_conflicts_and_foreign_or_processed_images():
    from erp_web.product_model.dimension_checks import dimension_source_updates, product_spec_assets
    from erp_web.schemas.product_facts import ProductSkuFactsChange

    row = {**_row("蓝色"), "id": "sku-0", "image_asset_id": "main", "product_dimensions": {}}
    spec = dict(id="data", usage="size", origin="1688")
    product = {"sku_items": [row], "source": {"image_pool": [
        spec, {**spec, "id": "main"}, {**spec, "id": "processed", "derived_from_id": "main"},
        {**spec, "id": "ai", "origin": "ai_generated"}, {**spec, "id": "missing", "status": "failed"},
    ]}}
    ids = product_spec_assets(product)
    assert ids == {"data"}
    change = ProductSkuFactsChange.model_validate({
        **_change(0, {"length_cm": 32}), "dimension_source": {"kind": "image", "asset_id": "data"},
    })
    readings = {"data": {"length_cm": {Decimal(32)}}}
    ocr = {"sku-0": {"status": "ready", "asset_id": "main", "candidates": {"length_cm": 24}}}
    with pytest.raises(ValueError, match="OCR 候选"):
        dimension_source_updates({"sku-0": row}, [change], readings, ocr, spec_assets=ids)
    product["sku_items"].append({**_row("另一规格"), "active": False, "options": {"型号": "加长"}})
    assert not product_spec_assets(product)
    with pytest.raises(ValueError, match="关联不符"):
        dimension_source_updates({"sku-0": row}, [change], readings, spec_assets=product_spec_assets(product))


@pytest.mark.parametrize("weight_source", ["", "comparison", "load_capacity", "product_label", "scale_readout"])
def test_detail_weight_requires_direct_evidence_and_cannot_replace_existing_data(weight_source):
    from erp_web.product_model.dimension_checks import dimension_source_updates
    from erp_web.runtime_units.sku_image_readings import SkuImageReadings
    from erp_web.schemas.product_facts import ProductSkuFactsChange

    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "scale"})
    evidence = SkuImageReadings()
    fields = {"height_cm": 32, "weight_kg": 2}
    if weight_source:
        fields["weight_source"] = weight_source
    evidence.record(run, "rack", "detail", "SKU_BODY=" + json.dumps(fields), spec_image=True)
    readings = evidence.snapshot(run, "rack")
    assert readings["detail"]["height_cm"] == {Decimal(32)}
    if weight_source not in ("product_label", "scale_readout"):
        assert "weight_kg" not in readings["detail"]
        return
    assert readings["detail"]["weight_kg"] == {Decimal(2)}
    row = {"id": "sku-0", "image_asset_id": "bound", "product_dimensions": {"weight_kg": "2.5"}}
    change = ProductSkuFactsChange.model_validate({
        **_change(0, {"weight_kg": 2}), "dimension_source": {"kind": "image", "asset_id": "detail"},
    })
    with pytest.raises(ValueError, match="详情图不能直接覆盖"):
        dimension_source_updates({"sku-0": row}, [change], readings, spec_assets={"detail"})
    row["product_dimensions"].clear()
    update = dimension_source_updates({"sku-0": row}, [change], readings, spec_assets={"detail"})
    assert update["sku-0"]["weight_kg"]["value"] == 2


def test_independent_mode_keeps_weight_and_only_clears_edges_derived_from_assembled_size():
    from erp_web.product_model.package_facts import derive_package_estimates, sku_missing_unresolvable_package

    row = {"id": "table", "name": "可拆卸餐桌", "product_dimensions": {
        "length_cm": "85", "width_cm": "60", "height_cm": "75", "weight_kg": "8",
    }, "package_dimensions": {"length_cm": "92"}}
    product = {"sku_items": [row]}
    derive_package_estimates(product)
    assert row["package_estimates"]["height_cm"]["origin"] == "derived"
    row["package_mode"] = "independent"
    derive_package_estimates(product)
    assert row["package_dimensions"]["length_cm"] == "92"
    assert not row["package_dimensions"]["height_cm"]
    assert set(row["package_estimates"]) == {"weight_kg"}
    assert sku_missing_unresolvable_package(product, row)
    row["package_dimensions"].update(width_cm="68", height_cm="12")
    assert not package_warnings(product, row)
    assert not sku_missing_unresolvable_package(product, row)
    row["package_dimensions"]["weight_kg"] = "7"
    row.pop("package_estimates")
    assert "小于商品净重" in package_warnings(product, row)[0]
    row["package_mode"] = "derived"
    assert any("小于本体" in msg for msg in package_warnings(product, row))


def test_supplier_body_comparison_uses_only_explicit_sku_mode():
    from erp_web.product_model.sku_model import collected_skus

    source = {"title": "可折叠收纳架", "attributes": {"可折叠": "是"}, "skus": [{
        "id": "s", "name": "三层", "product_dimensions": dict(length_cm=60, width_cm=40, height_cm=80),
        "package_dimensions_origin": "supplier", "package_dimensions": dict(length_cm=85, width_cm=65, height_cm=12),
    }]}
    assert not collected_skus(source)[0]["package_dimensions"]["height_cm"]
    source["attributes"]["包装方式"] = "折叠发货"
    assert not collected_skus(source)[0]["package_dimensions"]["height_cm"]
    source["skus"][0]["package_mode"] = "independent"
    sku = collected_skus(source)[0]
    assert sku["package_dimensions"]["height_cm"] == "12"
    assert sku["package_estimates"]["height_cm"]["origin"] == "supplier"
    assert not package_warnings({"source": source}, sku)


@pytest.mark.parametrize("nested", [False, True], ids=["direct", "python"])
@pytest.mark.parametrize("package_only", [False, True], ids=["body", "package"])
def test_reply_reuses_verified_photo_after_rebuilding_toolset(monkeypatch, nested, package_only):
    """跨请求重建工具，保留原生消息，用户答复后只写一次，不再次请求视觉模型。"""
    from hashlib import sha256

    from pydantic_ai.models.function import DeltaToolCall

    app, draft_id, product = _setup()
    raw = b"original"
    product["source"]["image_pool"][0]["content_sha256"] = sha256(raw).hexdigest()
    product = app.products.save_product(product)
    pid = product["product_id"]
    config = {"ai_models": [{"id": "vision", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "vision"}}}
    reads = []
    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._read_pool_image_bytes", lambda *a, **kw: (raw, "image/png"))

    def vision(**kwargs):
        reads.append(1)
        assert "SKU_PACKAGE" in kwargs["instructions"]
        return '本体高 32 厘米\nSKU_PACKAGE=410x260x9mm\nSKU_BODY={"height_cm":32}'

    monkeypatch.setattr("erp_web.runtime_units.image_capabilities._call_image_read_model", vision)
    read = python_call if nested else DeltaToolCall
    if package_only:
        save = read(name="product_sku_facts_update", json_args=json.dumps(_payload(
            product, {"sku_id": "sku-0", "package_image_asset_id": "img_0"},
        )), tool_call_id="save")
    elif nested:
        script = (
            "body: ProductDimensionsPatch = {'height_cm': 32}\n"
            "changes: list[ProductSkuFactsChange] = []\n"
            "changes.append({'sku_id':'sku-0', 'product_dimensions':body, 'product_dimension_basis':'本款规格图', "
            "'dimension_source':{'kind':'image','asset_id':'img_0'}})\n"
            f"await product_sku_facts_update(product_id={pid!r}, expected_updated_at={product['updated_at']!r}, "
            "changes=changes)"
        )
        save = DeltaToolCall(name="run_code", json_args=json.dumps({"code": script}), tool_call_id="save")
    else:
        save = DeltaToolCall(name="product_sku_facts_update",
                             json_args=json.dumps(_payload(product, _change(0, {"height_cm": 32}))), tool_call_id="save")
    steps = iter([
        read(name="product_image_read", json_args=json.dumps(dict(product_id=pid, asset_id="img_0")), tool_call_id="photo"),
        DeltaToolCall(name="request_user_input", json_args='{"title":"确认规格","question":"是否采用图示数据？"}',
                      tool_call_id="ask"),
        save,
    ])
    returns = []

    @discovering_tools("product_image_read", "product_sku_facts_update")
    async def model(messages, info):
        returns[:] = business_returns(messages)
        if step := next(steps, None):
            yield {0: step}
        else:
            yield "已完成。"

    def send(payload):
        tools = build_global_chat_toolset(app, chat_config=config)
        ui = service(app.paths.app_dir, FunctionModel(stream_function=model), tools)
        asyncio.run(ui.prepare_run(payload).stream(lambda _: None))

    send(body("先读图确认包装尺寸" if package_only else "先读图确认高度", target_draft_ids=[draft_id]))
    send(body("按识别结果填入", "reply", answer_to="ask", target_draft_ids=[draft_id]))
    assert reads == [1]
    assert returns[-1].content.get("changed_count") == 1, returns[-1]
    saved = app.db.load_product_model(pid)["sku_items"][0]
    if package_only:
        assert returns[-1].content["labeled_packages"]["sku-0"] == {
            "length_cm": 41, "width_cm": 26, "height_cm": 0.9,
        }
        assert saved["product_dimensions"] == product["sku_items"][0]["product_dimensions"]
        assert float(saved["package_dimensions"]["height_cm"]) == 0.9
        assert saved["package_estimates"]["height_cm"]["origin"] == "supplier"
        return
    assert float(saved["product_dimensions"]["height_cm"]) == 32
    assert saved["product_dimension_sources"]["height_cm"]["asset_id"] == "img_0"


def test_previous_photo_evidence_must_match_current_product_variant_and_bytes():
    from hashlib import sha256

    from erp_web.runtime_units.sku_image_readings import SkuImageReadings, image_evidence_key
    from erp_web.schemas.image_capabilities import ProductImageReadResult

    _, _, product = _setup()
    pid = product["product_id"]
    item = product["source"]["image_pool"][0]
    item["content_sha256"] = sha256(b"original").hexdigest()
    key = image_evidence_key(product, item, data=b"original")
    assert key and not image_evidence_key(product, item, data=b"changed")
    receipt = ProductImageReadResult.model_validate({
        "product_id": pid, "images": [dict(asset_id="img_0", usage=item["usage"], is_main=False, sku="sku-0")],
        "content": 'PACKING=flat_pack\nSKU_PACKAGE=305×210×8mm\nSKU_BODY={"length_cm":40}', "scanned_asset_ids": ["img_0"], "evidence_key": key,
    })
    session = SkuImageReadings(history=lambda cid: [receipt] if cid == "a" else [])

    def verify(current, conversation="a"):
        run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60,
                                        business_scope={"conversation_id": conversation})
        request = ProductSkuFactsUpdateRequest.model_validate(_payload(current, _change(0, {"length_cm": 40})))
        return session.for_write(run, request, lambda _: current)

    assert verify(product, "b") == ({}, {})
    assert verify({**product, "product_id": "other"}) == ({}, {})
    assert verify(product) == ({"img_0": {"length_cm": {Decimal(40)}}}, {"img_0": "305×210×8mm"})
    assert verify({**product, "updated_at": "new"}) == ({"img_0": {"length_cm": {Decimal(40)}}}, {"img_0": "305×210×8mm"})
    for patch in ({"name": "加长款"}, {"options": {"尺码": "大"}}, {"image_asset_id": "img_1"}):
        changed = deepcopy(product)
        changed["sku_items"][0].update(patch)
        assert verify(changed) == ({}, {})
    for patch in ({"content_sha256": ""}, {"content_sha256": sha256(b"new").hexdigest()},
                  {"origin": "ai_generated"}, {"derived_from_id": "another"}, {"status": "failed"}):
        changed = deepcopy(product)
        changed["source"]["image_pool"][0].update(patch)
        assert verify(changed) == ({}, {})


def test_explicit_package_correction_skips_photo_history():
    from erp_web.runtime_units.sku_image_readings import SkuImageReadings

    def unexpected_read(_):
        pytest.fail("只更正包装边长时不应读取历史或重新加载商品取证")

    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "c"})
    request = ProductSkuFactsUpdateRequest.model_validate({
        "product_id": "p", "expected_updated_at": "v2",
        "changes": [{"sku_id": "sku", "package_dimensions": {"height_cm": 8}}],
    })
    assert SkuImageReadings(history=unexpected_read).for_write(run, request, unexpected_read) == ({}, {})


@pytest.mark.parametrize(("label", "expected"), [
    ("305×210×8mm", (30.5, 21, 0.8)),
    ("31 x 24 x 10 cm", (31, 24, 10)),
    ("350毫米 * 215毫米 * 10毫米", (35, 21.5, 1)),
])
def test_single_package_label_replaces_derived_edges_as_one_source(label, expected):
    from erp_web.runtime_units.sku_image_readings import SkuImageReadings

    app, _, product = _setup()
    row = product["sku_items"][0]
    row.update(package_mode="derived", product_dimensions={"length_cm": "22", "width_cm": "16", "height_cm": "40"},
               package_dimensions={"weight_kg": "2"}, package_estimates={})
    saved = app.products.save_product(product)
    before = saved["sku_items"][0]
    assert before["package_estimates"]["height_cm"]["origin"] == "derived"
    evidence = SkuImageReadings()
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60)
    scope = ProductWriteCapabilityScope(products=app.products, sku_readings=evidence)
    evidence.record(run, saved["product_id"], "img_0", f"SKU_PACKAGE={label}")
    change = {"sku_id": row["id"], "package_image_asset_id": "img_0"}
    result = product_sku_facts_update(ProductSkuFactsUpdateRequest.model_validate(_payload(saved, change)), scope, run)
    actual = app.db.load_product_model(saved["product_id"])["sku_items"][0]
    dims = dict(zip(("length_cm", "width_cm", "height_cm"), expected))
    assert result.labeled_packages == {row["id"]: dims}
    assert not result.derived_packages
    assert actual["product_dimensions"] == before["product_dimensions"]
    assert actual["package_dimensions"]["weight_kg"] == before["package_dimensions"]["weight_kg"]
    for k, value in dims.items():
        assert float(actual["package_dimensions"][k]) == value
        estimate = actual["package_estimates"][k]
        assert estimate["origin"] == "supplier"
        assert label in estimate["basis"] and "img_0" in estimate["basis"]


def test_package_label_requires_unambiguous_evidence_without_overwriting_measured_data():
    from erp_web.runtime_units.sku_image_readings import SkuImageReadings

    app, _, product = _setup()
    pid = product["product_id"]
    change = {"sku_id": "sku-0", "package_image_asset_id": "img_0"}
    with pytest.raises(ValueError, match="不同时手填"):
        ProductSkuFactsUpdateRequest.model_validate(_payload(product, {**change, "package_dimensions": {"height_cm": 2}}))
    for label in ("", "1x2x3", "1x2x0mm", "1x2cm", "1cm x 2 x 3mm", "3×4×5cm 或 2×3×4cm"):
        with pytest.raises(ValueError, match="SKU_PACKAGE"):
            app.products.update_product_sku_facts(_payload(product, change), package_labels={"img_0": label})
    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60)
    readings = SkuImageReadings()
    for label in ("28x16x3cm", "28x16x5cm"):
        readings.record(run, pid, "img_0", "SKU_PACKAGE=" + label)
    assert readings.package_labels(run, pid) == {}
    with pytest.raises(ValueError, match="关联不符"):
        app.products.update_product_sku_facts(_payload(product, {**change, "sku_id": "sku-1"}),
                                              package_labels={"img_0": "30×25×3cm"})
    app.products.update_product_sku_facts(_payload(product, {"sku_id": "sku-0", "package_dimensions": {"height_cm": 7}}))
    saved = app.db.load_product_model(pid)
    with pytest.raises(ValueError, match="冲突"):
        app.products.update_product_sku_facts(_payload(saved, change), package_labels={"img_0": "30×25×3cm"})
    assert app.db.load_product_model(pid)["sku_items"] == saved["sku_items"]


def test_repeated_package_readings_are_compared_by_whole_normalized_triplet():
    from erp_web.product_model.common import explicit_dimension_triplet
    from erp_web.runtime_units.sku_image_readings import SkuImageReadings

    run = AiExecutionContext.create(budget_profile="test", timeout_seconds=60)
    readings = SkuImageReadings()
    label = "330×260×8mm（第三边：8mm）"
    readings.record(run, "p", "img", f"SKU_PACKAGE={label}")
    assert readings.package_labels(run, "p") == {"img": label}
    readings.record(run, "p", "img", "SKU_PACKAGE=33 x 26 x 0.8 cm")
    assert readings.package_labels(run, "p") == {"img": "33 x 26 x 0.8 cm"}
    readings.record(run, "p", "img", "SKU_PACKAGE=33 x 26 x 8 cm")
    assert not readings.package_labels(run, "p")
    assert not explicit_dimension_triplet("330×260×8mm（第三边：8cm）")
    assert not explicit_dimension_triplet("330×260×8mm（整箱）")
    assert explicit_dimension_triplet("330×260×8mm (长: 33cm)")["length_cm"] == "33"
