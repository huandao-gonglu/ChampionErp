"""商品本体尺寸与发货包装尺寸的单一解析、规则派生与端点投影（纯函数，无副作用）。"""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import re
from typing import Any, Literal

from .common import explicit_dimension_triplet, flat_pack_reason
from .bundle_model import (
    bundle_package_bounds,
    is_bundle_sku,
    validate_and_recompute_bundle_skus,
)

PACKAGE_FIELDS: tuple[str, ...] = ("length_cm", "width_cm", "height_cm", "weight_kg")
EDGE_FIELDS: tuple[str, ...] = ("length_cm", "width_cm", "height_cm")
PACKAGING_PROFILES: tuple[str, ...] = ("auto", "soft_bag", "carton", "fragile", "retail_box", "flat_pack", "manual")
ESTIMATE_ORIGINS: tuple[str, ...] = ("ai", "derived", "supplier")

PackageFieldState = Literal["measured", "ai", "derived", "supplier", "missing"]
PackagingProfile = Literal["auto", "soft_bag", "carton", "fragile", "retail_box", "flat_pack", "manual"]
EstimateEndpoint = Literal["low", "high"]

PACKAGING_PROFILE_LABELS: dict[str, str] = {
    "auto": "自动判断",
    "soft_bag": "软袋/快递袋",
    "carton": "普通纸箱",
    "fragile": "易碎加缓冲",
    "retail_box": "自带彩盒",
    "flat_pack": "拆装或折叠发货",
    "manual": "手动（不派生）",
}

# 各形态尺寸余量 (low, suggested, high) 单位 cm；soft_bag 高度先乘压缩系数再加余量。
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

_FRAGILE_KEYWORDS = ("玻璃", "陶瓷", "瓷", "水晶", "灯泡", "镜", "屏", "易碎")
_SOFT_BAG_KEYWORDS = ("服装", "衣", "裤", "裙", "袜", "帽", "围巾", "毛巾", "布", "纺织", "抱枕套", "床品", "软")
_SOFT_BAG_EXCLUDE_KEYWORDS = ("硬壳", "箱")
_RETAIL_BOX_KEYWORDS = ("彩盒", "礼盒", "盒装")
_RETAIL_BOX_BASIS_KEYWORDS = ("彩盒", "礼盒", "包装", "盒装")
_PACKAGING_NOUN = r"(?:礼品盒|礼盒|包装盒|彩盒|纸盒|盒子?|纸箱|包装箱|礼品袋|手提袋|包装袋)"
_SEPARATE_PACKAGING = re.compile(
    rf"^[\s【(（]*(?:(?:空|仅含?|只含|单卖|单拍|单独购买){_PACKAGING_NOUN}"
    rf"|{_PACKAGING_NOUN}[\s（(【\-]*(?:单卖|单独购买|单拍|另拍|另购|不含商品))"
)

_SUPPLIER_PLACEHOLDER_EDGES = frozenset({Decimal("1"), Decimal("10"), Decimal("100")})
_SUPPLIER_HIGH_EDGE_MARGIN_CM = Decimal("4.0")
_SUPPLIER_HIGH_WEIGHT_FACTOR = Decimal("1.15")

_CAPACITY_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?\s*(?:ml|mL|ML|毫升|l|L|升)?\s*[-~～至到]\s*\d+(?:\.\d+)?\s*(?:ml|mL|ML|毫升|l|L|升)(?![A-Za-z])"
)
_CAPACITY_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(ml|mL|ML|毫升|l|L|升)(?![A-Za-z])(?:\s*[*xX×]\s*(\d{1,3})(?![A-Za-z0-9.]))?"
)
NON_RIGID_OR_ACCESSORY_KEYWORDS = (
    "折叠", "可折叠", "伸缩", "充气", "气囊", "抽真空",
    "真空袋", "压缩袋", "垃圾袋", "收纳袋", "防水袋", "手提袋", "包装袋",
    "购物袋", "保鲜袋", "密封袋", "自封袋", "布袋", "行李袋", "软袋", "水袋", "冰袋", "米袋",
    "背包", "双肩包", "书包", "斜挎包", "旅行包", "帆布包", "无纺布", "软包", "软瓶",
    "平板包装", "平板发货", "拆装", "拼装", "自装",
    "替换芯", "替换装", "补充装", "滤芯", "内胆", "密封圈", "配件", "专用盖",
    "浓缩", "泡腾", "兑水", "适用", "适配",
    "foldable", "collapsible", "inflatable", "backpack", "bag", "pouch", "sack",
    "flat-pack", "unassembled", "replacement", "refill", "filter", "gasket", "concentrate",
)
NESTABLE_KEYWORDS = (
    "套叠", "嵌套", "叠放", "叠装", "可叠", "堆叠发货", "nestable", "nested", "stackable",
)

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


