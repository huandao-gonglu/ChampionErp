"""实际规格数据、草稿隔离与逐 SKU 发布恢复的业务回归。"""

from copy import deepcopy
from pathlib import Path

import pytest

from erp_web.product_model.sku_model import collected_skus, merge_collected_skus, normalize_product_skus, single_sku_publish_draft
from erp_web.runtime_units.publish_context import PreparedPublishContext
from erp_web.runtime_units.sku_publish_adapter import SkuGroupPublishingAdapter
from erp_web.runtime_units.sku_publish_projection import SkuGroupingMember, grouping_contract, sku_context, sku_quote_errors, validate_grouping
from erp_web.schemas.category_definition import CategoryAttributeDefinition, CategoryDefinition
from tests.runtime_test_utils import temp_app_context
from tests.pricing_test_utils import ogl_basis


def product_fixture():
    skus, selected = [], []
    for index, (cost, weight) in enumerate(((20, 1), (70, 3))):
        dimensions = {"length_cm": "30", "width_cm": "20", "height_cm": "10", "weight_kg": str(weight)}
        skus.append({"id": f"fact-{index}", "name": f"规格 {index}", "cost_cny": str(cost), "package_dimensions": dimensions, "active": True})
        basis = {"cost_cny": str(cost), **dimensions, "domestic_freight_cny": "0", "packaging_cost_cny": "0", "other_cost_cny": "0"}
        basis.update(ogl_basis())
        basis.update(listing_currency="RUB", commission_percent="20", commission_evidence={
            "source": "platform_api", "purpose": "prelisting", "endpoint": "/mock/ozon/prelisting", "category_id": "",
            "price": {"amount": str(cost * 30), "currency": "RUB"},
            "amount": str(cost * 6), "currency": "RUB", "quoted_at": "2026-10-18T00:00:00Z",
        })
        selected.append({"sku_id": f"fact-{index}", "selected": True, "sku": f"SELL-{index}", "stock": "3",
                         "pricing": {"applied": True, "targets": {"ozon:global": {"calculation_basis": basis, "listing_currency": "RUB", "applied_price": {"amount": str(cost * 30), "currency": "RUB"}}}}})
    return {"product_id": "sku-product", "name": "多规格商品", "sku_items": skus,
            "source": {"title": "多规格商品", "source_url": "https://example.test/product"},
            "drafts": {"ozon": {"draft_id": "sku-draft", "title": "多规格商品", "grouping": {"mode": "separate", "name": "组"}, "sku_items": selected,
                                "target_sites": [{"platform": "ozon", "site": "global"}]}}}


class ItemBoundary:
    platform = "ozon"

    def __init__(self):
        self.calls = []
        self.fail_once = True

    def prepare_product(self, product, config, *, on_progress=None):
        return product

    def validate_draft(self, context, config):
        return {"ok": True, "errors": [], "warnings": []}

    def required_attributes_missing(self, context, config):
        return []

    def build_payload(self, context, config):
        draft = single_sku_publish_draft(context.product, {**context.draft, "platform": "ozon", "site": "global"})
        return {"offer_id": draft["sku"], "cost": context.product["cost"], "weight": draft["package_dimensions"]["weight_kg"], "attributes": draft["attributes"]}

    def validate_payload(self, payload, config, *, allow_pending_images: bool = False, session=None):
        return [] if payload.get("offer_id") else ["缺少卖家编码"]

    def publish_payload(self, payload, config):
        self.calls.append(deepcopy(payload))
        if payload["offer_id"] == "SELL-1" and self.fail_once:
            self.fail_once = False
            return {"ok": False, "status": "failed", "error": "平台拒绝该 SKU"}
        return {"ok": True, "status": "published", "offer_id": payload["offer_id"], "external_id": "remote-" + payload["offer_id"]}

    def map_publish_error(self, error):
        return {"summary": str(error), "retryable": False}


def context_for(product):
    draft = product["drafts"]["ozon"]
    return PreparedPublishContext(product=product, draft=draft, target=draft["target_sites"][0], platform="ozon")


