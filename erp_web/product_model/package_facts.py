"""商品本体尺寸与发货包装尺寸的单一解析、规则派生与端点投影（纯函数，无副作用）。"""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
import math
import re
from typing import Any, Literal, get_args

from erp_web.schemas.product import PackagingProfile

from .common import explicit_dimension_triplet, package_mode
from .bundle_model import (
    bundle_package_bounds,
    is_bundle_sku,
    validate_and_recompute_bundle_skus,
)

PACKAGE_FIELDS: tuple[str, ...] = ("length_cm", "width_cm", "height_cm", "weight_kg")
EDGE_FIELDS: tuple[str, ...] = ("length_cm", "width_cm", "height_cm")
PACKAGING_PROFILES: tuple[str, ...] = get_args(PackagingProfile)
ESTIMATE_ORIGINS: tuple[str, ...] = ("ai", "derived", "supplier")

PackageFieldState = Literal["measured", "ai", "derived", "supplier", "missing"]
EstimateEndpoint = Literal["low", "high"]

PACKAGING_PROFILE_LABELS: dict[str, str] = {
    "soft_bag": "软袋/快递袋",
    "carton": "普通纸箱",
    "fragile": "易碎加缓冲",
    "retail_box": "自带彩盒",
}

# 各包材模板尺寸余量 (low, suggested, high) 单位 cm；soft_bag 高度先乘压缩系数再加余量。
# 毛重增量 (low, suggested, high)，每项为 (固定公斤, 净重比例)，取 max(固定, 净重 * 比例)。
PACKAGING_PROFILE_RULES: dict[str, dict[str, Any]] = {
    "soft_bag": {
        "lw_margin_cm": (Decimal("1.0"), Decimal("2.0"), Decimal("4.0")),
        "h_scale": (Decimal("0.6"), Decimal("0.8"), Decimal("1.0")),
        "h_margin_cm": (Decimal("0.5"), Decimal("1.0"), Decimal("2.0")),
        "weight_inc": (
            (Decimal("0.02"), Decimal("0.03")),
            (Decimal("0.04"), Decimal("0.05")),
            (Decimal("0.08"), Decimal("0.10")),
        ),
    },
    "carton": {
        "lw_margin_cm": (Decimal("1.0"), Decimal("2.0"), Decimal("4.0")),
        "h_scale": (Decimal("1.0"), Decimal("1.0"), Decimal("1.0")),
        "h_margin_cm": (Decimal("1.0"), Decimal("2.0"), Decimal("4.0")),
        "weight_inc": (
            (Decimal("0.05"), Decimal("0.05")),
            (Decimal("0.10"), Decimal("0.10")),
            (Decimal("0.20"), Decimal("0.20")),
        ),
    },
    "fragile": {
        "lw_margin_cm": (Decimal("3.0"), Decimal("5.0"), Decimal("8.0")),
        "h_scale": (Decimal("1.0"), Decimal("1.0"), Decimal("1.0")),
        "h_margin_cm": (Decimal("3.0"), Decimal("5.0"), Decimal("8.0")),
        "weight_inc": (
            (Decimal("0.10"), Decimal("0.15")),
            (Decimal("0.20"), Decimal("0.25")),
            (Decimal("0.40"), Decimal("0.40")),
        ),
    },
    "retail_box": {
        "lw_margin_cm": (Decimal("0.0"), Decimal("0.5"), Decimal("1.5")),
        "h_scale": (Decimal("1.0"), Decimal("1.0"), Decimal("1.0")),
        "h_margin_cm": (Decimal("0.0"), Decimal("0.5"), Decimal("1.5")),
        "weight_inc": (
            (Decimal("0.01"), Decimal("0.02")),
            (Decimal("0.03"), Decimal("0.05")),
            (Decimal("0.08"), Decimal("0.10")),
        ),
    },
}

_SUPPLIER_PLACEHOLDER_EDGES = frozenset({Decimal("1"), Decimal("10"), Decimal("100")})
_SUPPLIER_HIGH_EDGE_MARGIN_CM = Decimal("4.0")
_SUPPLIER_HIGH_WEIGHT_FACTOR = Decimal("1.15")

