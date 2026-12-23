"""同类预检问题汇总后仍能定位每个 SKU，且不改变发布阻断。"""

from copy import deepcopy
from dataclasses import replace

import pytest

from erp_web.runtime_units import sku_publish_adapter
from erp_web.runtime_units.publish_context import PreparedPublishContext
from erp_web.runtime_units.publish_helpers import compact_precheck
from erp_web.schemas.category_definition import CategoryAttributeDefinition, CategoryDefinition
from tests.test_sku_workflow import ItemBoundary, context_for, product_fixture


def issue(field="attributes.10096", message="缺少必填属性：商品颜色", severity="error", next_action="填写 SKU 属性"):
    return {"code": "REQUIRED_ATTRIBUTE_MISSING", "field": field, "message": message, "severity": severity, "next_action": next_action}


@pytest.mark.parametrize("platform", ["ozon", "yandex", "mercadolibre"])
def test_repeated_precheck_issues_group_with_all_selected_skus(platform, monkeypatch):
    product = product_fixture()
    draft = product["drafts"].pop("ozon")
    product["drafts"][platform] = draft
    draft["target_sites"][0]["platform"] = platform
    fact_template, row_template = deepcopy(product["sku_items"][0]), deepcopy(draft["sku_items"][0])
    quote = row_template["pricing"]["targets"].pop("ozon:global")
    if platform == 'yandex':
        from tests.yandex_logistics_support import PLAN
        quote['calculation_basis']['shipping_evidence'] = {'fulfillment_plan': deepcopy(PLAN)}
    row_template["pricing"]["targets"][f"{platform}:global"] = quote
    product["sku_items"], draft["sku_items"] = [], []
    for index in range(30):
        product["sku_items"].append({**deepcopy(fact_template), "id": f"fact-{index}", "name": "同名规格"})
        draft["sku_items"].append({**deepcopy(row_template), "sku_id": f"fact-{index}", "sku": f"SELL-{index}", "selected": index < 29})
    draft["grouping"]["mode"] = "combined"
    definition = CategoryDefinition(platform=platform, category_id="test", required=(
        CategoryAttributeDefinition(id="10096", name="颜色", required=True, variation_role="variant"),
    ), optional=(
        CategoryAttributeDefinition(id="200" if platform == "yandex" else "group", name="Объединить на одной карточке"),
        CategoryAttributeDefinition(id="size", name="尺寸", variation_role="variant"),
    ))
    context = PreparedPublishContext(product=product, draft=draft, target=draft["target_sites"][0], platform=platform, category_definition=definition)
    leaf = ItemBoundary()
    leaf.platform = platform
    check = {"ok": False, "errors": [issue(), issue()], "warnings": [issue(message="属性待复核", severity="warning")]}
    original = deepcopy(check)
    monkeypatch.setattr(leaf, "validate_draft", lambda *_: check)

    result = sku_publish_adapter.SkuGroupPublishingAdapter(leaf).validate_draft(context, {"mercadolibre": {"listing_model": "user_products"}})

    assert result["ok"] is False
    assert len(result["errors"]) == 1
    assert len(result["warnings"]) == 1
    assert "sku_results" not in result
    expected = [f"fact-{index}" for index in range(29)]
    assert result["errors"][0]["affected_sku_ids"] == expected
    assert result["errors"][0]["field"] == "attributes.10096"
    assert "颜色" in result["errors"][0]["message"]
    related = result["errors"][0]["related_issues"]
    assert len(related) == 1
    assert related[0]["code"] == "SKU_VARIATION_ATTRIBUTES_EMPTY"
    assert "无需填满所有可选字段" in related[0]["message"]
    assert result["warnings"][0]["affected_sku_ids"] == expected
    assert check == original


def combination_context(required_id="color"):
    product = product_fixture()
    context = context_for(product)
    context.draft["grouping"]["mode"] = "combined"
    attributes = [
        CategoryAttributeDefinition(id="color", name="颜色", required=required_id == "color", variation_role="variant"),
        CategoryAttributeDefinition(id="brand", name="品牌", required=required_id == "brand"),
        CategoryAttributeDefinition(id="size", name="尺寸", variation_role="variant"),
        CategoryAttributeDefinition(id="group", name="Объединить на одной карточке"),
    ]
    return replace(context, category_definition=CategoryDefinition(
        platform="ozon", category_id="test",
        required=tuple(attr for attr in attributes if attr.required),
        optional=tuple(attr for attr in attributes if not attr.required),
    ))