def test_brand_change_invalidates_ozon_official_commission():
    product = product_fixture()
    fact = product["sku_items"][0]
    draft = product["drafts"]["ozon"]
    row = draft["sku_items"][0]
    brand = {"values": [{"dictionary_value_id": "1", "value": "Apple"}]}
    draft["attributes"] = {"85": brand}
    evidence = row["pricing"]["targets"]["ozon:global"]["calculation_basis"]["commission_evidence"]
    evidence["brand_attribute"] = deepcopy(brand)
    assert not sku_quote_errors(fact, row, draft, "ozon:global")
    row["attributes_by_target"] = {"ozon:global": {"85": {"values": [{"dictionary_value_id": "2", "value": "Generic"}]}}}
    assert "品牌属性" in sku_quote_errors(fact, row, draft, "ozon:global")[0]


def test_source_sku_identity_and_manual_fact_survive_recollection():
    source = {"source_url": "https://detail.1688.com/offer/123.html?a=1", "currency": "CNY", "skus": [
        {"id": "100", "name": "红色 S", "price": "20", "stock": 0, "options": {"颜色": "红色", "尺寸": "S"}, "package_dimensions": {"length_cm": "46", "weight_kg": "4.5"}},
        {"id": "101", "name": "蓝色 M", "price": "30"},
    ]}
    original = collected_skus(source)
    original.extend(normalize_product_skus([{"id": "manual", "name": "人工补充规格", "active": True}]))
    assert original[0]["supplier_stock"] == "0"
    original[0]["cost_cny"] = "19"
    source["source_url"] = "https://detail.1688.com/offer/123.html?a=2"
    source["skus"] = [{**source["skus"][0], "price": "25", "package_dimensions": {"length_cm": "57", "weight_kg": "8"}}]
    merged = merge_collected_skus(original, source)
    assert merged[0]["id"] == original[0]["id"]
    assert merged[0]["cost_cny"] == "19"
    assert merged[0]["source_snapshot"]["cost_cny"] == "25"
    assert merged[0]["package_dimensions"]["length_cm"] == "57"
    assert merged[1]["active"] is False
    assert merged[2]["id"] == "manual" and merged[2]["active"] is True


@pytest.mark.parametrize("source", [{}, {"skus": []}, {"title": "  ", "source_url": "https://example.test/product"}])
def test_empty_collection_does_not_create_blank_single_sku(source):
    assert collected_skus(source) == []


def test_product_without_variants_still_has_a_named_single_sku():
    rows = collected_skus({"title": "无变体商品", "source_url": "https://example.test/product", "skus": []})
    assert len(rows) == 1
    assert rows[0]["source_sku_id"] == "single"
    assert rows[0]["name"] == "无变体商品"


def test_new_claimed_drafts_select_active_skus_and_preserve_saved_deselection(tmp_path):
    from erp_web.runtime_units.collect_helpers import claim_products_to_platforms, apply_claimed_platform_drafts

    with temp_app_context(tmp_path) as app:
        product = product_fixture()
        product["sku_items"][1]["active"] = False
        product["drafts"] = {}
        product = app.products.save_product(product)
        initialized = apply_claimed_platform_drafts(product, ["ozon"])
        assert [row["selected"] for row in initialized["drafts"]["ozon"]["sku_items"]] == [True]

        first = claim_products_to_platforms([product["product_id"]], ["ozon"])
        second = claim_products_to_platforms([product["product_id"]], ["ozon"])
        drafts = [app.db.load_draft_model(result["items"][0]["draft_ids"][0]) for result in (first, second)]
        assert all([row["selected"] for row in draft["sku_items"]] == [True] for draft in drafts)
        assert all([row["sku_id"] for row in draft["sku_items"]] == ["fact-0"] for draft in drafts)
        assert drafts[0]["sku_items"][0]["sku"] != drafts[1]["sku_items"][0]["sku"]
        drafts[0]["sku_items"][0]["selected"] = False
        saved, error, status = app.products.save_draft_detail(drafts[0])
        assert status == 200 and error is None
        assert all(not row["selected"] for row in app.db.load_draft_model(drafts[0]["draft_id"])["sku_items"])


