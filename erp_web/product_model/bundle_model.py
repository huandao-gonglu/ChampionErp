"""同商品组合 SKU（打包出售）纯数据校验与自动派生规则。"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any

MAX_BUNDLE_COMPONENTS = 20
MAX_BUNDLE_COMPONENT_QUANTITY = 1000
_EDGE_FIELDS = ("length_cm", "width_cm", "height_cm")


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _format_decimal(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _non_negative_decimal(value: Any) -> Decimal | None:
    raw = _text(value)
    if not raw:
        return None
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed >= 0 else None


def _positive_decimal(value: Any) -> Decimal | None:
    parsed = _non_negative_decimal(value)
    return parsed if parsed is not None and parsed > 0 else None


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    raw = _text(value)
    if not raw or not raw.isdigit():
        return None
    return int(raw)


def is_bundle_sku(sku: Any) -> bool:
    return isinstance(sku, dict) and bool(sku.get("bundle_components"))


def normalize_bundle_components(raw: Any) -> list[dict[str, Any]]:
    """规范化并校验单条组合 SKU 的子件列表（不含跨行引用检查）。"""
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        raise ValueError("组合 SKU 子件必须是数组。")
    if len(raw) > MAX_BUNDLE_COMPONENTS:
        raise ValueError(f"单个组合 SKU 最多包含 {MAX_BUNDLE_COMPONENTS} 个子 SKU。")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("组合 SKU 子件必须是对象。")
        sku_id = _text(item.get("sku_id"))
        if not sku_id:
            raise ValueError("组合 SKU 子件缺少 sku_id。")
        if sku_id in seen:
            raise ValueError("组合 SKU 不能重复包含同一子 SKU：" + sku_id)
        qty = item.get("quantity")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1 or qty > MAX_BUNDLE_COMPONENT_QUANTITY:
            raise ValueError(f"组合 SKU 子件数量必须是 1–{MAX_BUNDLE_COMPONENT_QUANTITY} 的整数。")
        seen.add(sku_id)
        normalized.append({"sku_id": sku_id, "quantity": qty})
    total_units = sum(item["quantity"] for item in normalized)
    if total_units < 2:
        raise ValueError("组合 SKU 总件数至少为 2 件（多件装或 2 个以上子 SKU 组合）。")
    return normalized


def bundle_components_equal(left: Any, right: Any) -> bool:
    """比较两组组合构成是否语义等价（忽略顺序差异）。"""
    def _pairs(value: Any) -> list[tuple[str, int]]:
        if not isinstance(value, list):
            return []
        return sorted(
            (_text(item.get("sku_id")), int(item.get("quantity") or 0))
            for item in value
            if isinstance(item, dict) and _text(item.get("sku_id"))
        )

    return _pairs(left) == _pairs(right)


def bundle_signature(sku: Any) -> str:
    """生成组合 SKU 构成的稳定签名；单品返回空串。"""
    if not is_bundle_sku(sku):
        return ""
    pairs = sorted(
        [_text(item.get("sku_id")), int(item.get("quantity") or 0)]
        for item in sku.get("bundle_components") or []
        if isinstance(item, dict) and _text(item.get("sku_id"))
    )
    return hashlib.sha256(
        json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()[:16]


def bundle_total_units(sku: Any) -> int:
    if not is_bundle_sku(sku):
        return 1
    return sum(
        int(item.get("quantity") or 0)
        for item in sku.get("bundle_components") or []
        if isinstance(item, dict)
    )


def validate_and_recompute_bundle_skus(sku_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """校验同商品内组合 SKU 的引用合法性，并按子 SKU 确定性派生核心事实。"""
    by_id = {row["id"]: row for row in sku_items if isinstance(row, dict) and row.get("id")}
    for row in sku_items:
        components = row.get("bundle_components")
        if not components:
            row.pop("bundle_components", None)
            row.pop("weight_override", None)
            continue
        owner_id = row["id"]
        children: list[tuple[dict[str, Any], int]] = []
        for comp in components:
            child_id = comp["sku_id"]
            qty = comp["quantity"]
            if child_id == owner_id:
                raise ValueError("组合 SKU 不能引用自身：" + owner_id)
            child = by_id.get(child_id)
            if not child:
                raise ValueError("组合 SKU 引用的子 SKU 不属于当前商品：" + child_id)
            if is_bundle_sku(child):
                raise ValueError("组合 SKU 不能嵌套引用其他组合 SKU：" + child_id)
            children.append((child, qty))

        # 组合 SKU 不属于单个采集规格，清空单源字段防止再采集误停用。
        row["source_sku_id"] = ""
        row["source_offer_id"] = ""
        row["source_spec_id"] = ""
        row["source_snapshot"] = {}

        # 采购成本严格按子件相加派生；任一子件缺有效成本时置空。
        costs = [_non_negative_decimal(child.get("cost_cny")) for child, _ in children]
        if all(value is not None for value in costs):
            total_cost = sum(
                (cost * qty for cost, (_, qty) in zip(costs, children) if cost is not None),
                Decimal(0),
            )
            row["cost_cny"] = _format_decimal(total_cost)
        else:
            row["cost_cny"] = ""

        # 重量默认按子件相加派生；weight_override=True 时保留人工微调重量。
        dims = dict(_record(row.get("package_dimensions")))
        weight_override = row.get("weight_override") is True
        if weight_override and _positive_decimal(dims.get("weight_kg")) is not None:
            row["weight_override"] = True
        else:
            row.pop("weight_override", None)
            weights = [_positive_decimal(_record(child.get("package_dimensions")).get("weight_kg")) for child, _ in children]
            if all(value is not None for value in weights):
                total_weight = sum(
                    (weight * qty for weight, (_, qty) in zip(weights, children) if weight is not None),
                    Decimal(0),
                )
                dims["weight_kg"] = _format_decimal(total_weight)
            else:
                dims["weight_kg"] = ""
        row["package_dimensions"] = dims

        # 供应商参考库存取各子件可组成的最大完整套数。
        stocks = [_non_negative_int(child.get("supplier_stock")) for child, _ in children]
        if all(value is not None for value in stocks):
            min_sets = min(stock // qty for stock, (_, qty) in zip(stocks, children) if stock is not None)
            row["supplier_stock"] = str(min_sets)
        else:
            row["supplier_stock"] = ""

        # 带电/液体属性取逻辑或。
        row["battery"] = any(child.get("battery") is True for child, _ in children)
        row["liquid"] = any(child.get("liquid") is True for child, _ in children)
    return sku_items


def build_bundle_basis(product: dict[str, Any], sku: dict[str, Any], *, compact: bool = False) -> dict[str, Any]:
    """构建组合 SKU 的只读组成依据；compact=True 用于核价 calculation_basis 与指纹。"""
    if not is_bundle_sku(sku):
        return {}
    by_id = {
        _text(row.get("id")): row
        for row in (product.get("sku_items") or [])
        if isinstance(row, dict) and _text(row.get("id"))
    }
    components_out: list[dict[str, Any]] = []
    inactive_ids: list[str] = []
    missing_ids: list[str] = []
    costs: list[Decimal | None] = []
    weights: list[Decimal | None] = []
    total_units = 0

    for comp in sku.get("bundle_components") or []:
        cid = _text(comp.get("sku_id"))
        qty = int(comp.get("quantity") or 0)
        total_units += qty
        child = by_id.get(cid)
        if not child:
            missing_ids.append(cid)
            costs.append(None)
            weights.append(None)
            entry: dict[str, Any] = {
                "sku_id": cid,
                "name": "",
                "quantity": qty,
                "unit_cost_cny": "",
                "unit_weight_kg": "",
            }
            if not compact:
                entry.update({
                    "options": {},
                    "active": False,
                    "missing": True,
                    "image_asset_id": "",
                    "package_dimensions": {},
                })
            components_out.append(entry)
            continue

        is_active = child.get("active") is not False
        if not is_active:
            inactive_ids.append(cid)
        unit_cost = _non_negative_decimal(child.get("cost_cny"))
        dims = _record(child.get("package_dimensions"))
        unit_weight = _positive_decimal(dims.get("weight_kg"))
        costs.append(unit_cost)
        weights.append(unit_weight)
        entry = {
            "sku_id": cid,
            "name": _text(child.get("name")),
            "quantity": qty,
            "unit_cost_cny": _format_decimal(unit_cost) if unit_cost is not None else "",
            "unit_weight_kg": _format_decimal(unit_weight) if unit_weight is not None else "",
        }
        if not compact:
            entry.update({
                "options": dict(_record(child.get("options"))),
                "active": is_active,
                "missing": False,
                "image_asset_id": _text(child.get("image_asset_id")),
                "package_dimensions": {
                    field: _text(dims.get(field))
                    for field in (*_EDGE_FIELDS, "weight_kg")
                },
            })
        components_out.append(entry)

    derived_cost = ""
    if costs and all(v is not None for v in costs):
        derived_cost = _format_decimal(
            sum((c * components_out[i]["quantity"] for i, c in enumerate(costs) if c is not None), Decimal(0))
        )
    derived_weight = ""
    if weights and all(v is not None for v in weights):
        derived_weight = _format_decimal(
            sum((w * components_out[i]["quantity"] for i, w in enumerate(weights) if w is not None), Decimal(0))
        )

    result: dict[str, Any] = {
        "components": components_out,
        "total_units": total_units,
        "derived_cost_cny": derived_cost,
        "derived_weight_kg": derived_weight,
        "weight_override": sku.get("weight_override") is True,
    }
    if not compact:
        result["inactive_component_ids"] = inactive_ids
        result["missing_component_ids"] = missing_ids
    return result


def clear_bundle_edge_dimensions(row: dict[str, Any]) -> bool:
    """清空组合 SKU 的长宽高三边及估算标记；返回是否实际清空了已有值。"""
    dims = dict(_record(row.get("package_dimensions")))
    cleared = any(bool(_text(dims.get(edge))) for edge in _EDGE_FIELDS) or bool(row.get("package_estimates"))
    for edge in _EDGE_FIELDS:
        dims[edge] = ""
    row["package_dimensions"] = dims
    row.pop("package_estimates", None)
    return cleared


def format_bundle_label(product: dict[str, Any], sku: dict[str, Any]) -> str:
    """生成易读的组合构成摘要，如：红色×1 + 蓝色×1。"""
    basis = build_bundle_basis(product, sku, compact=True)
    parts = [
        f"{item['name'] or item['sku_id']}×{item['quantity']}"
        for item in basis.get("components") or []
    ]
    return " + ".join(parts)


__all__ = [
    "MAX_BUNDLE_COMPONENTS",
    "MAX_BUNDLE_COMPONENT_QUANTITY",
    "build_bundle_basis",
    "bundle_components_equal",
    "bundle_signature",
    "bundle_total_units",
    "clear_bundle_edge_dimensions",
    "format_bundle_label",
    "is_bundle_sku",
    "normalize_bundle_components",
    "validate_and_recompute_bundle_skus",
]