def test_ozon_model_group_is_recognized_and_still_requires_real_variant_differences():
    context = combination_context()
    context = replace(context, category_definition=CategoryDefinition(
        platform="ozon", category_id="970581471", description_category_id="17027943",
        required=(CategoryAttributeDefinition(
            id="9048", name="Название модели (для объединения в одну карточку)", required=True,
        ),),
        optional=(CategoryAttributeDefinition(id="7251", name="Высота подъема, см", variation_role="variant"),),
    ))
    context.draft["attributes"] = {"9048": "Tesla Model 3 X S Y"}
    adapter = sku_publish_adapter.SkuGroupPublishingAdapter(ItemBoundary())

    missing = adapter.validate_draft(context, {})
    assert missing["grouping"]["attribute_id"] == "9048"
    assert [error["code"] for error in missing["errors"]] == ["SKU_VARIATION_ATTRIBUTES_EMPTY"]

    for index, row in enumerate(context.draft["sku_items"]):
        row["attributes_by_target"] = {"ozon:global": {"7251": str(index + 1)}}
    assert adapter.validate_draft(context, {})["ok"] is True
    envelope = adapter.build_payload(context, {})
    assert envelope["grouping"]["attribute_id"] == "9048"
    assert len(envelope["items"]) == 2


@pytest.mark.parametrize("case", ["共同属性缺失", "缺失范围不同", "没有必填项缺失"])
def test_unrelated_missing_attributes_do_not_hide_combination_error(case, monkeypatch):
    context = combination_context("brand" if case == "共同属性缺失" else "color")
    leaf = ItemBoundary()

    def validate(projected, _config):
        field = "attributes.brand" if case == "共同属性缺失" else "attributes.color"
        missing = case != "没有必填项缺失" and (case != "缺失范围不同" or projected.draft["sku_items"][0]["sku"] == "SELL-0")
        return {"ok": not missing, "errors": [issue(field=field, next_action="前往类目属性页补齐必填属性")] if missing else [], "warnings": []}

    monkeypatch.setattr(leaf, "validate_draft", validate)
    result = sku_publish_adapter.SkuGroupPublishingAdapter(leaf).validate_draft(context, {})

    assert result["ok"] is False
    assert len(result["errors"]) == (1 if case == "没有必填项缺失" else 2)
    assert result["errors"][-1]["code"] == "SKU_VARIATION_ATTRIBUTES_EMPTY"
    assert not any(item.get("related_issues") for item in result["errors"])
    if case == "共同属性缺失":
        assert "类目属性页" in result["errors"][0]["next_action"]


def test_filled_variants_still_require_distinct_combinations(monkeypatch):
    context = combination_context()
    leaf = ItemBoundary()

    def validate(projected, _config):
        missing = not projected.draft["attributes"].get("color")
        return {"ok": not missing, "errors": [issue(field="attributes.color", next_action="前往类目属性页补齐必填属性")] if missing else [], "warnings": []}

    monkeypatch.setattr(leaf, "validate_draft", validate)
    adapter = sku_publish_adapter.SkuGroupPublishingAdapter(leaf)
    missing = adapter.validate_draft(context, {})
    assert len(missing["errors"]) == 1
    assert "SKU → 属性 / 详情" in missing["errors"][0]["next_action"]
    assert "类目属性页" not in missing["errors"][0]["next_action"]
    with pytest.raises(ValueError, match="平台差异属性全部为空"):
        adapter.build_payload(context, {})

    for row in context.draft["sku_items"]:
        row["attributes_by_target"] = {"ozon:global": {"color": "红"}}
    duplicate = adapter.validate_draft(context, {})
    assert duplicate["ok"] is False
    assert duplicate["errors"][0]["code"] == "SKU_VARIATION_COMBINATION_DUPLICATE"
    assert not duplicate["errors"][0].get("related_issues")
    with pytest.raises(ValueError, match="平台属性组合相同"):
        adapter.build_payload(context, {})

    context.draft["sku_items"][1]["attributes_by_target"]["ozon:global"]["color"] = "蓝"
    passed = adapter.validate_draft(context, {})
    assert passed["ok"] is True
    assert passed["errors"] == []
    assert len(adapter.build_payload(context, {})["items"]) == 2