def test_retired_index_based_sku_format_is_rejected():
    with pytest.raises(ValueError, match="退役"):
        normalize_product_skus([{"spec1": "红", "price": "10"}])
    with pytest.raises(ValueError, match="重复"):
        normalize_product_skus([{"id": "same"}, {"id": "same"}])


@pytest.mark.parametrize(("stock", "supplier_stock", "expected"), [
    (None, "500", "500"),
    ("", "500", "500"),
    ("  ", "500", "500"),
    ("", 0, "0"),
    ("", "", ""),
    (0, "500", "0"),
    ("0", "500", "0"),
    ("7", "500", "7"),
])
def test_draft_stock_defaults_to_supplier_and_survives_save(tmp_path, stock, supplier_stock, expected):
    with temp_app_context(tmp_path) as app:
        product = product_fixture()
        product["sku_items"][0]["supplier_stock"] = supplier_stock
        product["drafts"]["ozon"]["sku_items"][0]["stock"] = stock
        saved = app.products.save_product(product)
        assert saved["drafts"]["ozon"]["sku_items"][0]["stock"] == expected

        draft = app.db.load_draft_model("sku-draft")
        draft["sku_items"][0]["stock"] = ""
        app.products.save_draft_detail(draft)
        reloaded = app.db.load_draft_model("sku-draft")
        assert reloaded["sku_items"][0]["stock"] == str(supplier_stock)

        reloaded["sku_items"][0]["stock"] = "0"
        app.products.save_draft_detail(reloaded)
        assert app.db.load_draft_model("sku-draft")["sku_items"][0]["stock"] == "0"


def test_each_sku_projects_product_facts_and_ignores_retired_draft_overrides(tmp_path):
    with temp_app_context(tmp_path) as app:
        product = app.products.save_product(product_fixture())
        context = context_for(product)
        draft = context.draft
        draft["sku_items"][1]["overrides"] = {"cost_cny": "65", "package_dimensions": {"weight_kg": "2.5"}}
        from erp_web.product_model.sku_model import selected_skus
        fact, row = selected_skus(product, draft)[1]
        projected = sku_context(context, fact, row, grouping_contract(context))
        assert projected.product["cost"] == "70"
        assert projected.product["sku_items"][0]["package_dimensions"] == product["sku_items"][1]["package_dimensions"]
        assert product["sku_items"][1]["cost_cny"] == "70"
        assert sku_quote_errors(fact, row, draft, "ozon:global") == []
        payload = SkuGroupPublishingAdapter(ItemBoundary()).build_payload(context, {})
        assert [item["payload"]["cost"] for item in payload["items"]] == ["20", "70"]


def test_partial_publish_retries_only_failed_sku_and_preserves_remote_state(tmp_path):
    with temp_app_context(tmp_path) as app:
        product = app.products.save_product(product_fixture())
        leaf = ItemBoundary()
        adapter = SkuGroupPublishingAdapter(leaf)
        payload = adapter.build_payload(context_for(product), {})
        first = adapter.publish_payload(payload, {})
        assert first["status"] == "partial"
        assert len(leaf.calls) == 2
        # 普通保存拿着发布前的旧快照，也不能抹除后台已收到的远端结果。
        app.products.save_draft_detail(product["drafts"]["ozon"])
        assert app.products.sku_publication("sku-draft", "fact-0", "ozon:global")["external_id"] == "remote-SELL-0"
        second = adapter.publish_payload(payload, {})
        assert second["status"] == "published"
        assert [call["offer_id"] for call in leaf.calls] == ["SELL-0", "SELL-1", "SELL-1"]
        adapter.publish_payload(payload, {})
        assert len(leaf.calls) == 3
        changed = app.db.load_draft_model("sku-draft")
        changed["sku_items"][0]["sku"] = "NEW-CODE"
        with pytest.raises(ValueError, match="卖家编码"):
            app.db.upsert_draft_model(product["product_id"], "ozon", changed)


