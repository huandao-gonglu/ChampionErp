"""按当次类目、刊登方式和已选 SKU 生成商品本体属性。只读，不保存到人工草稿字段。"""
from dataclasses import dataclass, field
from decimal import Decimal
import re
from typing import Any

from erp_web.product_model.body_dimensions import needs_body_confirmation, specification_dimensions
from erp_web.product_model.common import _dimension_number_text
from erp_web.product_model.sku_model import editable_selected_skus, positive_measurement, record, text
from erp_web.schemas.category import category_attribute_value_is_valid
from erp_web.schemas.category_constraints import category_attribute_constraint_error
from erp_web.schemas.category_definition import CategoryAttributeDefinition, CategoryDefinition
from .category_attribute_access import attribute_write_scope
from .category_definition_support import definition_to_legacy_attribute

# 只认平台原始属性名或稳定标识。部件、服装尺码、适配范围、包装等不参与模糊匹配。
_NAMES = {
    "длина": "length_cm", "ширина": "width_cm", "высота": "height_cm",
    "диаметр": "diameter_cm", "толщина": "thickness_cm", "глубина": "depth_cm",
}
_LABELS = {
    "length_cm": "长度", "width_cm": "宽度", "height_cm": "高度",
    "diameter_cm": "直径", "thickness_cm": "厚度", "depth_cm": "深度",
}
_UNITS = {"см": Decimal(1), "cm": Decimal(1), "мм": Decimal("0.1"), "mm": Decimal("0.1"),
          "м": Decimal(100), "m": Decimal(100)}
_TRIPLE = ("length_cm", "width_cm", "height_cm")


@dataclass
class ListingDimensions:
    attributes: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _Binding:
    axes: tuple[str, ...]
    unit: str
    label: str
    combined: bool = False


def _binding(platform: str, attr: CategoryAttributeDefinition) -> _Binding | None:
    name = attr.name.strip().casefold()
    unit = attr.default_unit
    if platform == "mercadolibre":
        axis = attr.id.lower() + "_cm"
        if axis not in _LABELS or attr.value_type != "number_unit":
            return None
        if not unit:
            unit = next((opt.name for opt in attr.unit_options if opt.name.casefold() in _UNITS), "")
    elif platform in {"yandex", "ozon"}:
        if platform == "ozon" and attr.id == "4382":
            return _Binding(_TRIPLE, "мм", "长宽高", combined=True)
        if platform == "ozon":
            parts = re.fullmatch(r"(.+?)\s*,\s*(мм|см|м|mm|cm|m)", name)
            if parts:
                name, unit = parts.groups()
            elif attr.id == "8415":
                name, unit = "длина", "см"
        if name == "ширина/диаметр":
            return _Binding(("diameter_cm", "width_cm"), unit, "宽度或直径")
        axis = _NAMES.get(name)
        if not axis:
            return None
    else:
        return None
    return _Binding((axis,), unit, _LABELS[axis])


def _body(sku: dict[str, Any], source: dict[str, Any]) -> dict[str, Decimal]:
    body = record(sku.get("product_dimensions"))
    snapshot = record(sku.get("source_snapshot"))
    result = {k: v for k in _LABELS if (v := positive_measurement(body.get(k))) is not None}
    # 老采集记录没有独立本体字段。仅在本款规格未变、无人工清空记录时读取原始标注。
    if (snapshot and "product_dimensions" not in snapshot and not result
            and snapshot.get("name") == sku.get("name")
            and record(snapshot.get("options")) == record(sku.get("options"))
    ):
        labels, _ = specification_dimensions(sku)
        result = {k: Decimal(v) for k, v in labels.items()}
    # 历史采集器对未注明单位的三边有缺省换算。这些数值不能自动成为买家看到的尺寸。
    matches = record(source.get("attribute_matches"))
    match = record(matches.get("product_dimensions"))
    if not match and record(matches.get("dimensions")).get("scope") == "product":
        match = matches["dimensions"]
    if needs_body_confirmation(match):
        for k in _TRIPLE:
            if (k not in record(sku.get("product_dimension_sources"))
                    and result.get(k) == positive_measurement(record(match.get("normalized")).get(k))):
                result.pop(k, None)
    return result


def _numbers(binding: _Binding, body: dict[str, Decimal]) -> tuple[Decimal, ...]:
    values = tuple(body[k] for k in binding.axes if k in body)
    if binding.combined:
        return values if len(values) == len(binding.axes) else ()
    return values[:1] if len(set(values)) == 1 else ()