def test_duplicate_combinations_remain_independent_of_missing_required_variant(monkeypatch):
    context = combination_context()
    for row in context.draft["sku_items"]:
        row["attributes_by_target"] = {"ozon:global": {"size": "均码"}}
    leaf = ItemBoundary()
    monkeypatch.setattr(leaf, "validate_draft", lambda *_: {"ok": False, "errors": [issue(field="attributes.color")], "warnings": []})

    result = sku_publish_adapter.SkuGroupPublishingAdapter(leaf).validate_draft(context, {})

    assert [item["code"] for item in result["errors"]] == ["REQUIRED_ATTRIBUTE_MISSING", "SKU_VARIATION_COMBINATION_DUPLICATE"]
    assert not any(item.get("related_issues") for item in result["errors"])


def test_different_fields_reasons_and_actions_remain_separate(monkeypatch):
    product = product_fixture()
    leaf = ItemBoundary()
    variants = [issue(), issue(field="attributes.4295"), issue(message="颜色值不受支持"), issue(next_action="刷新类目后重新选择")]

    def validate(context, _config):
        return {"ok": False, "errors": variants if context.draft["sku_items"][0]["sku"] == "SELL-0" else [issue()], "warnings": []}

    monkeypatch.setattr(leaf, "validate_draft", validate)
    result = sku_publish_adapter.SkuGroupPublishingAdapter(leaf).validate_draft(context_for(product), {})

    assert len(result["errors"]) == 4
    assert [len(item["affected_sku_ids"]) for item in result["errors"]] == [2, 1, 1, 1]


def test_compacted_failure_reads_legacy_details_as_identities():
    first = {"sku_id": "first", "sku": "SELL-1", "name": "红色"}
    second = {"sku_id": "second", "sku": "SELL-2", "name": "蓝色"}
    related = {**issue(field="sku_items", message="组合属性为空"), "code": "SKU_VARIATION_ATTRIBUTES_EMPTY"}
    raw = {"ok": False, "errors": [{**issue(), "affected_skus": [first], "related_issues": [related]}, {**issue(), "affected_skus": [first, second], "related_issues": [related]}], "warnings": []}
    original = deepcopy(raw)

    result = compact_precheck(raw)

    assert result["errors"][0]["affected_sku_ids"] == ["first", "second"]
    assert result["errors"][0]["related_issues"] == [related]
    assert raw == original