def test_unknown_outcome_is_never_recreated(tmp_path):
    class UnknownBoundary(ItemBoundary):
        def publish_payload(self, payload, config):
            self.calls.append(payload)
            raise TimeoutError("请求已发出，但未收到结果")
    with temp_app_context(tmp_path) as app:
        product = app.products.save_product(product_fixture())
        leaf = UnknownBoundary()
        adapter = SkuGroupPublishingAdapter(leaf)
        payload = adapter.build_payload(context_for(product), {})
        assert adapter.publish_payload(payload, {})["status"] == "outcome_unknown"
        assert adapter.publish_payload(payload, {})["status"] == "outcome_unknown"
        assert len(leaf.calls) == 2


def test_combination_uses_platform_variant_dimensions_not_source_names():
    source = product_fixture()
    draft = source["drafts"]["ozon"]
    draft["grouping"]["mode"] = "combined"
    definition = CategoryDefinition(platform="ozon", category_id="1", optional=(
        CategoryAttributeDefinition(id="group", name="Объединить на одной карточке"),
        CategoryAttributeDefinition(id="color", name="颜色", variation_role="variant"),
    ))
    context = context_for(source)
    context = PreparedPublishContext(**{**context.__dict__, "category_definition": definition})
    grouping = grouping_contract(context)
    projections = [sku_context(context, fact, row, grouping) for fact, row in zip(source["sku_items"], draft["sku_items"])]
    members = [SkuGroupingMember.from_projection(item) for item in projections]
    assert "2 个 SKU 的平台差异属性全部为空" in validate_grouping(context, grouping, members)[0].message
    assert "颜色（color）" in validate_grouping(context, grouping, members)[0].message
    for row, color in zip(draft["sku_items"], ("红", "蓝")):
        row["attributes_by_target"] = {"ozon:global": {"color": color}}
    projections = [sku_context(context, fact, row, grouping) for fact, row in zip(source["sku_items"], draft["sku_items"])]
    assert validate_grouping(context, grouping, [SkuGroupingMember.from_projection(item) for item in projections]) == []
    assert all(item.draft["attributes"]["group"] == "组" for item in projections)
    for row, label in zip(draft["sku_items"], ("红", "Красный")):
        row["attributes_by_target"]["ozon:global"]["color"] = {"values": [{"dictionary_value_id": "red", "value": label}]}
    projections = [sku_context(context, fact, row, grouping) for fact, row in zip(source["sku_items"], draft["sku_items"])]
    issue = validate_grouping(context, grouping, [SkuGroupingMember.from_projection(item) for item in projections])[0]
    assert "属性组合相同" in issue.message
    assert issue.affected_sku_ids == ["fact-0", "fact-1"]
    draft["sku_items"][0]["attributes_by_target"]["ozon:global"]["color"] = "红"
    draft["sku_items"][1]["attributes_by_target"]["ozon:global"]["color"] = {"values": [{"value": "红"}]}
    projections = [sku_context(context, fact, row, grouping) for fact, row in zip(source["sku_items"], draft["sku_items"])]
    assert "属性组合相同" in validate_grouping(context, grouping, [SkuGroupingMember.from_projection(item) for item in projections])[0].message


def test_new_collection_url_does_not_inherit_previous_product(tmp_path):
    with temp_app_context(tmp_path) as app:
        saved = app.products.save_product(product_fixture())
        assert app.products.collection_product("https://example.test/product?tracking=1")["product_id"] == saved["product_id"]
        fresh = app.products.collection_product("https://example.test/another")
        assert fresh["sku_items"] == []
        assert not fresh.get("product_id")