_COLOR_OPTION_TOKENS = ("颜色", "颜色分类", "色彩", "花色", "色号", "color", "colour")
_NON_COLOR_SIZE_TOKENS = (
    "尺寸", "尺码", "规格", "容量", "型号", "件数", "套餐", "套装", "款式",
    "长度", "宽度", "高度", "重量", "克重", "版本", "配置",
    "size", "spec", "capacity", "model", "pack", "count", "qty", "set",
)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _positive_decimal(value: Any) -> Decimal | None:
    raw = _text(value)
    if not raw:
        return None
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed > 0 else None


def _format_decimal(value: Decimal) -> str:
    text_val = format(value, "f")
    if "." in text_val:
        text_val = text_val.rstrip("0").rstrip(".")
    return "0" if text_val in {"", "-0"} else text_val


def _round_edge_cm(value: Decimal) -> Decimal:
    rounded = value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return max(Decimal("0.1"), rounded)


def _round_weight_kg(value: Decimal) -> Decimal:
    rounded = value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return max(Decimal("0.001"), rounded)


def normalize_packaging_profile(value: Any) -> PackagingProfile:
    raw = _text(value).lower()
    if raw == "flat_pack":
        return "carton"
    if raw in PACKAGING_PROFILES:
        return raw  # type: ignore[return-value]
    return "auto"


def normalize_estimate_origin(value: Any) -> Literal["ai", "derived", "supplier"]:
    raw = _text(value).lower()
    if raw in ESTIMATE_ORIGINS:
        return raw  # type: ignore[return-value]
    return "ai"


def sku_has_active_estimate(sku: dict[str, Any], field: str) -> bool:
    if field not in PACKAGE_FIELDS:
        return False
    dims = _record(sku.get("package_dimensions"))
    estimates = _record(sku.get("package_estimates"))
    est = estimates.get(field)
    if not isinstance(est, dict):
        return False
    val = _positive_decimal(dims.get(field))
    sug = _positive_decimal(est.get("suggested"))
    return val is not None and sug is not None and val == sug


def package_field_state(sku: dict[str, Any], field: str) -> PackageFieldState:
    """统一判断单个包装字段状态：measured | ai | derived | supplier | missing。"""
    if field not in PACKAGE_FIELDS:
        return "missing"
    dims = _record(sku.get("package_dimensions"))
    val = _positive_decimal(dims.get(field))
    if val is None:
        return "missing"
    if sku_has_active_estimate(sku, field):
        est = _record(_record(sku.get("package_estimates")).get(field))
        return normalize_estimate_origin(est.get("origin"))
    return "measured"


def sku_package_states(sku: dict[str, Any]) -> dict[str, PackageFieldState]:
    return {field: package_field_state(sku, field) for field in PACKAGE_FIELDS}


def estimated_package_fields(product: dict[str, Any], sku_id: str) -> tuple[str, ...]:
    """返回指定 SKU 当前生效的估算字段；组合 SKU 未手动覆盖毛重时同步继承子 SKU 毛重估算状态。"""
    by_id = {
        _text(row.get("id")): row
        for row in (product.get("sku_items") or [])
        if isinstance(row, dict) and _text(row.get("id"))
    }
    sku = by_id.get(_text(sku_id))
    if not sku:
        return ()
    result: list[str] = [field for field in PACKAGE_FIELDS if sku_has_active_estimate(sku, field)]
    if is_bundle_sku(sku) and not sku.get("weight_override") and "weight_kg" not in result:
        for comp in sku.get("bundle_components") or []:
            if not isinstance(comp, dict):
                continue
            child = by_id.get(_text(comp.get("sku_id")))
            if child and sku_has_active_estimate(child, "weight_kg"):
                result.append("weight_kg")
                break
    return tuple(field for field in PACKAGE_FIELDS if field in result)


_COLOR_SUFFIX = re.compile(
    r"(?:^|[\s\-_【（(]+)(?:[深浅大米粉墨天宝酒藏湖草军橘玫]?[红橙黄绿青蓝紫黑白灰粉棕金银咖橘]色?"
    r"|red|orange|yellow|green|blue|purple|black|white|grey|gray|pink|brown)[】）)]?$", re.I,
)