def test_multi_sku_validation_reuses_definition_projections_and_isolates_sku_contexts(monkeypatch):
    from erp_web.runtime_units import publish_context as publish_context_mod
    from erp_web.runtime_units.publish_yandex import yandex_attribute_checks
    from erp_web.runtime_units.sku_publish_projection import grouping_contract, sku_context
    from tests.yandex_logistics_support import PLAN

    product = product_fixture()
    draft = product["drafts"].pop("ozon")
    product["drafts"]["yandex"] = draft
    draft["target_sites"][0]["platform"] = "yandex"
    fact_template, row_template = deepcopy(product["sku_items"][0]), deepcopy(draft["sku_items"][0])
    quote = row_template["pricing"]["targets"].pop("ozon:global")
    quote["calculation_basis"]["shipping_evidence"] = {"fulfillment_plan": deepcopy(PLAN)}
    row_template["pricing"]["targets"]["yandex:global"] = quote
    product["source"]["image_pool"] = [
        {"id": f"img-{idx}", "url": f"https://cdn.example.com/{idx}.jpg", "origin": "source", "selected": True}
        for idx in range(20)
    ]
    draft["images"] = [{"asset_id": "img-0", "role": "main", "order": 0}]
    product["sku_items"], draft["sku_items"] = [], []
    for index in range(40):
        product["sku_items"].append({
            **deepcopy(fact_template),
            "id": f"fact-{index}",
            "name": f"规格-{index}",
            "image_asset_id": f"img-{index % 20}",
        })
        draft["sku_items"].append({
            **deepcopy(row_template),
            "sku_id": f"fact-{index}",
            "sku": f"YDX-{index}",
            "selected": True,
            "attributes_by_target": {"yandex:global": {"10096": f"Color-{index}"}},
        })
    draft["grouping"]["mode"] = "combined"
    optional_attrs = tuple(
        CategoryAttributeDefinition(id=f"opt_{idx}", name=f"可选属性 {idx}")
        for idx in range(30)
    )
    definition = CategoryDefinition(
        platform="yandex",
        category_id="999001",
        required=(
            CategoryAttributeDefinition(id="10096", name="颜色", required=True, variation_role="variant"),
        ),
        optional=(
            CategoryAttributeDefinition(id="200", name="Объединить на одной карточке"),
            *optional_attrs,
        ),
    )
    context = PreparedPublishContext(
        product=product,
        draft=draft,
        target=draft["target_sites"][0],
        platform="yandex",
        category_definition=definition,
    )
    original_product = deepcopy(product)

    record_calls = 0
    real_to_legacy = publish_context_mod.definition_to_legacy_record

    def counted_to_legacy(defn):
        nonlocal record_calls
        record_calls += 1
        return real_to_legacy(defn)

    monkeypatch.setattr(publish_context_mod, "definition_to_legacy_record", counted_to_legacy)

    leaf = ItemBoundary()
    leaf.platform = "yandex"
    seen_records = []

    def leaf_validate(projected, _config):
        rec = projected.category_record
        seen_records.append(rec)
        checks = yandex_attribute_checks(projected.product, projected.draft, rec)
        assert checks["missing"] == []
        return {"ok": True, "errors": [], "warnings": []}

    monkeypatch.setattr(leaf, "validate_draft", leaf_validate)

    result = sku_publish_adapter.SkuGroupPublishingAdapter(leaf).validate_draft(context, {})
    assert result["ok"] is True
    # 40 个 SKU 共享同一次类目定义投影，definition_to_legacy_record 仅构建一次。
    assert record_calls == 1
    assert len(seen_records) == 40
    assert all(rec is seen_records[0] for rec in seen_records)
    # 校验全过程不得污染原始商品与草稿对象。
    assert product == original_product

    # 替换 category_definition 后缓存按新定义重算，不返回旧定义投影。
    other_definition = CategoryDefinition(
        platform="yandex",
        category_id="999002",
        required=(CategoryAttributeDefinition(id="10096", name="新颜色", required=True),),
        optional=(),
    )
    rebound = replace(context, category_definition=other_definition)
    assert rebound.category_record["category_id"] == "999002"
    assert record_calls == 2

    # 独立 SKU 投影之间互不串改属性或主图顺序。
    grouping = grouping_contract(context)
    proj_a = sku_context(context, product["sku_items"][1], draft["sku_items"][1], grouping)
    proj_b = sku_context(context, product["sku_items"][2], draft["sku_items"][2], grouping)
    assert proj_a.draft["attributes"]["10096"] == "Color-1"
    assert proj_b.draft["attributes"]["10096"] == "Color-2"
    assert proj_a.draft["images"][0]["asset_id"] == "img-1"
    assert proj_b.draft["images"][0]["asset_id"] == "img-2"
    proj_a.draft["attributes"]["10096"] = "Mutated"
    proj_a.draft["images"].append({"asset_id": "img-extra", "role": "detail", "order": 99})
    assert proj_b.draft["attributes"]["10096"] == "Color-2"
    assert context.draft["images"] == [{"asset_id": "img-0", "role": "main", "order": 0}]