def test_real_1688_fifteen_skus_keep_package_units_and_exclude_page_noise():
    import json
    from erp_web.runtime_units.source_collect_parsers import extract_1688_context_data, extract_1688_attributes
    fixture = json.loads((Path(__file__).parent / "fixtures/1688_pet_house_skus.json").read_text())
    html = '<script>window.context=' + json.dumps(fixture, ensure_ascii=False) + '</script>'
    context = extract_1688_context_data(html)
    rows = context["skus"]
    assert len(rows) == 15
    assert {row["id"] for row in rows} == {str(row["skuId"]) for row in fixture["pieceWeightScale"]["pieceWeightScaleInfo"]}
    for row in rows:
        size = row["name"].split(" / ")[-1]
        expected = {"S": (46, 4.5), "M": (57, 8), "L": (63, 9.5), "XL": (85, 16.5)}[size]
        assert float(row["package_dimensions"]["length_cm"]) == expected[0]
        assert float(row["package_dimensions"]["weight_kg"]) == expected[1]
    attrs = extract_1688_attributes("00:00\n内容声明：非商品属性\n划线价格：价格说明", html)
    assert "00" not in attrs and "内容声明" not in attrs and "划线价格" not in attrs
    assert len(attrs) == 28


def test_successful_collection_replaces_source_attributes_without_erasing_manual_attributes():
    from erp_web.product_model.merge_model import merge_source_partial_result
    source = product_fixture()
    source['source']['attributes'] = {'00': '00', '材质': '旧材料'}
    source['attributes'] = {'人工备注': '保留'}
    updated = merge_source_partial_result(source, {'attributes': {'材质': '塑料'}}, {'success': True})
    assert updated['source']['attributes'] == {'材质': '塑料'}
    assert updated['attributes'] == {'人工备注': '保留'}


def test_pending_skus_keep_all_task_ids_and_resume_confirmation_without_republishing(tmp_path):
    class PendingBoundary(ItemBoundary):
        def publish_payload(self, payload, config):
            self.calls.append(payload)
            return {'ok': True, 'status': 'pending_confirmation', 'task_ids': ['task-' + payload['offer_id']], 'offer_id': payload['offer_id']}

        def poll_publish_status(self, result, config):
            if self.fail_once:
                self.fail_once = False
                raise TimeoutError('暂时无法读取任务')
            return {**result, 'ok': True, 'status': 'published', 'external_id': 'remote-' + result['offer_id']}

    with temp_app_context(tmp_path) as app:
        product = app.products.save_product(product_fixture())
        leaf = PendingBoundary()
        adapter = SkuGroupPublishingAdapter(leaf)
        payload = adapter.build_payload(context_for(product), {})
        pending = adapter.publish_payload(payload, {})
        assert pending['task_ids'] == ['task-SELL-0', 'task-SELL-1']
        uncertain = adapter.poll_publish_status(pending, {})
        assert uncertain['status'] == 'pending_confirmation'
        assert '暂时无法读取任务' in uncertain['check_error']
        assert uncertain['task_ids'] == pending['task_ids']
        recovered = adapter.poll_publish_status(uncertain, {})
        assert recovered['status'] == 'published'
        assert len(leaf.calls) == 2


def test_sku_quote_rejects_changed_shared_manual_price_and_sales_destinations():
    product = product_fixture()
    draft = product['drafts']['ozon']
    fact, row = product['sku_items'][0], draft['sku_items'][0]
    quote = row['pricing']['targets']['ozon:global']
    quote['calculation_basis'].update(pricing_mode='manual', manual_price={'amount': '600', 'currency': 'RUB'})
    draft['pricing'] = {'targets': {'ozon:global': {'pricing_mode': 'manual', 'applied_price': {'amount': '700', 'currency': 'RUB'}}}}
    assert '手动售价' in sku_quote_errors(fact, row, draft, 'ozon:global')[0]
    draft['pricing'] = {}
    row['pricing']['targets']['mercadolibre:cbt'] = quote
    quote['sites_to_sell'] = [{'site_id': 'MLM', 'logistic_type': 'remote', 'price': '10'}]
    draft['target_sites'] = [{'platform': 'mercadolibre', 'site': 'CBT', 'sites_to_sell': [{'site_id': 'MLB', 'logistic_type': 'remote'}]}]
    assert '销售国家' in sku_quote_errors(fact, row, draft, 'mercadolibre:cbt')[0]


