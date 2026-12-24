"""商品尺寸从规格标注到刊登属性的回归。"""
from copy import deepcopy
from dataclasses import replace

from pydantic import ValidationError
import pytest

from erp_web.product_model.body_dimensions import specification_dimensions
from erp_web.product_model.sku_model import collected_skus, merge_collected_skus, normalize_product_skus
from erp_web.runtime_units.category_definition_support import definition_to_legacy_attribute
from erp_web.runtime_units.listing_dimensions import listing_dimensions
from erp_web.runtime_units.publish_context import PreparedPublishContext
from erp_web.runtime_units.publish_yandex import _compile_parameter_values, _weight_dimensions, yandex_attribute_checks
from erp_web.runtime_units.sku_publish_adapter import SkuGroupPublishingAdapter
from erp_web.runtime_units.sku_publish_projection import grouping_contract, sku_context
from erp_web.schemas.category_definition import CategoryAttributeDefinition, CategoryDefinition, CategoryUnitOption
from erp_web.schemas.product_facts import ProductSkuFactsChange
from tests.test_sku_workflow import ItemBoundary, context_for, product_fixture


def test_collect_marked_sizes_without_mixing_shipping_or_different_skus():
    source = {"source_url": "https://example.test/boards", "skus": [
        {"id": "a", "name": "304加厚【46x30cm】8件套装 / 方形", "package_dimensions": {"length_cm": 50}},
        {"id": "b", "options": {"规格": "316加厚【340×230mm】食品级 (适合1-3人使用)", "厚度": "3mm"}},
        {"id": "c", "options": {"直径": "8厘米", "深度": "50毫米"}},
    ]}
    a, b, c = rows = collected_skus(source)
    assert a["product_dimensions"]["length_cm"] == "46"
    assert a["package_dimensions"]["length_cm"] == "50"
    assert "46x30cm" in a["product_dimension_basis"]
    assert b["product_dimensions"] == dict(length_cm="34", width_cm="23", height_cm="", weight_kg="", thickness_cm="0.3")
    assert c["product_dimensions"]["diameter_cm"] == "8"
    assert c["product_dimensions"]["depth_cm"] == "5"
    assert not c["product_dimensions"]["width_cm"]
    assert normalize_product_skus(rows) == rows
    b["product_dimensions"]["thickness_cm"] = "0.4"
    source["skus"][1]["options"]["高"] = "5cm"
    merged = merge_collected_skus(rows, source)[1]["product_dimensions"]
    assert merged["thickness_cm"] == "0.4" and merged["height_cm"] == "5"


def test_shared_evidence_cannot_cross_size_variants():
    source = {"attributes": {"产品直径": "12cm", "产品高度": "4cm"},
              "skus": [{"id": "a", "options": {"规格": "小"}}, {"id": "b", "options": {"规格": "大"}}]}
    assert all("diameter_cm" not in row["product_dimensions"] for row in collected_skus(source))
    source["skus"].pop()
    row = collected_skus(source)[0]
    assert row["product_dimensions"]["diameter_cm"] == "12"
    assert row["product_dimensions"]["height_cm"] == "4"


def test_ignore_package_or_unitless_triplet_in_generic_source_specification():
    from erp_web.product_model.attribute_matching import infer_source_attribute_matches

    for spec in ("包装尺寸 100x200x300mm", "100x200x300"):
        attrs = {"规格": spec}
        source = {"title": "商品", "attributes": attrs, "attribute_matches": infer_source_attribute_matches(attrs)}
        assert not any(collected_skus(source)[0]["product_dimensions"].values())
    assert specification_dimensions({"name": "蓝色 20×10cm"})[0] == {"length_cm": "20", "width_cm": "10"}


@pytest.mark.parametrize("name", [
    "包装【20×10cm】", "外箱 30x20x10cm", "20x10", "适配【20×10cm】", "20mmx10cm",
    "20×10cm / 30×15cm", "直径10-20cm", "线长20cm", "孔径【20x30mm】", "0x10cm",
])
def test_ambiguous_or_non_body_markings_are_not_facts(name):
    assert specification_dimensions({"name": name}) == ({}, "")