def dimension_group_key(row: dict[str, Any]) -> tuple | None:
    """仅忽略可明确识别的花色。供应商的“颜色”值也可能包含器型、尺寸和件数。"""
    if is_bundle_sku(row):
        return None
    options = _record(row.get("options"))
    name = _text(row.get("name")).casefold()
    if not options and not name:
        return None
    parts = []
    for key, value in options.items():
        key = _text(key).casefold()
        value = _text(value).casefold()
        if any(t in key for t in _COLOR_OPTION_TOKENS) and not any(t in key for t in _NON_COLOR_SIZE_TOKENS):
            # 花色编号只在明确的颜色选项中消去，独立的尺码、型号不参与。
            stem = re.sub(r"(?<=\S)[\-_\s]+\d+号$", "", value)
            if name == value:
                name = stem
            value = _COLOR_SUFFIX.sub("", stem)
        parts.append((key, value))
    return _COLOR_SUFFIX.sub("", name), tuple(sorted(parts))


def can_allocate_product_dimensions_to_skus(raw_skus: list[dict[str, Any]]) -> bool:
    """仅对单规格或确属同一规格的纯颜色变体分配产品级尺寸。"""
    if len(raw_skus) <= 1:
        return True
    option_keys: set[str] = set()
    for row in raw_skus:
        if not isinstance(row, dict):
            return False
        options = _record(row.get("options"))
        if not options:
            return False
        for key in options:
            cleaned = _text(key).lower()
            if cleaned:
                option_keys.add(cleaned)
    if not option_keys:
        return False
    for key in option_keys:
        if any(token in key for token in _NON_COLOR_SIZE_TOKENS):
            return False
        if not any(token in key for token in _COLOR_OPTION_TOKENS):
            return False
    keys = {dimension_group_key(row) for row in raw_skus}
    return len(keys) == 1 and None not in keys


def resolve_packaging_profile(
    product: dict[str, Any],
    sku: dict[str, Any],
) -> tuple[str, str]:
    """包材只取本款设置。未指定时给出可复核的默认值，不猜测材质。"""
    profile = normalize_packaging_profile(sku.get("packaging_profile"))
    if profile == "auto":
        return "carton", "本款未指定包材，默认按普通纸箱估算"
    return profile, f"本款指定包材：{PACKAGING_PROFILE_LABELS[profile]}"