def test_mercado_sku_group_preserves_and_merges_parent_and_markets(monkeypatch):
    product = product_fixture()
    draft = product["drafts"].pop("ozon")
    product["drafts"]["mercadolibre"] = draft
    draft["site"] = "CBT"
    draft["grouping"]["mode"] = "combined"
    draft["target_sites"] = [{
        "platform": "mercadolibre",
        "site": "CBT",
        "sites_to_sell": [
            {"site_id": "MLM", "logistic_type": "remote"},
            {"site_id": "MLB", "logistic_type": "remote"},
        ],
    }]
    for row in draft["sku_items"]:
        quote = row["pricing"]["targets"].pop("ozon:global")
        quote["sites_to_sell"] = [
            {"site_id": "MLM", "logistic_type": "remote", "price": "20"},
            {"site_id": "MLB", "logistic_type": "remote", "price": "22"},
        ]
        row["pricing"]["targets"]["mercadolibre:cbt"] = quote
    definition = CategoryDefinition(
        platform="mercadolibre",
        site="CBT",
        category_id="CBT123",
        required=(CategoryAttributeDefinition(id="COLOR", name="颜色", required=True, variation_role="variant"),),
    )
    context = PreparedPublishContext(
        product=product,
        draft=draft,
        target=draft["target_sites"][0],
        platform="mercadolibre",
        category_definition=definition,
    )
    leaf = ItemBoundary()
    leaf.platform = "mercadolibre"

    def validate(projected, _config):
        sku = projected.draft["sku_items"][0]["sku"]
        parent_err = issue(field="attributes.COLOR", message="缺少必填属性：COLOR", next_action="前往类目属性页补齐必填属性")
        mlb_errors = (
            [{"code": "MARKET_PRICE_INVALID", "field": "sites_to_sell[1].price", "message": "巴西售价无效", "severity": "error", "next_action": "重新核价"}]
            if sku == "SELL-1"
            else []
        )
        return {
            "platform": "mercadolibre",
            "ok": False,
            "errors": [parent_err, *mlb_errors],
            "warnings": [],
            "parent": {"ok": False, "status": "blocked", "errors": [parent_err], "warnings": []},
            "markets": [
                {"site_id": "MLM", "logistic_type": "remote", "ok": True, "status": "passed", "errors": [], "warnings": []},
                {"site_id": "MLB", "logistic_type": "remote", "ok": not mlb_errors, "status": "blocked" if mlb_errors else "passed", "errors": mlb_errors, "warnings": []},
            ],
        }

    monkeypatch.setattr(leaf, "validate_draft", validate)
    result = sku_publish_adapter.SkuGroupPublishingAdapter(leaf).validate_draft(
        context, {"mercadolibre": {"listing_model": "user_products"}}
    )

    assert result["ok"] is False
    assert result["parent"]["ok"] is False
    assert result["parent"]["status"] == "blocked"
    assert len(result["parent"]["errors"]) == 1
    assert result["parent"]["errors"][0]["affected_sku_ids"] == ["fact-0", "fact-1"]
    assert "颜色" in result["parent"]["errors"][0]["message"]
    assert "SKU → 属性 / 详情" in result["parent"]["errors"][0]["next_action"]
    assert result["parent"]["errors"][0]["related_issues"][0]["code"] == "SKU_VARIATION_ATTRIBUTES_EMPTY"
    assert [m["site_id"] for m in result["markets"]] == ["MLM", "MLB"]
    assert result["markets"][0]["ok"] is True and result["markets"][0]["status"] == "passed"
    assert result["markets"][1]["ok"] is False and result["markets"][1]["status"] == "blocked"
    assert result["markets"][1]["errors"][0]["affected_sku_ids"] == ["fact-1"]

    # 未核价的 Mercado 草稿投影仍保留目标 sites_to_sell，避免市场列表丢失。
    from erp_web.runtime_units.sku_publish_projection import grouping_contract, sku_context
    draft["sku_items"][0]["pricing"] = {}
    unpriced = sku_context(context, product["sku_items"][0], draft["sku_items"][0], grouping_contract(context))
    assert [item["site_id"] for item in unpriced.target["sites_to_sell"]] == ["MLM", "MLB"]