def test_body_fields_are_not_available_as_shipping_measurements():
    data = {"sku_id": "a", "product_dimensions": {"diameter_cm": 4, "thickness_cm": .1, "depth_cm": 3}}
    assert ProductSkuFactsChange.model_validate(data).product_dimensions.thickness_cm == .1
    with pytest.raises(ValidationError):
        ProductSkuFactsChange(sku_id="a", package_dimensions=data["product_dimensions"])


def _attr(key, name, unit="см", **kwargs):
    units = (CategoryUnitOption(name="см", id="8"), CategoryUnitOption(name="мм", id="6145200"))
    return CategoryAttributeDefinition(id=key, name=name, value_type="decimal",
                                       default_unit=unit, unit_options=units, **kwargs)


def _boards(mode="combined"):
    draft = {"grouping": {"mode": mode}, "attributes": {}, "sku_items": [], "target_sites": [{"site": "global"}]}
    product = {"sku_items": [], "drafts": {"yandex": draft}}
    for sid, name in [("a", "304【46x30cm】"), ("b", "316【34x23cm】")]:
        product["sku_items"].append({"id": sid, "name": name, "source_snapshot": {"name": name},
                                     "package_dimensions": dict(length_cm="53", width_cm="37", height_cm="7", weight_kg="1")})
        draft["sku_items"].append({"sku_id": sid, "sku": sid, "selected": True})
    category = CategoryDefinition(platform="yandex", category_id="90702", optional=(
        _attr("23674610", "Длина"), _attr("23679910", "Ширина", "мм"),
        _attr("23685230", "Толщина", variation_role="variant"),
    ))
    return PreparedPublishContext(product, draft, draft["target_sites"][0], category, "yandex")


def test_different_board_sizes_never_share_first_value_and_separate_wire_uses_real_units():
    ctx = _boards()
    assert not ctx.body_dimensions.attributes
    warnings = ctx.body_dimensions.warnings
    assert {w["affected_sku_ids"][0] for w in warnings if w["code"] == "BODY_DIMENSION_GROUP_MISMATCH"} == {"a", "b"}
    assert {w["field"] for w in warnings if w["code"] == "BODY_DIMENSION_UNVERIFIED"} == {"attributes.23685230"}
    ctx = _boards("separate")
    original = deepcopy(ctx.product)
    definitions = {a.id: definition_to_legacy_attribute(a) for a in ctx.category_definition.optional}
    for i, (length, width) in enumerate([("46", "300"), ("34", "230")]):
        fact, row = ctx.product["sku_items"][i], ctx.draft["sku_items"][i]
        projected = sku_context(ctx, fact, row, grouping_contract(ctx))
        assert _compile_parameter_values(projected.draft, definitions) == [
            {"parameterId": 23674610, "value": length, "unitId": 8},
            {"parameterId": 23679910, "value": width, "unitId": 6145200},
        ]
        assert _weight_dimensions({"package_dimensions": fact["package_dimensions"]})["length"] == 53
    assert ctx.product == original


def test_only_selected_body_facts_apply_and_manual_value_is_preserved():
    ctx = _boards()
    ctx.draft["sku_items"][1]["selected"] = False
    ctx.draft["attributes"] = {"23674610": {"value": "44", "unit": "см"}}
    ctx.draft["sku_items"][0]["attributes_by_target"] = {"yandex:global": {"23679910": {"value": "300", "unit": "мм"}}}
    ctx.product["sku_items"][0]["product_dimensions"] = {"length_cm": "46", "width_cm": "30", "thickness_cm": "1"}
    assert ctx.body_dimensions.attributes == {"a": {"23685230": {"value": "1", "unit": "см"}}}
    assert [(w["code"], w["field"]) for w in ctx.body_dimensions.warnings] == [
        ("BODY_DIMENSION_CONFLICT", "attributes.23674610")]
    projected = sku_context(ctx, ctx.product["sku_items"][0], ctx.draft["sku_items"][0], grouping_contract(ctx))
    assert projected.draft["attributes"]["23674610"]["value"] == "44"