def test_mercado_custom_variants_distinguish_skus_without_category_variant_fields():
    product = product_fixture()
    draft = product["drafts"].pop("ozon")
    product["drafts"]["mercadolibre"] = draft
    draft["grouping"] = {"mode": "combined", "name": "真实款式"}
    draft["target_sites"] = [{"platform": "mercadolibre", "site": "CBT"}]
    for row, value in zip(draft["sku_items"], ("3D", "Neck protection")):
        row["custom_attributes_by_target"] = {"mercadolibre:cbt": [{"name": "Design", "value": value}]}
    context = PreparedPublishContext(product=product, draft=draft, target=draft["target_sites"][0], platform="mercadolibre")
    grouping = grouping_contract(context)
    def projections():
        return [SkuGroupingMember.from_projection(sku_context(context, fact, row, grouping)) for fact, row in zip(product["sku_items"], draft["sku_items"])]
    assert validate_grouping(context, grouping, projections()) == []
    draft["sku_items"][1]["custom_attributes_by_target"]["mercadolibre:cbt"][0]["value"] = "3D"
    assert "平台属性组合相同" in validate_grouping(context, grouping, projections())[0].message
    draft["sku_items"][1]["custom_attributes_by_target"]["mercadolibre:cbt"] = []
    assert "相同的自定义属性名称" in validate_grouping(context, grouping, projections())[0].message


def test_completed_sku_attribute_does_not_inherit_stale_common_review():
    product = product_fixture()
    context = context_for(product)
    definition = CategoryDefinition(platform="ozon", site="global", category_id="mask", required=(
        CategoryAttributeDefinition(id="10096", name="Цвет товара", required=True, variation_role="variant", value_mode="strict_enum"),
    ))
    from dataclasses import replace
    context = replace(context, category_definition=definition)
    review = {"code": "NEED_REVIEW_ATTRIBUTES", "field": "attributes.10096"}
    context.draft["validation_errors"] = [review, "brand"]
    context.draft["sku_items"][0]["attributes_by_target"] = {"ozon:global": {"10096": {"values": [{"dictionary_value_id": "61574", "value": "черный"}]}}}
    grouping = grouping_contract(context)
    done = sku_context(context, product["sku_items"][0], context.draft["sku_items"][0], grouping)
    missing = sku_context(context, product["sku_items"][1], context.draft["sku_items"][1], grouping)
    assert done.draft["validation_errors"] == ["brand"]
    assert done.target["validation_errors"] == ["brand"]
    assert missing.draft["validation_errors"] == [review, "brand"]
    assert context.draft["validation_errors"] == [review, "brand"]


def test_old_confirmation_keeps_newer_draft_receipt(tmp_path):
    with temp_app_context(tmp_path) as app:
        app.products.save_product(product_fixture())
        key = ("sku-draft", "fact-0", "ozon:global")
        pending = {"status": "pending_confirmation", "fingerprint": "original", "result": {"task_id": "remote-1"}}
        newer = {**pending, "status": "outcome_unknown"}
        app.products.save_sku_publication(*key, pending)
        app.products.save_sku_publication(*key, newer)
        app.products.save_sku_publication(*key, {**pending, "status": "published"}, expected=pending)
        assert app.products.sku_publication(*key) == newer