def parse_capacity_text_ml(text_val: str) -> tuple[float, float, int] | None:
    raw = str(text_val or "").strip()
    if not raw or _CAPACITY_RANGE_RE.search(raw):
        return None
    segments = [seg.strip() for seg in re.split(r"[+＋]", raw) if seg.strip()]
    if not segments:
        return None
    total_ml = 0.0
    max_single_ml = 0.0
    total_units = 0
    matched_any = False

    for segment in segments:
        matches = list(_CAPACITY_TOKEN_RE.finditer(segment))
        if not matches:
            continue
        parsed_values: list[tuple[float, int]] = []
        for match in matches:
            try:
                amount = float(match.group(1))
            except ValueError:
                return None
            unit = match.group(2).lower()
            single_ml = amount * 1000.0 if unit in {"l", "升"} else amount
            if not (50.0 <= single_ml <= 200_000.0):
                continue
            mult = int(match.group(3)) if match.group(3) else 1
            if mult < 1 or mult > 100:
                continue
            parsed_values.append((single_ml, mult))
        if not parsed_values:
            continue
        if len(parsed_values) > 1:
            base_ml, base_mult = parsed_values[0]
            if all(
                mult == base_mult and abs(val - base_ml) <= max(base_ml * 0.05, 1.0)
                for val, mult in parsed_values[1:]
            ):
                parsed_values = [(base_ml, base_mult)]
            else:
                return None
        single_ml, mult = parsed_values[0]
        total_ml += single_ml * mult
        max_single_ml = max(max_single_ml, single_ml)
        total_units += mult
        matched_any = True

    if not matched_any or total_ml <= 0:
        return None
    return total_ml, max_single_ml, max(1, total_units)


def sku_rated_capacity_ml(
    row: dict[str, Any],
    all_skus_by_id: dict[str, dict[str, Any]],
    *,
    title_fallback: tuple[float, float, int] | None = None,
    title_label: str = "",
) -> tuple[float, float, int, str] | None:
    components = row.get("bundle_components") or []
    if components:
        total_ml = 0.0
        max_single_ml = 0.0
        total_units = 0
        parts: list[str] = []
        for comp in components:
            if not isinstance(comp, dict):
                continue
            child = all_skus_by_id.get(_text(comp.get("sku_id")))
            if not child:
                continue
            qty = max(1, int(comp.get("quantity") or 1))
            parsed = parse_capacity_text_ml(_text(child.get("name")))
            if parsed is None and isinstance(child.get("options"), dict):
                parsed = parse_capacity_text_ml(" ".join(_text(v) for v in child["options"].values()))
            if parsed is None and title_fallback is not None:
                parsed = title_fallback
            if parsed is None:
                continue
            child_total, child_max_single, child_units = parsed
            total_ml += child_total * qty
            max_single_ml = max(max_single_ml, child_max_single)
            total_units += child_units * qty
            parts.append(f"{child.get('name') or child.get('id')}×{qty}")
        if total_ml > 0:
            return total_ml, max_single_ml, max(1, total_units), " + ".join(parts)
        return None

    name = _text(row.get("name"))
    parsed = parse_capacity_text_ml(name)
    if parsed is None and isinstance(row.get("options"), dict):
        parsed = parse_capacity_text_ml(" ".join(_text(v) for v in row["options"].values()))
    if parsed is None and title_fallback is not None:
        total_ml, max_single_ml, total_units = title_fallback
        return total_ml, max_single_ml, total_units, title_label or name or _text(row.get("id"))
    if parsed is None:
        return None
    total_ml, max_single_ml, total_units = parsed
    return total_ml, max_single_ml, total_units, name or _text(row.get("id"))