def test_required_variant_dimensions_use_each_sku_and_never_use_shipping_estimates():
    ctx = _boards()
    attr = _attr("23674610", "Длина", variation_role="variant", required=True)
    ctx = replace(ctx, category_definition=CategoryDefinition(platform="yandex", category_id="90702", required=(attr,)))
    second = ctx.product["sku_items"][1]
    second.update(name="已更换规格", package_estimates={"length_cm": {"suggested": 53, "origin": "ai"}})
    for index, expected in enumerate([[], ["attributes.23674610"]]):
        single = sku_context(ctx, ctx.product["sku_items"][index], ctx.draft["sku_items"][index], grouping_contract(ctx))
        checks = yandex_attribute_checks(single.product, single.draft, single.category_record)
        assert checks["missing"] == expected
    assert ctx.body_dimensions.attributes == {"a": {"23674610": {"value": "46", "unit": "см"}}}


def test_shared_size_is_projected_only_when_every_selected_sku_agrees():
    ctx = _boards()
    for sku in ctx.product["sku_items"]:
        sku["product_dimensions"] = {"length_cm": "34.0"}
    assert set(ctx.body_dimensions.attributes) == {"a", "b"}
    original = deepcopy(ctx.body_dimensions)
    for sku in ctx.product["sku_items"]:
        sku["package_dimensions"] = {"length_cm": "74", "height_cm": "35", "width_cm": "11"}
    assert replace(ctx).body_dimensions == original


def test_allow_only_exact_writable_semantics_and_known_units():
    ctx = _boards("separate")
    attrs = (_attr("1", "Диаметр"), _attr("14805523", "Глубина"), _attr("3", "Диаметр колеса"),
             _attr("4", "Высота", read_only=True), _attr("5", "Длина", constraints={"max_value": "10"}),
             _attr("6", "Ширина", "inch"), _attr("7", "Толщина", value_mode="strict_enum"))
    ctx = replace(ctx, category_definition=CategoryDefinition(platform="yandex", category_id="1", optional=attrs))
    ctx.product["sku_items"][0]["product_dimensions"] = dict(length_cm="12", width_cm="12", height_cm="3", depth_cm="2")
    ctx.product["sku_items"][1]["product_dimensions"] = {"diameter_cm": "9"}
    assert ctx.body_dimensions.attributes == {"a": {"14805523": {"value": "2", "unit": "см"}},
                                              "b": {"1": {"value": "9", "unit": "см"}}}
    assert {w["field"] for w in ctx.body_dimensions.warnings if w["code"] == "BODY_DIMENSION_REVIEW"} == {"attributes.5", "attributes.6"}


def test_precheck_aggregates_gaps_and_ozon_payload_uses_confirmed_edges_only():
    product = product_fixture()
    definition = CategoryDefinition(platform="ozon", category_id="1", optional=(
        CategoryAttributeDefinition(id="4382", name="Размеры, мм", value_type="string"),
        CategoryAttributeDefinition(id="8415", name="Длина, см", value_type="decimal"),
    ))
    adapter = SkuGroupPublishingAdapter(ItemBoundary())
    ctx = replace(context_for(product), category_definition=definition)
    check = adapter.validate_draft(ctx, {})
    gaps = [w for w in check["warnings"] if w["code"] == "BODY_DIMENSION_UNVERIFIED"]
    assert len(gaps) == 2 and all(w["affected_sku_ids"] == ["fact-0", "fact-1"] for w in gaps)
    product["sku_items"][0]["product_dimensions"] = dict(length_cm="5.2", width_cm="3", height_cm="0.8")
    product["sku_items"][1]["product_dimensions"] = {"length_cm": "14"}
    items = adapter.build_payload(replace(ctx), {})["items"]
    assert items[0]["payload"]["attributes"] == {"4382": "52x30x8", "8415": "5.2"}
    assert items[1]["payload"]["attributes"] == {"8415": "14"}


def test_mercado_unit_fields_ignore_seller_package_and_inferred_source_units():
    ctx = _boards("separate")
    attrs = tuple(CategoryAttributeDefinition(id=k, value_type="number_unit", default_unit="mm")
                  for k in ("LENGTH", "DIAMETER", "PACKAGE_LENGTH", "SELLER_PACKAGE_HEIGHT"))
    category = CategoryDefinition(platform="mercadolibre", category_id="ML", optional=attrs)
    ctx.product["source"] = {"attribute_matches": {"product_dimensions": {
        "unit_inferred": True, "normalized": {"length_cm": "46"}}}}
    result = listing_dimensions(ctx.product, ctx.draft, "mercadolibre:global", category)
    assert result.attributes == {"b": {"LENGTH": {"value": "340", "unit": "mm"}}}
