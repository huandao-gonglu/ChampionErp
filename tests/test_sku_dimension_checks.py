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
        row.update(_row(name), image_asset_id=f"img_{index}", packaging_profile="manual")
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