def _encode(platform: str, attr: CategoryAttributeDefinition, definition: dict[str, Any],
            binding: _Binding, numbers: tuple[Decimal, ...]) -> Any:
    scale = _UNITS.get(binding.unit.casefold())
    if not scale or any(abs(n.adjusted()) > 12 for n in numbers):
        return None
    values = tuple(n / scale for n in numbers)
    raw = "x".join(_dimension_number_text(v) for v in values)
    if binding.combined and any(v != v.to_integral_value() for v in values):
        return None
    result = raw if platform == "ozon" else {"value": raw, "unit": binding.unit}
    if not category_attribute_value_is_valid(definition, result):
        return None
    return None if category_attribute_constraint_error(definition, result) else result


def _matches(existing: Any, binding: _Binding, numbers: tuple[Decimal, ...]) -> bool:
    unit = binding.unit
    if isinstance(existing, dict):
        unit = text(existing.get("unit")) or unit
        existing = existing.get("value")
    scale = _UNITS.get(unit.casefold())
    if not scale or any(abs(n.adjusted()) > 12 for n in numbers):
        return False
    parts = re.split("[xх×*]", text(existing).casefold()) if binding.combined else [existing]
    return len(parts) == len(numbers) and all(
        (n := positive_measurement(value)) is not None and n == expected / scale
        for value, expected in zip(parts, numbers)
    )


def listing_dimensions(product: dict, draft: dict, target_key: str,
                       category: CategoryDefinition | None) -> ListingDimensions:
    plan = ListingDimensions()
    if not category or category.platform != target_key.partition(":")[0]:
        return plan
    platform = category.platform
    bindings = [(a, b) for a in (*category.required, *category.optional)
                if not (a.read_only or a.is_dictionary or a.dictionary_id or a.value_mode == "strict_enum"
                        or a.is_collection) and (b := _binding(platform, a))]
    if not bindings:
        return plan
    selected = editable_selected_skus(product, draft)
    bodies = {row["sku_id"]: _body(fact, record(product.get("source"))) for fact, row in selected}
    common = record(draft.get("attributes"))
    overrides = {row["sku_id"]: record(record(row.get("attributes_by_target")).get(target_key)) for _, row in selected}
    combined = record(draft.get("grouping")).get("mode", "combined") == "combined" and len(selected) > 1
    for attr, binding in bindings:
        definition = definition_to_legacy_attribute(attr)
        scope = attribute_write_scope(platform, definition)
        if scope not in {"common", "sku"}:
            continue
        numbers = {sid: _numbers(binding, body) for sid, body in bodies.items()}
        distinct = set(numbers.values())
        inconsistent = combined and scope == "common" and len(distinct) > 1
        known_count = len(distinct - {()})
        for sid, values in numbers.items():
            existing = overrides[sid].get(attr.id, common.get(attr.id))
            filled = existing not in (None, "", {}, [])
            if not values:
                code = "BODY_DIMENSION_UNVERIFIED"
                if filled:
                    message = f"商品{binding.label}已填写，缺少本款尺寸资料可供核对"
                else:
                    message = f"商品{binding.label}缺少明确的本款标注"
                action = "请核对本款规格或原图，在商品 SKU 页补充适用的本体尺寸"
            elif filled:
                if _matches(existing, binding, values):
                    continue
                code = "BODY_DIMENSION_CONFLICT"
                message = f"已填商品{binding.label}与本款尺寸不一致，保留已填值"
                action = "请核对商品 SKU 本体资料和类目属性，确认单位与规格归属"
            elif inconsistent:
                code = "BODY_DIMENSION_GROUP_MISMATCH"
                reason = f"已选款有 {known_count} 种数值" if known_count > 1 else "部分已选款缺少依据"
                message = f"商品{binding.label}是公共属性，{reason}，未自动填写"
                action = "核实各款尺寸，确有差异时请调整变体属性或选择独立刊登"
            else:
                value = _encode(platform, attr, definition, binding, values)
                if value is not None:
                    plan.attributes.setdefault(sid, {})[attr.id] = value
                    continue
                code = "BODY_DIMENSION_REVIEW"
                message = f"已知商品{binding.label}无法按类目要求自动填写"
                action = "请前往类目属性页核对单位、精度和允许范围"
            plan.warnings.append({"code": code, "field": f"attributes.{attr.id}", "message": message,
                                  "next_action": action, "severity": "warning", "affected_sku_ids": [sid]})
    return plan