def _product_title_text(product: dict[str, Any]) -> str:
    source = _record(product.get("source"))
    return " ".join(
        _text(value)
        for value in (product.get("name"), product.get("title"), source.get("title"))
        if _text(value)
    )


def resolve_packaging_profile(
    product: dict[str, Any],
    sku: dict[str, Any],
) -> tuple[str, str]:
    """解析 SKU 生效的包装形态及原因（确定性规则）。"""
    explicit = normalize_packaging_profile(sku.get("packaging_profile"))
    if explicit != "auto":
        return explicit, f"手动指定包装形态：{PACKAGING_PROFILE_LABELS[explicit]}"

    options = _record(sku.get("options"))
    variant_parts = [_text(sku.get("name")), *(_text(v) for v in options.values())]
    variant = " ".join(variant_parts)
    # 单独出售的包材是独立商品。只用该款的材质和发货说明，避免继承主商品的防护方式。
    separate = (not is_bundle_sku(sku) and any(_SEPARATE_PACKAGING.match(v) for v in variant_parts)
                and not re.search(r"[+＋]|附赠|搭配|套装", variant))
    if separate:
        product = {}
    if reason := flat_pack_reason(product, sku):
        return "flat_pack", reason
    source = _record(product.get("source"))
    attrs = _record(source.get("attributes"))
    materials = product.get("materials") if isinstance(product.get("materials"), list) else []
    basis_text = "" if separate else _text(sku.get("product_dimension_basis"))
    context_text = " ".join(
        part
        for part in (
            _product_title_text(product),
            _text(product.get("category")),
            " ".join(_text(m) for m in materials),
            _text(source.get("material")),
            " ".join(f"{_text(k)} {_text(v)}" for k, v in attrs.items()),
            variant,
            basis_text,
        )
        if part
    )
    lowered = context_text.lower()
    for kw in _FRAGILE_KEYWORDS:
        if kw in lowered:
            return "fragile", f"自动判定易碎加缓冲（命中关键词「{kw}」）"
    if not any(ex in lowered for ex in _SOFT_BAG_EXCLUDE_KEYWORDS):
        for kw in _SOFT_BAG_KEYWORDS:
            if kw in lowered:
                return "soft_bag", f"自动判定软袋/快递袋（命中关键词「{kw}」）"
    attr_text = " ".join(f"{_text(k)} {_text(v)}" for k, v in attrs.items()).lower()
    if (
        any(kw in attr_text for kw in _RETAIL_BOX_KEYWORDS)
        and any(kw in basis_text.lower() for kw in _RETAIL_BOX_BASIS_KEYWORDS)
    ):
        return "retail_box", "自动判定自带彩盒（来源含彩盒/礼盒且产品尺寸来自盒装标注）"
    return "carton", "单独出售的包材，按普通纸箱估算" if separate else "自动判定普通纸箱（默认规则）"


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
    flat_pack: bool = False,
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
            elif not flat_pack and len(prod_edges) == 3:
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
    base_low: list[Decimal],
    base_mid: list[Decimal],
    base_high: list[Decimal],
    profile: str,
) -> dict[str, tuple[Decimal, Decimal, Decimal]]:
    rule = PACKAGING_PROFILE_RULES[profile]
    lw_low, lw_sug, lw_high = rule["lw_margin_cm"]
    h_s_low, h_s_sug, h_s_high = rule["h_scale"]
    h_m_low, h_m_sug, h_m_high = rule["h_margin_cm"]

    low_triple = sorted(
        (
            _round_edge_cm(base_low[0] + lw_low),
            _round_edge_cm(base_low[1] + lw_low),
            _round_edge_cm(base_low[2] * h_s_low + h_m_low),
        ),
        reverse=True,
    )
    sug_triple = sorted(
        (
            _round_edge_cm(base_mid[0] + lw_sug),
            _round_edge_cm(base_mid[1] + lw_sug),
            _round_edge_cm(base_mid[2] * h_s_sug + h_m_sug),
        ),
        reverse=True,
    )
    high_triple = sorted(
        (
            _round_edge_cm(base_high[0] + lw_high),
            _round_edge_cm(base_high[1] + lw_high),
            _round_edge_cm(base_high[2] * h_s_high + h_m_high),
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
    # 拆装不改变净重。缺少单独的包材资料时沿用普通纸箱的毛重增量。
    weight_profile = "carton" if profile == "flat_pack" else profile
    inc_low, inc_sug, inc_high = PACKAGING_PROFILE_RULES[weight_profile]["weight_inc"]
    lo = _round_weight_kg(net_kg + max(inc_low[0], net_kg * inc_low[1]))
    su = max(lo, _round_weight_kg(net_kg + max(inc_sug[0], net_kg * inc_sug[1])))
    hi = max(su, _round_weight_kg(net_kg + max(inc_high[0], net_kg * inc_high[1])))
    return lo, su, hi


def _apply_capacity_floor_if_needed(
    *,
    product: dict[str, Any],
    sku: dict[str, Any],
    all_skus_by_id: dict[str, dict[str, Any]],
    title_fallback: tuple[float, float, int] | None,
    profile: str,
    derived_edges: dict[str, tuple[Decimal, Decimal, Decimal]],
) -> tuple[dict[str, tuple[Decimal, Decimal, Decimal]], bool]:
    if profile == "soft_bag":
        return derived_edges, False
    title_text = _product_title_text(product)
    options = _record(sku.get("options"))
    context_text = " ".join(
        (
            title_text,
            _text(sku.get("name")),
            " ".join(_text(v) for v in options.values()),
            _text(sku.get("product_dimension_basis")),
        )
    ).lower()
    if any(kw in context_text for kw in NON_RIGID_OR_ACCESSORY_KEYWORDS):
        return derived_edges, False
    rated = sku_rated_capacity_ml(
        sku,
        all_skus_by_id,
        title_fallback=title_fallback,
        title_label=title_text[:40],
    )
    if rated is None:
        return derived_edges, False
    total_ml, max_single_ml, total_units, _ = rated
    is_nestable = total_units >= 2 and any(kw in context_text for kw in NESTABLE_KEYWORDS)
    effective_ml = max_single_ml if is_nestable else total_ml
    min_ratio = 1.12 if max_single_ml < 10_000.0 else 1.05
    min_vol = effective_ml * min_ratio
    lo_vol = float(derived_edges["length_cm"][0] * derived_edges["width_cm"][0] * derived_edges["height_cm"][0])
    if lo_vol >= min_vol or lo_vol <= 0:
        return derived_edges, False
    scale = Decimal(str(math.pow(min_vol / lo_vol, 1.0 / 3.0)))
    adjusted: dict[str, tuple[Decimal, Decimal, Decimal]] = {}
    for edge, (lo, su, hi) in derived_edges.items():
        next_lo = _round_edge_cm(lo * scale)
        next_su = max(next_lo, su)
        next_hi = max(next_su, hi)
        adjusted[edge] = (next_lo, next_su, next_hi)
    return adjusted, True


def _apply_density_guard_if_needed(
    derived_edges: dict[str, tuple[Decimal, Decimal, Decimal]],
    weight_kg: Decimal | None,
) -> tuple[dict[str, tuple[Decimal, Decimal, Decimal]], bool]:
    if weight_kg is None or weight_kg <= 0:
        return derived_edges, False
    min_vol = float(weight_kg * Decimal("1000") / Decimal("24.5"))
    lo_vol = float(derived_edges["length_cm"][0] * derived_edges["width_cm"][0] * derived_edges["height_cm"][0])
    if lo_vol >= min_vol or lo_vol <= 0:
        return derived_edges, False
    scale = Decimal(str(math.pow(min_vol / lo_vol, 1.0 / 3.0)))
    adjusted: dict[str, tuple[Decimal, Decimal, Decimal]] = {}
    for edge, (lo, su, hi) in derived_edges.items():
        next_lo = _round_edge_cm(lo * scale)
        next_su = max(next_lo, su)
        next_hi = max(next_su, hi)
        adjusted[edge] = (next_lo, next_su, next_hi)
    return adjusted, True


def _clear_derived_fields(sku: dict[str, Any], fields: tuple[str, ...]) -> None:
    dims = dict(_record(sku.get("package_dimensions")))
    estimates = dict(_record(sku.get("package_estimates")))
    changed = False
    for field in fields:
        if package_field_state(sku, field) == "derived":
            dims[field] = ""
            estimates.pop(field, None)
            changed = True
    if changed:
        sku["package_dimensions"] = dims
        if estimates:
            sku["package_estimates"] = estimates
        else:
            sku.pop("package_estimates", None)


def _sku_is_nestable_bundle(sku: dict[str, Any]) -> bool:
    options = _record(sku.get("options"))
    context = " ".join(
        (
            _text(sku.get("name")),
            " ".join(_text(v) for v in options.values()),
            _text(sku.get("product_dimension_basis")),
        )
    ).lower()
    return any(kw in context for kw in NESTABLE_KEYWORDS)


def derive_package_estimates(product: dict[str, Any], *, copy_input: bool = False) -> dict[str, Any]:
    """根据 SKU 产品本体尺寸与包装形态确定性派生/刷新 origin=derived 的包装区间。

    不覆盖已有实测值、ai 估算或 supplier 申报值；仅填充缺失或重算 derived 字段。
    """
    target = deepcopy(product) if copy_input else product
    sku_items = target.get("sku_items")
    if not isinstance(sku_items, list) or not sku_items:
        return target

    all_skus_by_id = {
        _text(row.get("id")): row
        for row in sku_items
        if isinstance(row, dict) and _text(row.get("id"))
    }
    product_title = _product_title_text(target)
    any_atomic_has_capacity = any(
        (
            parse_capacity_text_ml(_text(sku.get("name"))) is not None
            or (
                isinstance(sku.get("options"), dict)
                and parse_capacity_text_ml(" ".join(_text(v) for v in sku["options"].values())) is not None
            )
        )
        for sku in all_skus_by_id.values()
        if not is_bundle_sku(sku)
    )
    title_fallback = None if any_atomic_has_capacity else parse_capacity_text_ml(product_title)

    # 第一遍：原子 SKU
    for sku in sku_items:
        if not isinstance(sku, dict) or is_bundle_sku(sku):
            continue
        profile, profile_reason = resolve_packaging_profile(target, sku)
        if profile == "manual":
            _clear_derived_fields(sku, PACKAGE_FIELDS)
            continue

        prod = _record(sku.get("product_dimensions"))
        prod_edges = [_positive_decimal(prod.get(edge)) for edge in EDGE_FIELDS]
        prod_net_weight = _positive_decimal(prod.get("weight_kg"))

        dims = dict(_record(sku.get("package_dimensions")))
        estimates = dict(_record(sku.get("package_estimates")))
        profile_label = PACKAGING_PROFILE_LABELS[profile]

        # 派生毛重
        weight_state = package_field_state(sku, "weight_kg")
        derived_weight_sug: Decimal | None = None
        if prod_net_weight is not None:
            w_lo, w_su, w_hi = _derive_weight_from_net(prod_net_weight, profile)
            derived_weight_sug = w_su
            if weight_state in {"missing", "derived"}:
                dims["weight_kg"] = _format_decimal(w_su)
                estimates["weight_kg"] = {
                    "low": float(w_lo),
                    "suggested": float(w_su),
                    "high": float(w_hi),
                    "basis": (
                        f"按产品净重 {_format_decimal(prod_net_weight)} kg 与「{profile_label}」包材增量规则派生"
                        f"（{profile_reason}）"
                    ),
                    "origin": "derived",
                }
        elif weight_state == "derived":
            dims["weight_kg"] = ""
            estimates.pop("weight_kg", None)

        # 派生三边
        if profile != "flat_pack" and all(v is not None for v in prod_edges):
            ordered = sorted((v for v in prod_edges if v is not None), reverse=True)
            derived_edges = _derive_edges_from_triple(ordered, ordered, ordered, profile)
            derived_edges, cap_adjusted = _apply_capacity_floor_if_needed(
                product=target,
                sku=sku,
                all_skus_by_id=all_skus_by_id,
                title_fallback=title_fallback,
                profile=profile,
                derived_edges=derived_edges,
            )
            eff_weight = derived_weight_sug or _positive_decimal(dims.get("weight_kg"))
            derived_edges, dens_adjusted = _apply_density_guard_if_needed(derived_edges, eff_weight)
            notes = []
            if cap_adjusted:
                notes.append("已按标称容积物理下限校正")
            if dens_adjusted:
                notes.append("已按密度上限校正")
            note_suffix = f"（{'；'.join(notes)}）" if notes else ""
            raw_dim_str = "×".join(_format_decimal(v) for v in ordered)
            basis_prefix = _text(sku.get("product_dimension_basis"))
            src_note = f"，来源：{basis_prefix}" if basis_prefix else ""
            edge_basis = (
                f"按产品本体尺寸 {raw_dim_str} cm 与「{profile_label}」包装规则派生"
                f"（{profile_reason}{src_note}）{note_suffix}"
            )
            for edge in EDGE_FIELDS:
                if package_field_state(sku, edge) in {"missing", "derived"}:
                    lo, su, hi = derived_edges[edge]
                    dims[edge] = _format_decimal(su)
                    estimates[edge] = {
                        "low": float(lo),
                        "suggested": float(su),
                        "high": float(hi),
                        "basis": edge_basis,
                        "origin": "derived",
                    }
        else:
            for edge in EDGE_FIELDS:
                if package_field_state(sku, edge) == "derived":
                    dims[edge] = ""
                    estimates.pop(edge, None)

        sku["package_dimensions"] = {field: _text(dims.get(field)) for field in PACKAGE_FIELDS}
        if estimates:
            sku["package_estimates"] = estimates
        else:
            sku.pop("package_estimates", None)

    # 先同步一次组合 SKU 的子件派生（成本、净重和、毛重和、库存、带电/液体）
    validate_and_recompute_bundle_skus(sku_items)

    # 第二遍：组合 SKU（单包规则派生边长与毛重）
    for sku in sku_items:
        if not isinstance(sku, dict) or not is_bundle_sku(sku):
            continue
        profile, profile_reason = resolve_packaging_profile(target, sku)
        if profile == "manual":
            had_derived_weight = package_field_state(sku, "weight_kg") == "derived"
            _clear_derived_fields(sku, PACKAGE_FIELDS)
            if had_derived_weight:
                validate_and_recompute_bundle_skus(sku_items)
            continue

        dims = dict(_record(sku.get("package_dimensions")))
        estimates = dict(_record(sku.get("package_estimates")))
        profile_label = PACKAGING_PROFILE_LABELS[profile]

        # 组合毛重：全部子件有净重且未手动覆盖时，按单包规则派生（避免叠加子件包材）
        bundle_net_weight = _positive_decimal(_record(sku.get("product_dimensions")).get("weight_kg"))
        weight_state = package_field_state(sku, "weight_kg")
        derived_weight_sug: Decimal | None = None
        if bundle_net_weight is not None and sku.get("weight_override") is not True:
            w_lo, w_su, w_hi = _derive_weight_from_net(bundle_net_weight, profile)
            derived_weight_sug = w_su
            # 组合毛重非 ai/supplier 且非 weight_override 时允许用单包派生替代子件求和
            if weight_state not in {"ai", "supplier"}:
                dims["weight_kg"] = _format_decimal(w_su)
                estimates["weight_kg"] = {
                    "low": float(w_lo),
                    "suggested": float(w_su),
                    "high": float(w_hi),
                    "basis": (
                        f"组合子件总净重 {_format_decimal(bundle_net_weight)} kg 按单包「{profile_label}」包材增量规则派生"
                        f"（{profile_reason}）"
                    ),
                    "origin": "derived",
                }
        elif weight_state == "derived":
            dims["weight_kg"] = ""
            estimates.pop("weight_kg", None)
            sku["package_dimensions"] = {field: _text(dims.get(field)) for field in PACKAGE_FIELDS}
            if estimates:
                sku["package_estimates"] = estimates
            else:
                sku.pop("package_estimates", None)
            validate_and_recompute_bundle_skus(sku_items)
            dims = dict(_record(sku.get("package_dimensions")))
            estimates = dict(_record(sku.get("package_estimates")))

        # 组合外尺寸：子件具备产品本体尺寸且非可套叠时确定性派生
        if profile == "flat_pack" or _sku_is_nestable_bundle(sku):
            for edge in EDGE_FIELDS:
                if package_field_state(sku, edge) == "derived":
                    dims[edge] = ""
                    estimates.pop(edge, None)
        else:
            bounds = bundle_package_bounds(target, sku, nestable=False, prefer_source="product")
            if bounds and bounds.get("source_kind") == "product":
                base_low = [Decimal(str(v)) for v in bounds["min_edges_cm"]]
                base_feas = [Decimal(str(v)) for v in bounds["feasible_cm"]]
                derived_edges = _derive_edges_from_triple(base_low, base_feas, base_feas, profile)
                derived_edges, cap_adjusted = _apply_capacity_floor_if_needed(
                    product=target,
                    sku=sku,
                    all_skus_by_id=all_skus_by_id,
                    title_fallback=title_fallback,
                    profile=profile,
                    derived_edges=derived_edges,
                )
                eff_weight = derived_weight_sug or _positive_decimal(dims.get("weight_kg"))
                derived_edges, dens_adjusted = _apply_density_guard_if_needed(derived_edges, eff_weight)
                notes = []
                if cap_adjusted:
                    notes.append("已按标称容积物理下限校正")
                if dens_adjusted:
                    notes.append("已按密度上限校正")
                note_suffix = f"（{'；'.join(notes)}）" if notes else ""
                arr_labels = {
                    "stack_shortest": "最短边叠放",
                    "side_by_side_width": "按宽并排",
                    "two_row_stack": "双排叠放",
                }
                arr_name = arr_labels.get(str(bounds.get("feasible_arrangement") or ""), "组合装箱")
                feas_str = "×".join(_format_decimal(v) for v in base_feas)
                edge_basis = (
                    f"按组合子件本体尺寸（{arr_name}内形 {feas_str} cm）与「{profile_label}」包装规则派生"
                    f"（{profile_reason}）{note_suffix}"
                )
                for edge in EDGE_FIELDS:
                    if package_field_state(sku, edge) in {"missing", "derived"}:
                        lo, su, hi = derived_edges[edge]
                        dims[edge] = _format_decimal(su)
                        estimates[edge] = {
                            "low": float(lo),
                            "suggested": float(su),
                            "high": float(hi),
                            "basis": edge_basis,
                            "origin": "derived",
                        }
            else:
                for edge in EDGE_FIELDS:
                    if package_field_state(sku, edge) == "derived":
                        dims[edge] = ""
                        estimates.pop(edge, None)

        sku["package_dimensions"] = {field: _text(dims.get(field)) for field in PACKAGE_FIELDS}
        if estimates:
            sku["package_estimates"] = estimates
        else:
            sku.pop("package_estimates", None)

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
    profile, _ = resolve_packaging_profile(product, sku)
    if profile in {"manual", "flat_pack"}:
        return True
    if is_bundle_sku(sku):
        if _sku_is_nestable_bundle(sku):
            return True
        bounds = bundle_package_bounds(product, sku, nestable=False, prefer_source="product")
        return not (bounds and bounds.get("source_kind") == "product")
    prod = _record(sku.get("product_dimensions"))
    return any(_positive_decimal(prod.get(edge)) is None for edge in EDGE_FIELDS)


__all__ = [
    "EDGE_FIELDS",
    "ESTIMATE_ORIGINS",
    "NESTABLE_KEYWORDS",
    "NON_RIGID_OR_ACCESSORY_KEYWORDS",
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
    "parse_capacity_text_ml",
    "pricing_package_dimensions",
    "resolve_packaging_profile",
    "sku_has_active_estimate",
    "sku_missing_unresolvable_package",
    "sku_package_states",
    "sku_rated_capacity_ml",
    "supplier_declared_package_estimates",
]