def test_sku_publish_adapter_splits_pricing_stock_image_and_duplicate_codes():
    # 1. 未选 SKU
    product = product_fixture()
    for row in product["drafts"]["ozon"]["sku_items"]:
        row["selected"] = False
    adapter = sku_publish_adapter.SkuGroupPublishingAdapter(ItemBoundary())
    empty = adapter.validate_draft(context_for(product), {})
    assert [e["code"] for e in empty["errors"]] == ["SKU_SELECTION_MISSING"]
    assert empty["errors"][0]["field"] == "sku_items"

    # 2. 重复编码 + 缺核价 + 缺库存 + 缺关联图片 各自独立错误码与建议
    product = product_fixture()
    product["sku_items"][1]["image_asset_id"] = "deleted-asset"
    draft = product["drafts"]["ozon"]
    draft["sku_items"][1]["sku"] = draft["sku_items"][0]["sku"]
    draft["sku_items"][0]["pricing"] = {"applied": False, "targets": {}}
    draft["sku_items"][0]["stock"] = ""
    result = adapter.validate_draft(context_for(product), {})
    by_code = {e["code"]: e for e in result["errors"]}
    assert "SKU_PUBLISH_INVALID" not in by_code
    assert by_code["SKU_CODE_DUPLICATE"]["field"] == "sku"
    assert by_code["SKU_CODE_DUPLICATE"]["affected_sku_ids"] == ["fact-0", "fact-1"]
    assert by_code["PRICING_STALE"]["field"] == "pricing"
    assert by_code["PRICING_STALE"]["affected_sku_ids"] == ["fact-0"]
    assert "核价页" in by_code["PRICING_STALE"]["next_action"]
    assert by_code["STOCK_MISSING"]["field"] == "stock"
    assert by_code["STOCK_MISSING"]["affected_sku_ids"] == ["fact-0"]
    assert by_code["SKU_IMAGE_MISSING"]["field"] == "image_asset_id"
    assert by_code["SKU_IMAGE_MISSING"]["affected_sku_ids"] == ["fact-1"]

    # 3. Mercado 传统模型不支持组合展示
    ml_product = product_fixture()
    ml_draft = ml_product["drafts"].pop("ozon")
    ml_product["drafts"]["mercadolibre"] = ml_draft
    ml_draft["grouping"]["mode"] = "combined"
    ml_draft["target_sites"] = [{"platform": "mercadolibre", "site": "CBT"}]
    for row in ml_draft["sku_items"]:
        row["pricing"]["targets"]["mercadolibre:cbt"] = row["pricing"]["targets"].pop("ozon:global")
    ml_leaf = ItemBoundary()
    ml_leaf.platform = "mercadolibre"
    ml_ctx = PreparedPublishContext(product=ml_product, draft=ml_draft, target=ml_draft["target_sites"][0], platform="mercadolibre")
    ml_res = sku_publish_adapter.SkuGroupPublishingAdapter(ml_leaf).validate_draft(
        ml_ctx, {"mercadolibre": {"listing_model": "traditional_global_items"}}
    )
    assert any(e["code"] == "MERCADOLIBRE_COMBINED_UNSUPPORTED" and e["field"] == "grouping" for e in ml_res["errors"])


def test_validate_payload_merges_per_sku_errors_with_affected_sku_ids(monkeypatch):
    from erp_web.runtime_units.publishing_bus_core import PublishingBus

    product = product_fixture()
    leaf = ItemBoundary()
    monkeypatch.setattr(
        leaf,
        "validate_payload",
        lambda payload, _config, **_kwargs: (
            ["店铺身份已变化，请重新预检", "缺少包装尺寸"]
            if payload.get("offer_id") == "SELL-1"
            else ["店铺身份已变化，请重新预检"]
        ),
    )
    adapter = sku_publish_adapter.SkuGroupPublishingAdapter(leaf)
    envelope = adapter.build_payload(context_for(product), {})

    errors = adapter.validate_payload(envelope, {})
    assert len(errors) == 2
    assert all(isinstance(item, dict) for item in errors)
    assert all("SELL-" not in item["message"] for item in errors)
    by_msg = {item["message"]: item for item in errors}
    assert by_msg["店铺身份已变化，请重新预检"]["affected_sku_ids"] == ["fact-0", "fact-1"]
    assert by_msg["缺少包装尺寸"]["affected_sku_ids"] == ["fact-1"]
    assert PublishingBus._format_payload_errors(errors) == "店铺身份已变化，请重新预检，缺少包装尺寸"