def test_delete_unpublished_sku_syncs_all_drafts_and_invalidates_selected_precheck(tmp_path):
    with temp_app_context(tmp_path) as app:
        product = product_fixture()
        product["drafts"]["ozon"]["last_precheck"] = {"ok": True}
        saved = app.products.save_product(product)

        # 复制第二份草稿，并在第二份草稿中取消勾选 fact-1
        dup_result, dup_err, dup_status = app.products.duplicate_draft_from_index("sku-draft")
        assert dup_status == 200 and dup_err is None
        other_draft_id = dup_result["draft"]["draft_id"]
        other_draft = app.db.load_draft_model(other_draft_id)
        for row in other_draft["sku_items"]:
            if row["sku_id"] == "fact-1":
                row["selected"] = False
        other_draft["last_precheck"] = {"ok": True}
        app.db.upsert_draft_model(saved["product_id"], "ozon", other_draft)

        # 删除未发布的 fact-1
        profile = app.products.find_indexed_product(saved["product_id"], include_drafts=False)
        profile["sku_items"] = [row for row in profile["sku_items"] if row["id"] != "fact-1"]
        updated = app.products.save_product_profile(profile)
        assert [row["id"] for row in updated["sku_items"]] == ["fact-0"]

        # 两份草稿均同步清理了 fact-1；勾选过的草稿预检失效，未勾选草稿预检保留
        first_draft = app.db.load_draft_model("sku-draft")
        second_draft = app.db.load_draft_model(other_draft_id)
        assert [row["sku_id"] for row in first_draft["sku_items"]] == ["fact-0"]
        assert first_draft["last_precheck"] == {}
        assert first_draft["sku_items"][0]["pricing"]["applied"] is True
        assert [row["sku_id"] for row in second_draft["sku_items"]] == ["fact-0"]
        assert second_draft["last_precheck"] == {"ok": True}

        # 清理后草稿仍可正常加载和保存，不会触发悬空 SKU 报错
        loaded, err, status = app.products.load_draft_content("sku-draft")
        assert status == 200 and err is None
        assert [row["sku_id"] for row in loaded["draft"]["sku_items"]] == ["fact-0"]
        saved_draft, err, status = app.products.save_draft_content(first_draft)
        assert status == 200 and err is None and saved_draft["draft"]["draft_id"] == "sku-draft"

        # 允许删除最后一个未发布 SKU，草稿同步清空
        profile2 = app.products.find_indexed_product(saved["product_id"], include_drafts=False)
        profile2["sku_items"] = []
        cleared = app.products.save_product_profile(profile2)
        assert cleared["sku_items"] == []
        assert app.db.load_draft_model("sku-draft")["sku_items"] == []


def test_delete_published_sku_is_blocked_at_profile_facade_and_db_layers(tmp_path):
    from erp_web.facades import product_facade

    with temp_app_context(tmp_path) as app:
        saved = app.products.save_product(product_fixture())
        app.products.save_sku_publication(
            "sku-draft",
            "fact-0",
            "ozon:global",
            {"status": "published", "result": {"offer_id": "SELL-0"}},
        )

        # load_product_payload 返回已发布 SKU ID 列表
        loaded_resp, load_status = product_facade.load_product_payload(
            {"product_id": saved["product_id"], "editor_only": True}
        )
        assert load_status == 200
        assert loaded_resp["publishedSkuIds"] == ["fact-0"]

        # 通过 save_product_profile 与 facade 删除已发布 SKU 均被拒绝且返回 400
        profile = app.products.find_indexed_product(saved["product_id"], include_drafts=False)
        removed_published = deepcopy(profile)
        removed_published["sku_items"] = [row for row in profile["sku_items"] if row["id"] != "fact-0"]
        with pytest.raises(ValueError, match="已有平台发布或待确认记录"):
            app.products.save_product_profile(removed_published)

        err_resp, err_status = product_facade.save_product_payload({"product": removed_published})
        assert err_status == 400
        assert err_resp["ok"] is False
        assert "规格 0" in err_resp["error"]

        # 底层 db.upsert_product_model 事务内同样阻止删除已发布 SKU 并自动回滚
        with pytest.raises(ValueError, match="已有平台发布或待确认记录"):
            app.db.upsert_product_model(removed_published)
        reloaded = app.db.load_product_model(saved["product_id"])
        assert [row["id"] for row in reloaded["sku_items"]] == ["fact-0", "fact-1"]

        # 同商品未发布的 fact-1 仍可正常删除
        removed_unpublished = deepcopy(profile)
        removed_unpublished["sku_items"] = [row for row in profile["sku_items"] if row["id"] != "fact-1"]
        ok_resp, ok_status = product_facade.save_product_payload({"product": removed_unpublished})
        assert ok_status == 200 and ok_resp["ok"] is True
        assert ok_resp["publishedSkuIds"] == ["fact-0"]
        assert [row["id"] for row in ok_resp["product"]["sku_items"]] == ["fact-0"]