def rigid_capacity_ml(sku: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> Decimal:
    """只合计发货状态已核实的刚性容积。独立装箱时不假设子件体积可相加。"""
    confirmed = _positive_decimal(sku.get("rigid_capacity_ml")) or Decimal(0)
    if not is_bundle_sku(sku) or package_mode(sku) != "derived":
        return confirmed
    child_total = sum((
        (_positive_decimal(by_id.get(part["sku_id"], {}).get("rigid_capacity_ml")) or Decimal(0))
        * int(part["quantity"]) for part in sku["bundle_components"]
    ), Decimal(0))
    return max(confirmed, child_total)


def _supplier_edge_estimate(value: Decimal, source_label: str, *, suggested: Decimal) -> dict[str, Any]:
    return {
        "low": float(suggested),
        "suggested": float(suggested),
        "high": float(_round_edge_cm(value + _SUPPLIER_HIGH_EDGE_MARGIN_CM)),
        "basis": f"{source_label}申报（未核实，原值 {_format_decimal(value)} cm，上端点 +4 cm 保守兜底）",
        "origin": "supplier",
    }


def image_package_estimates(
    sku: dict[str, Any], asset_id: str, label: str,
) -> dict[str, dict[str, Any]]:
    """采用明确标注的一整组包装边长。采集表的占位值筛查不适用于有单位的原图。"""
    edges = explicit_dimension_triplet(label)
    if not edges:
        raise ValueError("未取得该原图唯一、完整且带单位的 SKU_PACKAGE 标注，请核对精读结果。")
    estimates = {}
    for edge, text in edges.items():
        current = package_field_state(sku, edge)
        value = Decimal(text)
        if current in {"measured", "supplier"}:
            if _positive_decimal(sku["package_dimensions"][edge]) != value:
                raise ValueError("原图包装三边与已有实测或供应商申报冲突，请核对后再更正。")
            # 不把已实测的同值字段降为未核实。
            continue
        estimates[edge] = _supplier_edge_estimate(value, f"原图 {asset_id} 包装尺寸 {label}，供应商", suggested=value)
    return estimates


def supplier_declared_package_estimates(
    declared_pkg: dict[str, Any] | None,
    product_dims: dict[str, Any] | None = None,
    *,
    source_label: str = "供应商申报",
    compare_body: bool = True,
) -> tuple[dict[str, str], dict[str, dict[str, Any]], list[str]]:
    """校验供应商申报包装尺寸/毛重，通过时输出未核实估算区间（origin=supplier），不通过时降级为空。"""
    pkg = _record(declared_pkg)
    prod = _record(product_dims)
    rejected: list[str] = []

    raw_edges = {edge: _positive_decimal(pkg.get(edge)) for edge in EDGE_FIELDS}
    raw_weight = _positive_decimal(pkg.get("weight_kg"))
    prod_edges = [val for edge in EDGE_FIELDS if (val := _positive_decimal(prod.get(edge))) is not None]

    edges_ok = True
    present_edges = {k: v for k, v in raw_edges.items() if v is not None}
    if present_edges:
        if any(v <= Decimal("1") for v in present_edges.values()):
            edges_ok = False
            rejected.append("申报边长 ≤ 1 cm，疑似占位或单位异常")
        elif len(present_edges) == 3:
            vals = list(present_edges.values())
            if vals[0] == vals[1] == vals[2] and vals[0] in _SUPPLIER_PLACEHOLDER_EDGES:
                edges_ok = False
                rejected.append(f"申报三边均为常见占位值 {_format_decimal(vals[0])} cm")
            elif compare_body and len(prod_edges) == 3:
                d_sorted = sorted(vals, reverse=True)
                p_sorted = sorted(prod_edges, reverse=True)
                if all(abs(d - p) <= Decimal("0.5") for d, p in zip(d_sorted, p_sorted)):
                    edges_ok = False
                    rejected.append("申报包装尺寸与产品本体尺寸偏差在 0.5 cm 内，疑似填写裸尺寸")
                elif (
                    d_sorted[0] * d_sorted[1] * d_sorted[2] < p_sorted[0] * p_sorted[1] * p_sorted[2]
                    or any(d < p for d, p in zip(d_sorted, p_sorted))
                ):
                    edges_ok = False
                    rejected.append("申报包装尺寸小于产品本体尺寸")

    weight_ok = raw_weight is not None
    net = _positive_decimal(prod.get("weight_kg"))
    if raw_weight is not None and net is not None and raw_weight < net:
        weight_ok = False
        rejected.append("申报包装毛重小于产品净重")
    if edges_ok and weight_ok and len(present_edges) == 3 and raw_weight is not None:
        vol_cm3 = present_edges["length_cm"] * present_edges["width_cm"] * present_edges["height_cm"]
        if vol_cm3 > 0 and raw_weight * Decimal("1000") / vol_cm3 > Decimal("25"):
            edges_ok = False
            weight_ok = False
            rejected.append("申报毛重与包装体积密度超过 25 g/cm³")

    out_dims: dict[str, str] = {field: "" for field in PACKAGE_FIELDS}
    out_estimates: dict[str, dict[str, Any]] = {}

    if edges_ok and present_edges:
        for edge, val in present_edges.items():
            low_val = _round_edge_cm(val)
            out_dims[edge] = _format_decimal(low_val)
            out_estimates[edge] = _supplier_edge_estimate(val, source_label, suggested=low_val)

    if weight_ok and raw_weight is not None:
        low_w = _round_weight_kg(raw_weight)
        high_w = _round_weight_kg(raw_weight * _SUPPLIER_HIGH_WEIGHT_FACTOR)
        if high_w < low_w:
            high_w = low_w
        out_dims["weight_kg"] = _format_decimal(low_w)
        out_estimates["weight_kg"] = {
            "low": float(low_w),
            "suggested": float(low_w),
            "high": float(high_w),
            "basis": f"{source_label}毛重申报（未核实，原值 {_format_decimal(raw_weight)} kg，上端点 ×1.15 保守兜底）",
            "origin": "supplier",
        }

    return out_dims, out_estimates, rejected


def _derive_edges_from_triple(
    base: list[Decimal],
    profile: str,
) -> dict[str, tuple[Decimal, Decimal, Decimal]]:
    rule = PACKAGING_PROFILE_RULES[profile]
    lw_low, lw_sug, lw_high = rule["lw_margin_cm"]
    h_s_low, h_s_sug, h_s_high = rule["h_scale"]
    h_m_low, h_m_sug, h_m_high = rule["h_margin_cm"]

    low_triple = sorted(
        (
            _round_edge_cm(base[0] + lw_low),
            _round_edge_cm(base[1] + lw_low),
            _round_edge_cm(base[2] * h_s_low + h_m_low),
        ),
        reverse=True,
    )
    sug_triple = sorted(
        (
            _round_edge_cm(base[0] + lw_sug),
            _round_edge_cm(base[1] + lw_sug),
            _round_edge_cm(base[2] * h_s_sug + h_m_sug),
        ),
        reverse=True,
    )
    high_triple = sorted(
        (
            _round_edge_cm(base[0] + lw_high),
            _round_edge_cm(base[1] + lw_high),
            _round_edge_cm(base[2] * h_s_high + h_m_high),
        ),
        reverse=True,
    )
    result: dict[str, tuple[Decimal, Decimal, Decimal]] = {}
    for idx, edge in enumerate(EDGE_FIELDS):
        lo = low_triple[idx]
        su = max(lo, sug_triple[idx])
        hi = max(su, high_triple[idx])
        result[edge] = (lo, su, hi)
    return result


def _derive_weight_from_net(net_kg: Decimal, profile: str) -> tuple[Decimal, Decimal, Decimal]:
    inc_low, inc_sug, inc_high = PACKAGING_PROFILE_RULES[profile]["weight_inc"]
    lo = _round_weight_kg(net_kg + max(inc_low[0], net_kg * inc_low[1]))
    su = max(lo, _round_weight_kg(net_kg + max(inc_sug[0], net_kg * inc_sug[1])))
    hi = max(su, _round_weight_kg(net_kg + max(inc_high[0], net_kg * inc_high[1])))
    return lo, su, hi


def _apply_volume_floor(
    edges: dict[str, tuple[Decimal, Decimal, Decimal]],
    weight_kg: Decimal | None,
    capacity_ml: Decimal,
) -> tuple[dict[str, tuple[Decimal, Decimal, Decimal]], str]:
    """只根据数值事实校正体积。1 mL 等于 1 cm³，不预设容器壁厚或包材比例。"""
    density_floor = (weight_kg or Decimal(0)) * 1000 / Decimal("24.5")
    minimum = max(capacity_ml, density_floor)
    volume = math.prod(edges[key][0] for key in EDGE_FIELDS)
    if volume >= minimum or volume <= 0:
        return edges, ""
    scale = (minimum / volume) ** (Decimal(1) / 3)
    adjusted = {}
    for key, (low, suggested, high) in edges.items():
        low = (low * scale).quantize(Decimal("0.1"), rounding=ROUND_CEILING)
        adjusted[key] = (low, max(low, suggested), max(low, suggested, high))
    reason = f"本款已确认刚性容量 {capacity_ml} mL" if capacity_ml >= density_floor else "密度上限"
    return adjusted, f"（已按{reason}校正）"


def _packing_shape(
    product: dict[str, Any], sku: dict[str, Any],
) -> tuple[list[Decimal], str] | None:
    """三边按同一个可行摆法推算。各轴独立的物理下限不代表可行的箱型。"""
    if package_mode(sku) != "derived":
        return None
    if is_bundle_sku(sku):
        bounds = bundle_package_bounds(product, sku)
        if not bounds or bounds["source_kind"] != "product":
            return None
        labels = {"stack_shortest": "最短边叠放", "side_by_side_width": "按宽并排", "two_row_stack": "双排叠放"}
        arrangement = labels[bounds["feasible_arrangement"]]
        return [Decimal(str(v)) for v in bounds["feasible_cm"]], f"组合子件本体尺寸（{arrangement}）"
    body = _record(sku.get("product_dimensions"))
    edges = [value for k in EDGE_FIELDS if (value := _positive_decimal(body.get(k))) is not None]
    if len(edges) != 3:
        return None
    return sorted(edges, reverse=True), "产品本体尺寸"


def _derive_sku_package(
    product: dict[str, Any], sku: dict[str, Any], by_id: dict[str, dict[str, Any]],
) -> None:
    if package_mode(sku) == "manual":
        return
    profile, reason = resolve_packaging_profile(product, sku)
    dims = sku["package_dimensions"]
    estimates = dict(_record(sku.get("package_estimates")))

    def assign(key: str, values: tuple[Decimal, Decimal, Decimal], basis: str) -> None:
        low, suggested, high = values
        dims[key] = _format_decimal(suggested)
        estimates[key] = {
            "low": float(low), "suggested": float(suggested), "high": float(high),
            "basis": basis, "origin": "derived",
        }

    # 组合有完整净重时用一套包材替代子件毛重求和，保留单独确认的组合毛重。
    bundle = is_bundle_sku(sku)
    net = _positive_decimal(_record(sku.get("product_dimensions")).get("weight_kg"))
    weight_state = package_field_state(sku, "weight_kg")
    can_replace_sum = bundle and not sku.get("weight_override") and weight_state == "measured"
    if net is not None and (weight_state == "missing" or can_replace_sum):
        label = "组合子件总净重" if bundle else "产品净重"
        assign("weight_kg", _derive_weight_from_net(net, profile),
               f"按{label} {_format_decimal(net)} kg 和单包包材增量派生（{reason}）")

    missing = [key for key in EDGE_FIELDS if package_field_state(sku, key) == "missing"]
    if missing and (shape := _packing_shape(product, sku)):
        base, source = shape
        edges, note = _apply_volume_floor(
            _derive_edges_from_triple(base, profile), _positive_decimal(dims.get("weight_kg")), rigid_capacity_ml(sku, by_id),
        )
        size = "×".join(_format_decimal(v) for v in base)
        origin = _text(sku.get("product_dimension_basis"))
        basis = f"按{source} {size} cm 派生（{reason}）{note}"
        if origin:
            basis += f"，来源：{origin}"
        for key in missing:
            assign(key, edges[key], basis)
    if estimates:
        sku["package_estimates"] = estimates


def derive_package_estimates(product: dict[str, Any], *, copy_input: bool = False) -> dict[str, Any]:
    """只刷新规则派生字段，保留实测、已审批估算和供应商申报。"""
    target = deepcopy(product) if copy_input else product
    rows = target.get("sku_items")
    if not isinstance(rows, list) or not rows:
        return target
    by_id = {_text(row.get("id")): row for row in rows if isinstance(row, dict) and row.get("id")}
    for sku in rows:
        if not isinstance(sku, dict):
            continue
        dims = _record(sku.get("package_dimensions"))
        estimates = dict(_record(sku.get("package_estimates")))
        refreshed = {key: _text(dims.get(key)) for key in PACKAGE_FIELDS}
        for key in PACKAGE_FIELDS:
            if package_field_state(sku, key) == "derived":
                refreshed[key] = ""
                estimates.pop(key, None)
        sku["package_dimensions"] = refreshed
        if estimates:
            sku["package_estimates"] = estimates
        else:
            sku.pop("package_estimates", None)
        if not is_bundle_sku(sku):
            _derive_sku_package(target, sku, by_id)

    # 子件更新后一次性重算组合成本、净重、毛重和，再决定是否使用单包规则。
    validate_and_recompute_bundle_skus(rows)
    for sku in rows:
        if isinstance(sku, dict) and is_bundle_sku(sku):
            _derive_sku_package(target, sku, by_id)
    return target


def package_endpoint_product(product: dict[str, Any], endpoint: EstimateEndpoint) -> dict[str, Any]:
    """深拷贝商品，把所有生效估算字段替换为 low 或 high 端点，并重算组合毛重。"""
    if endpoint not in {"low", "high"}:
        raise ValueError(f"不支持的估算端点：{endpoint}")
    projected = deepcopy(product)
    sku_items = projected.get("sku_items")
    if not isinstance(sku_items, list) or not sku_items:
        return projected

    bundle_direct_weights: dict[str, str] = {}
    for sku in sku_items:
        if not isinstance(sku, dict):
            continue
        dims = dict(_record(sku.get("package_dimensions")))
        estimates = _record(sku.get("package_estimates"))
        for field in PACKAGE_FIELDS:
            if not sku_has_active_estimate(sku, field):
                continue
            est = _record(estimates.get(field))
            val = _positive_decimal(est.get(endpoint))
            if val is not None:
                formatted = _format_decimal(val)
                dims[field] = formatted
                if is_bundle_sku(sku) and field == "weight_kg":
                    bundle_direct_weights[_text(sku.get("id"))] = formatted
        sku["package_dimensions"] = dims

    validate_and_recompute_bundle_skus(sku_items)
    # 恢复组合 SKU 自身的单包估算毛重端点，避免被子件包装毛重求和覆盖。
    if bundle_direct_weights:
        for sku in sku_items:
            sid = _text(sku.get("id")) if isinstance(sku, dict) else ""
            if sid in bundle_direct_weights:
                sku["package_dimensions"]["weight_kg"] = bundle_direct_weights[sid]
    return projected


def pricing_package_dimensions(product: dict[str, Any], fact: dict[str, Any]) -> dict[str, str]:
    """返回核价与报价过期检查共用的实际包装口径（估算字段取 high 端点，实测字段取实值）。"""
    sku_id = _text(fact.get("id") or fact.get("sku_id"))
    if not sku_id or not estimated_package_fields(product, sku_id):
        dims = _record(fact.get("package_dimensions"))
        return {field: _text(dims.get(field)) for field in PACKAGE_FIELDS}
    projected = package_endpoint_product(product, "high")
    for sku in projected.get("sku_items") or []:
        if isinstance(sku, dict) and _text(sku.get("id")) == sku_id:
            dims = _record(sku.get("package_dimensions"))
            return {field: _text(dims.get(field)) for field in PACKAGE_FIELDS}
    dims = _record(fact.get("package_dimensions"))
    return {field: _text(dims.get(field)) for field in PACKAGE_FIELDS}


def sku_missing_unresolvable_package(product: dict[str, Any], sku: dict[str, Any]) -> bool:
    """判断 SKU 是否缺失包装边长且无法通过现有产品本体尺寸规则派生（需要 AI 识图或人工补齐）。"""
    dims = _record(sku.get("package_dimensions"))
    if all(_positive_decimal(dims.get(edge)) is not None for edge in EDGE_FIELDS):
        return False
    return _packing_shape(product, sku) is None


__all__ = [
    "EDGE_FIELDS",
    "ESTIMATE_ORIGINS",
    "PACKAGE_FIELDS",
    "PACKAGING_PROFILES",
    "PACKAGING_PROFILE_LABELS",
    "PACKAGING_PROFILE_RULES",
    "EstimateEndpoint",
    "PackageFieldState",
    "PackagingProfile",
    "can_allocate_product_dimensions_to_skus",
    "derive_package_estimates",
    "estimated_package_fields",
    "normalize_estimate_origin",
    "normalize_packaging_profile",
    "package_endpoint_product",
    "package_field_state",
    "pricing_package_dimensions",
    "resolve_packaging_profile",
    "rigid_capacity_ml",
    "sku_has_active_estimate",
    "sku_missing_unresolvable_package",
    "sku_package_states",
    "supplier_declared_package_estimates",
]