def test_delete_sku_referenced_by_bundle_blocked_unless_bundle_deleted_together(tmp_path):
    with temp_app_context(tmp_path) as app:
        product = product_fixture()
        product["sku_items"].append({
            "id": "bundle-1",
            "name": "两件装组合",
            "bundle_components": [{"sku_id": "fact-0", "quantity": 2}],
            "active": True,
        })
        saved = app.products.save_product(product)

        # 仅删除被组合引用的子 SKU -> 被明确拦截
        profile = app.products.find_indexed_product(saved["product_id"], include_drafts=False)
        only_child_removed = deepcopy(profile)
        only_child_removed["sku_items"] = [row for row in profile["sku_items"] if row["id"] != "fact-0"]
        with pytest.raises(ValueError, match="两件装组合"):
            app.products.save_product_profile(only_child_removed)

        # 同时删除组合 SKU 与子 SKU -> 成功并同步清理草稿
        both_removed = deepcopy(profile)
        both_removed["sku_items"] = [
            row for row in profile["sku_items"] if row["id"] not in {"fact-0", "bundle-1"}
        ]
        updated = app.products.save_product_profile(both_removed)
        assert [row["id"] for row in updated["sku_items"]] == ["fact-1"]
        assert [row["sku_id"] for row in app.db.load_draft_model("sku-draft")["sku_items"]] == ["fact-1"]


def test_normalization_removes_retired_draft_sales_fields():
    from erp_web.product_model import normalize_platform_draft

    draft = normalize_platform_draft({"draft_id": "draft-1", "sku": "old", "stock": "100", "upc": "old",
                                      "package_dimensions": {"weight_kg": "9"}, "publication": {"item_id": "old"}}, "ozon")
    assert not {"sku", "stock", "upc", "package_dimensions", "publication"}.intersection(draft)


def test_sku_publications_mark_remote_listing():
    from erp_web.product_model import draft_has_remote_listing

    assert draft_has_remote_listing({"sku_items": [{"publications": {"ozon:global": {"status": "pending_confirmation"}}}]})
    assert not draft_has_remote_listing({"sku_items": [{"publications": {}}]})


def test_copy_basis_detects_single_sku_spec_change_and_ignores_stock_price(tmp_path):
    from erp_web.product_model.copy_coverage import evaluate_copy_coverage
    from erp_web.product_model.merge_model import apply_copy_payload_to_draft

    with temp_app_context(tmp_path) as app:
        product = product_fixture()
        product["sku_items"][0]["options"] = {"容量": "500ml"}
        product["sku_items"][1]["options"] = {"容量": "1000ml"}
        draft = product["drafts"]["ozon"]
        draft["sku_items"][1]["selected"] = False
        saved = app.products.save_product(product)

        loaded = app.db.load_draft_model("sku-draft")
        apply_copy_payload_to_draft(
            loaded,
            "ozon",
            {"title": "Бутылка 500 мл", "description": "Герметичная бутылка 500 мл."},
            product=saved,
        )
        _, err, _ = app.products.save_draft_content(loaded)
        assert err is None

        # 单 SKU 改库存与价格 -> copy_basis 仍有效
        cur = app.db.load_draft_model("sku-draft")
        cur["sku_items"][0]["stock"] = "88"
        _, err2, _ = app.products.save_draft_content(cur)
        assert err2 is None
        cov_ok = evaluate_copy_coverage(saved, app.db.load_draft_model("sku-draft"), platform="ozon")
        assert cov_ok["valid"] is True and cov_ok["blocking"] is False

        # 同 SKU 改容量规格 -> copy_basis 失效并阻断
        profile = app.products.find_indexed_product(saved["product_id"], include_drafts=False)
        profile["sku_items"][0]["options"] = {"容量": "750ml"}
        updated_product = app.products.save_product_profile(profile)
        cov_stale = evaluate_copy_coverage(
            updated_product,
            app.db.load_draft_model("sku-draft"),
            platform="ozon",
        )
        assert cov_stale["blocking"] is True
        assert cov_stale["changed_fact_sku_ids"] == ["fact-0"]
        assert [e["code"] for e in cov_stale["errors"]] == ["COPY_SKU_FACTS_CHANGED"]
